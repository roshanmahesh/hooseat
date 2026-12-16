# How to deploy HooSeat to AWS

> **Status:** the demo deployment was torn down on 2026-12-16 (`terraform destroy` of both
> `infra/app` and `infra/bootstrap`), so there is no live URL. Follow the steps below to
> stand up your own copy.

HooSeat runs as a single Docker image (FastAPI API + the built React frontend) on ECS Fargate,
behind an Application Load Balancer, with RDS Postgres and ElastiCache Redis. All infrastructure
is Terraform in `infra/`.

## Architecture

```
            internet
               │  HTTP :80
        ┌──────▼──────┐
        │     ALB     │  health check: /health/live
        └──────┬──────┘
               │ :8000
   ┌───────────▼───────────┐      public subnets (2 AZs)
   │ ECS Fargate service   │      2 tasks × 0.25 vCPU / 512 MiB
   │ API + static frontend │      image from ECR
   └─────┬───────────┬─────┘
         │           │            private subnets (no internet route)
   ┌─────▼────┐ ┌────▼──────────┐
   │ RDS      │ │ ElastiCache   │
   │ Postgres │ │ Redis 7       │
   │ 16       │ │ (1 node)      │
   └──────────┘ └───────────────┘
```

| Component | Terraform | Notes |
|---|---|---|
| Network | `network.tf` | VPC, 2 public + 2 private subnets. No NAT gateway: tasks get public IPs to reach ECR/SSM, but their security group only admits the ALB. |
| Load balancer | `alb.tf` | HTTP only (no custom domain, so no ACM certificate). WebSockets work through it natively. |
| Compute | `ecs.tf` | Fargate service with rolling deploys and a circuit breaker that rolls back failed deploys. |
| Data | `data.tf` | RDS `db.t4g.micro` and ElastiCache `cache.t4g.micro`, single-AZ. |
| Registry | `ecr.tf` | Immutable tags (one tag per git SHA), keeps the last 20 images. |
| Secrets | `data.tf` | `DATABASE_URL` and `JWT_SECRET` as SSM SecureStrings, injected into the task. |
| CI/CD | `iam.tf` | A GitHub OIDC role so Actions can deploy without long-lived AWS keys. |
| State | `infra/bootstrap` | S3 bucket (versioned, encrypted) + DynamoDB lock table. |

**Cost:** roughly $0.11/hour (about $2.65/day or $80/month) at on-demand prices: Fargate,
ALB, RDS, ElastiCache and four public IPv4 addresses make up nearly all of it.

## Prerequisites

- An AWS account and credentials for a user or role that can manage VPC, ECS, ECR, RDS,
  ElastiCache, ELB, IAM, SSM, S3, DynamoDB and CloudWatch Logs.
- AWS CLI v2, Terraform ≥ 1.6, Docker with `buildx`, and `jq`.
- The region defaults to `us-east-2` (`aws_region` in both stacks). Change it there if needed.

```bash
aws sts get-caller-identity   # confirm which account you're about to deploy into
```

## 1. Create the Terraform state backend (once)

```bash
cd infra/bootstrap
terraform init
terraform apply                                       # S3 bucket + DynamoDB lock table
terraform output -raw backend_config > ../app/backend.hcl   # gitignored
```

## 2. Create the stack

```bash
cd ../app
terraform init -backend-config=backend.hcl
terraform plan -out=app.tfplan    # review: about 43 resources
terraform apply app.tfplan        # RDS takes the longest (~8 min)

terraform output api_url          # http://<alb-dns-name>
```

The task definition initially points at an `:latest` image that doesn't exist yet, so the
service has no healthy tasks until step 4 deploys a real image. That's expected on a first deploy.

If your account restricts RDS backup retention (some limited/free-tier plans do), lower
`backup_retention_period` in `data.tf`.

## 3. Build and push the image

The tasks run on x86_64, so build for `linux/amd64` (the frontend stage runs natively either way).

```bash
cd ../..                                   # repo root
REGION=us-east-2
REPO=$(terraform -chdir=infra/app output -raw ecr_repository_url)
TAG=$(git rev-parse --short=12 HEAD)

aws ecr get-login-password --region $REGION | docker login --username AWS --password-stdin "${REPO%%/*}"
docker buildx build --platform linux/amd64 -t "$REPO:$TAG" --push .
```

## 4. Migrate, seed and deploy

This is what the CI deploy job does: register a task definition revision with the new image, run
migrations (and, the first time, the seed) as one-off tasks from that revision, then roll the service.

```bash
V=$(terraform -chdir=infra/app output -json github_variables)
CLUSTER=$(jq -r .ECS_CLUSTER <<<"$V"); SERVICE=$(jq -r .ECS_SERVICE <<<"$V")
FAMILY=$(jq -r .ECS_TASK_FAMILY <<<"$V"); SUBNETS=$(jq -r .ECS_SUBNETS <<<"$V")
SG=$(jq -r .ECS_SECURITY_GROUP <<<"$V")
export AWS_REGION=$REGION AWS_PAGER=""

# Register a revision that uses the new image.
aws ecs describe-task-definition --task-definition "$FAMILY" --query taskDefinition \
  | jq --arg img "$REPO:$TAG" '.containerDefinitions[0].image=$img
      | del(.taskDefinitionArn,.revision,.status,.requiresAttributes,.compatibilities,.registeredAt,.registeredBy)' \
  > /tmp/taskdef.json
TD=$(aws ecs register-task-definition --cli-input-json file:///tmp/taskdef.json \
  --query taskDefinition.taskDefinitionArn --output text)

# Run a one-off command from that revision and fail if it exits non-zero.
NET="{\"awsvpcConfiguration\":{\"subnets\":[\"${SUBNETS//,/\",\"}\"],\"securityGroups\":[\"$SG\"],\"assignPublicIp\":\"ENABLED\"}}"
one_off() {
  local arn
  arn=$(aws ecs run-task --cluster "$CLUSTER" --task-definition "$TD" --launch-type FARGATE \
    --network-configuration "$NET" \
    --overrides "{\"containerOverrides\":[{\"name\":\"api\",\"command\":$1}]}" \
    --query 'tasks[0].taskArn' --output text)
  aws ecs wait tasks-stopped --cluster "$CLUSTER" --tasks "$arn"
  test "$(aws ecs describe-tasks --cluster "$CLUSTER" --tasks "$arn" \
    --query 'tasks[0].containers[0].exitCode' --output text)" = 0
}

one_off '["alembic","upgrade","head"]'     # migrations (backward compatible with the running code)
one_off '["python","-m","app.seed"]'       # sample library; idempotent, needed only once

aws ecs update-service --cluster "$CLUSTER" --service "$SERVICE" --task-definition "$TD" > /dev/null
aws ecs wait services-stable --cluster "$CLUSTER" --services "$SERVICE"
```

To create the first admin, run one more one-off task:
`one_off '["python","-m","app.manage","create-admin","you@virginia.edu","a-long-password"]'`.

Logs: `aws logs tail /ecs/hooseat --follow`.

## 5. Verify

```bash
URL=$(terraform -chdir=infra/app output -raw api_url)
curl -s $URL/health          # {"status":"ok","database":"ok","redis":"ok"}
open $URL                    # the web app: sign up with a @virginia.edu address
```

Then check one booking end to end in the browser: pick tomorrow, tap a free seat, hold it
(a 5-minute countdown appears), confirm, and cancel it again. In a second browser window
signed in as another user, the seat should change colour live at each step.
[api.md](api.md) has the same flow as `curl` commands for the API.

## 6. Continuous deployment (optional)

`.github/workflows/ci-cd.yml` runs tests and Terraform checks on every push, and on pushes to
`main` repeats steps 3–4 automatically once these repository **variables** are set
(Settings → Secrets and variables → Actions → Variables):

```bash
terraform -chdir=infra/app output github_variables
# AWS_DEPLOY_ROLE_ARN, ECR_REPOSITORY, ECS_CLUSTER, ECS_SERVICE,
# ECS_TASK_FAMILY, ECS_SUBNETS, ECS_SECURITY_GROUP
```

Until `AWS_DEPLOY_ROLE_ARN` is set, the deploy job is skipped.

## Production hardening

This setup is sized for a demo. Before real use: add a domain with an ACM certificate and an
HTTPS listener (also required for some browser APIs on the frontend), enable Multi-AZ and
deletion protection on RDS with longer backups, and move tasks to private subnets behind a NAT
gateway or VPC endpoints.

## Teardown

```bash
cd infra/app && terraform destroy
```

RDS is configured with `skip_final_snapshot = true`, so its data is deleted. The state bucket in
`infra/bootstrap` has `prevent_destroy`; remove that lifecycle block first if it should go too.
