# HooSeat

Real-time seat reservations for UVA libraries. Students see a live floor map,
hold a seat for a block of 30-minute slots, and confirm the booking. Built to
stay correct when thousands of students race for the same seats.

**Measured** (details in [docs/load-test-results.md](docs/load-test-results.md)):
2,500 simulated students raced for 50 seats. Results: **0 double-bookings**,
50 seats booked by 50 different students, 222,659 requests with 0 failures,
seat-map p95 of **6 ms** over the run (220–520 ms during the 10-second spawn
burst), and 60/60 WebSocket clients receiving every update.

- **Stack:** Python 3.13 · FastAPI · Pydantic v2 · SQLAlchemy 2 (async) + Alembic · PostgreSQL 16 · Redis 7
- **Infra:** AWS ECS Fargate · RDS · ElastiCache · ALB · ECR · Terraform · GitHub Actions
- **Tests:** 121 pytest tests (pytest-asyncio + httpx), including 60-way races and Redis-outage scenarios · Locust load tests

## Architecture

```mermaid
flowchart LR
    client["Browser / phone"]

    subgraph aws["AWS us-east-2"]
        alb["Application Load Balancer<br/>HTTP + WebSocket"]
        subgraph ecs["ECS Fargate service (2+ tasks)"]
            api1["API task<br/>FastAPI · WebSocket hub<br/>hold sweeper"]
            api2["API task<br/>FastAPI · WebSocket hub<br/>hold sweeper"]
        end
        redis[("ElastiCache Redis<br/>holds (Lua) · rate limits<br/>seat-map cache · pub/sub")]
        pg[("RDS Postgres<br/>users · bookings<br/>UNIQUE(seat, slot)")]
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

The hold → confirm flow, and which layer stops what:

```mermaid
sequenceDiagram
    autonumber
    participant S as Student
    participant API
    participant R as Redis
    participant P as Postgres

    S->>API: POST /holds {seat, 10:00–12:00}
    API->>R: Lua: if any hold:{seat}:{slot} exists → fail,<br/>else SET all 4 slot keys PX 5 min (atomic)
    R-->>API: ok (everyone else racing gets 409 here)
    API->>P: any of these slots already booked?
    API-->>S: 201 {hold_id, hold_token (signed), expires_at}
    API--)R: PUBLISH floor:{id} "held" → every API instance → WebSockets

    S->>API: POST /bookings {hold_token} + Idempotency-Key
    API->>P: same Idempotency-Key already used? → return that booking
    API->>R: do I still own every slot key? (MGET)
    API->>P: BEGIN · lock my user row · re-check key ·<br/>1 active booking? · INSERT reservation + 4 slot rows · COMMIT
    Note over P: UNIQUE(seat_id, slot_start) rejects<br/>any second booking, even if Redis failed
    API->>R: release hold keys · bump seat-map version · PUBLISH "booked"
    API-->>S: 201 booking (a retry with the same key gets the same 201)
```

## Run it locally

Requires Docker.

```bash
cp .env.example .env              # optional; compose sets working defaults
docker compose up -d --build      # api on :8000, postgres on :5433, redis on :6379
docker compose exec api python -m app.seed                          # sample library, 2 floors, 20 seats
docker compose exec api python -m app.manage create-admin admin@virginia.edu 'a-long-password'
open http://localhost:8000         # the web app (sign up with any @virginia.edu address)
open http://localhost:8000/docs    # interactive API docs
```

### Web app

A small React + TypeScript (Vite, Tailwind) app in `frontend/`: log in or sign up, then one page
with the floor map. Pick a floor, a date and a block of 30-minute slots, tap a free seat, hold it
(5-minute countdown), confirm (the app sends an `Idempotency-Key`), or cancel your booking. Seats are
coloured free / taken / mine and change live over the floor's WebSocket.

The Docker image builds it in a Node stage and FastAPI serves the static files at `/`
(`app/core/frontend.py`), so the UI and API share one origin locally and behind the ALB.
After changing the frontend, `docker compose up -d --build` picks it up. For hot reload instead:

```bash
cd frontend && npm install && npm run dev   # http://localhost:5173, proxies API + WebSocket to :8000
```

A full booking from the command line:

```bash
API=http://localhost:8000
curl -s -X POST $API/auth/register -H 'content-type: application/json' \
  -d '{"email":"wahoo@virginia.edu","password":"correct horse battery"}'
TOKEN=$(curl -s -X POST $API/auth/login -H 'content-type: application/json' \
  -d '{"email":"wahoo@virginia.edu","password":"correct horse battery"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
AUTH="Authorization: Bearer $TOKEN"

DAY=$(python3 -c 'import datetime; print(datetime.date.today() + datetime.timedelta(days=1))')
curl -s $API/libraries -H "$AUTH"                              # find a floor
curl -s "$API/floors/1/seatmap?day=$DAY" -H "$AUTH"            # who's busy when

HOLD=$(curl -s -X POST $API/holds -H "$AUTH" -H 'content-type: application/json' \
  -d "{\"seat_id\":1,\"slot_start\":\"${DAY}T15:00:00Z\",\"slot_end\":\"${DAY}T17:00:00Z\"}")
HOLD_TOKEN=$(echo "$HOLD" | python3 -c 'import sys,json;print(json.load(sys.stdin)["hold_token"])')

curl -s -X POST $API/bookings -H "$AUTH" -H "Idempotency-Key: $(uuidgen)" \
  -H 'content-type: application/json' -d "{\"hold_token\":\"$HOLD_TOKEN\"}"
```

Live updates: connect a WebSocket to `ws://localhost:8000/ws/floors/1?token=$TOKEN`.
Bookings open 14 days ahead; times must be on :00 or :30.

### Tests

```bash
docker compose exec api pytest -q        # 121 tests, ~6 s
```

Tests run against a separate `hooseat_test` database and Redis DB 15; the
fixtures refuse to run against anything else.

### Load test

```bash
loadtests/run.sh 2500 250 3m 60   # users, spawn rate/s, duration, WebSocket clients
```

This starts the API with 4 workers, seeds 2,500 students and a 50-seat floor,
runs Locust (4 processes) plus 60 WebSocket listeners, then runs
`loadtests/verify.sql` against Postgres. Results land in `loadtests/results/`.
Afterwards, `docker compose up -d` returns the API to dev mode.

## API

| Area | Endpoints |
|---|---|
| Auth | `POST /auth/register` (@virginia.edu only) · `POST /auth/login` · `POST /auth/refresh` · `POST /auth/logout` · `GET /auth/me` |
| Browse | `GET /libraries` · `GET /libraries/{id}` · `GET /floors/{id}` · `GET /floors/{id}/seatmap?day=` |
| Holds | `POST /holds` · `GET /holds/current` · `DELETE /holds/{id}` |
| Bookings | `POST /bookings` (needs `Idempotency-Key`) · `GET /bookings` · `GET /bookings/{id}` · `POST /bookings/{id}/cancel` |
| Live | `WS /ws/floors/{id}?token=` |
| Admin | `POST/PATCH/DELETE /admin/libraries…`, `…/floors…`, `…/seats…` · `GET /admin/metrics` |
| Ops | `GET /health` (Postgres + Redis) · `GET /health/live` (process only; used by the ALB) |

Errors are JSON `{"detail": "...", "code": "seat_unavailable"}`, where `code`
is stable for clients to branch on. 429 responses carry `Retry-After`.

## Design decisions (short version)

The reasoning, tradeoffs and failure scenarios are in
**[docs/DESIGN.md](docs/DESIGN.md)**. In brief:

1. **Postgres is the source of truth; Redis is the fast path.** A
   `reservation_slots` row per booked 30-minute slot with
   `UNIQUE(seat_id, slot_start)` makes double-booking impossible at the
   database level, whatever Redis does.
2. **Holds are one atomic Lua script** over every slot key in the block
   (`hold:{seat_id}:{slot}`, 5-minute TTL). All-or-nothing, so overlapping
   blocks can't deadlock or half-succeed.
3. **Confirm is idempotent** through a `UNIQUE(user_id, idempotency_key)`
   constraint, plus a per-user row lock that also enforces "one active
   booking per user".
4. **Failure modes are chosen per operation:** without Redis, new holds fail
   closed (503); confirming an already-signed hold fails open (Postgres
   decides); rate limits fail open; seat maps fall back to Postgres.
5. **Seat-map cache uses versioned keys** (bumped on every change) rather than
   delete-on-write, which closes the stale-repopulation race, plus
   single-flight against stampedes.
6. **WebSocket fan-out uses Redis pub/sub**, so an update made on any API
   instance reaches clients connected to every instance.
7. **Expired holds** are swept by every instance, claimed with `ZREM` so each
   is counted once, logged, counted in `metrics:holds_expired`, and recorded
   as an `EXPIRED` row.

## Deploying to AWS

Nothing here has been applied; the Terraform only passes `fmt` and `validate`.
Applying it creates billable resources: roughly **$75/month** at us-east-2
on-demand list prices (ALB ≈ $16, Fargate 2 × 0.25 vCPU ≈ $18, RDS
db.t4g.micro + storage ≈ $14, ElastiCache cache.t4g.micro ≈ $12, public IPv4
addresses ≈ $15). That's an estimate; check current pricing.

```bash
# 1. State backend (once)
cd infra/bootstrap && terraform init && terraform apply
terraform output -raw backend_config > ../app/backend.hcl

# 2. The stack
cd ../app && terraform init -backend-config=backend.hcl && terraform apply
terraform output github_variables     # copy each into GitHub → Settings → Variables

# 3. Push to main: CI tests, builds, pushes to ECR, runs migrations, deploys.
#    (Until step 2's variables exist, the deploy job is skipped.)
terraform output api_url

# 4. First admin, as a one-off task:
#    aws ecs run-task ... --overrides '{"containerOverrides":[{"name":"api",
#      "command":["python","-m","app.manage","create-admin","you@virginia.edu","..."]}]}'
```

The service is created before any image exists, so its tasks fail to start
until the first CI deploy pushes one; that's expected on day one.

Notable infrastructure choices:
- **No NAT gateway** (saves about $32/month): tasks run in public subnets with
  public IPs, but their security group only admits the ALB. RDS and Redis are
  in private subnets with no internet route.
- **No HTTPS**: there's no custom domain, and ACM certificates need one. Add a
  domain, an ACM certificate and a 443 listener before real users.
- **GitHub OIDC** instead of stored AWS keys; only `main` of this repo can
  assume the deploy role.
- **`--timeout-keep-alive 75`** in uvicorn, longer than the ALB's 60 s idle
  timeout, so the ALB never reuses a connection the app already closed (which
  shows up as 502s).

## Project layout

```
app/
  api/        routers (thin: parse, call a service, shape the response)
  services/   business logic: holds, bookings, auth, rate_limit, seatmap, events, ws_hub, catalog
  models/     SQLAlchemy models        schemas/  Pydantic request/response models
  core/       config, db, redis, security (JWT/bcrypt), errors, clock, frontend (serves the SPA)
frontend/     React + TypeScript web app (built into the image, served at /)
alembic/      migrations (0001 schema · 0002 hold_id · 0003 roles + refresh tokens)
tests/        pytest suite
loadtests/    Locust scenario, WebSocket listeners, integrity SQL, runner
infra/        Terraform: bootstrap/ (state backend) and app/ (the stack)
docs/         design notes, load-test results, deployment
.github/      CI/CD workflow
```
