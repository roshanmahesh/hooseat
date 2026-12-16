# HooSeat

A seat reservation app for UVA libraries. Students open a live floor map, hold a seat for a
block of 30-minute slots, and confirm the booking. Bookings stay consistent under heavy concurrent load, with each seat going to exactly one student.

![Floor map with free, taken and booked seats, and the booking panel](docs/screenshots/floor-map.png)

## Results

After load testing locally with 2,500 simulated students racing for 50 seats in the same slot:

- 0 double-bookings. All 50 seats went to 50 different students.
- 222,659 requests with 0 failures.
- Seat-map reads had a p95 of 6 ms over the run, and 220 to 520 ms during the 10-second ramp-up.
- 60 of 60 WebSocket clients received every seat update.

The full write-up, including the earlier runs and what I fixed between them, is in
[docs/load-test-results.md](docs/load-test-results.md).

## Stack

- Backend: Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2 (async) with Alembic, PostgreSQL 16, Redis 7
- Frontend: React and TypeScript with Vite and Tailwind, built into the same Docker image and served by FastAPI
- Infrastructure: AWS ECS Fargate, RDS, ElastiCache, ALB and ECR, managed with Terraform, deployed by GitHub Actions
- Tests: 121 pytest tests, including 60-way booking races and Redis outages, plus Locust load tests

## Architecture

```mermaid
flowchart LR
    client["Browser / phone"]

    subgraph aws["AWS"]
        alb["Application Load Balancer<br/>HTTP + WebSocket"]
        subgraph ecs["ECS Fargate service (2+ tasks)"]
            api1["API task<br/>FastAPI, WebSocket hub,<br/>hold sweeper"]
            api2["API task<br/>FastAPI, WebSocket hub,<br/>hold sweeper"]
        end
        redis[("ElastiCache Redis<br/>holds (Lua), rate limits,<br/>seat-map cache, pub/sub")]
        pg[("RDS Postgres<br/>users, bookings,<br/>UNIQUE(seat, slot)")]
        ecr[("ECR")]
    end

    gha["GitHub Actions"]

    client -- "REST + ws://" --> alb
    alb --> api1 & api2
    api1 & api2 -- "SET NX via Lua, sliding windows,<br/>cache GET/SET, PUBLISH/PSUBSCRIBE" --> redis
    api1 & api2 -- "transactions, final double-booking guard" --> pg
    gha -- "OIDC: push image, migrate, deploy" --> ecr
    ecr -. image .-> ecs
```

A hold locks every 30-minute slot in the block at once with a Redis Lua script, so only one
student can hold a seat for a given time. Confirming writes one row per slot to Postgres, where
a unique constraint on (seat, slot) blocks a second booking even if Redis is down. Seat changes
go out over WebSockets, and Redis pub/sub carries them between API instances.

## Run it locally

You need Docker.

```bash
docker compose up -d --build      # API on :8000, Postgres on :5433, Redis on :6379
docker compose exec api python -m app.seed                # a sample library with 2 floors and 20 seats
docker compose exec api python -m app.manage create-admin admin@virginia.edu 'a-long-password'
open http://localhost:8000         # the web app; sign up with any @virginia.edu address
open http://localhost:8000/docs    # interactive API docs

docker compose exec api pytest -q  # 121 tests, about 6 seconds
```

For frontend hot reload, run `cd frontend && npm install && npm run dev` and open
http://localhost:5173. The API reference and a full booking with curl are in
[docs/api.md](docs/api.md).

## Design

[docs/DESIGN.md](docs/DESIGN.md) walks through how double-booking is prevented, why each piece
is built the way it is, what happens when Redis or Postgres fails, and what I would improve next.

## Deploying to AWS

I deployed HooSeat to AWS with the Terraform in `infra/`: two ECS Fargate tasks behind an ALB,
RDS Postgres, ElastiCache Redis and ECR. I verified it end to end through the load balancer
(health check, sign-up, hold, confirm, cancel, and live updates in the web app), then tore it
down with `terraform destroy` so it wouldn't keep costing money.

Running it costs roughly $75 to $80 a month at on-demand prices: about $16 for the ALB, $18 for
Fargate (2 tasks at 0.25 vCPU), $14 for RDS db.t4g.micro with storage, $12 for ElastiCache
cache.t4g.micro and $15 for public IPv4 addresses.

```bash
# 1. State backend (once)
cd infra/bootstrap && terraform init && terraform apply
terraform output -raw backend_config > ../app/backend.hcl

# 2. The stack
cd ../app && terraform init -backend-config=backend.hcl && terraform apply
terraform output github_variables     # copy each into GitHub repo Settings > Variables

# 3. Push to main. CI runs the tests, builds the image, pushes it to ECR,
#    runs migrations and deploys. The deploy job is skipped until step 2's variables exist.
terraform output api_url
```

[docs/deployment.md](docs/deployment.md) has the full guide, including a manual deploy,
seeding, creating an admin and teardown.
