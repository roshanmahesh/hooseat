output "api_url" {
  description = "Public URL (ALB DNS name). WebSockets: ws://<this host>/ws/floors/{id}?token=..."
  value       = "http://${aws_lb.main.dns_name}"
}

output "ecr_repository_url" {
  value = aws_ecr_repository.api.repository_url
}

output "github_deploy_role_arn" {
  description = "Set as the AWS_DEPLOY_ROLE_ARN repository variable in GitHub to enable deploys."
  value       = aws_iam_role.github_deploy.arn
}

# Everything the deploy workflow needs, ready to paste into GitHub repository variables.
output "github_variables" {
  value = {
    AWS_DEPLOY_ROLE_ARN = aws_iam_role.github_deploy.arn
    ECR_REPOSITORY      = aws_ecr_repository.api.name
    ECS_CLUSTER         = aws_ecs_cluster.main.name
    ECS_SERVICE         = aws_ecs_service.api.name
    ECS_TASK_FAMILY     = aws_ecs_task_definition.api.family
    ECS_SUBNETS         = join(",", aws_subnet.public[*].id)
    ECS_SECURITY_GROUP  = aws_security_group.api.id
  }
}
