# HooSeat: design notes

A plain-English walkthrough of how HooSeat works, why it's built this way, and
how it behaves when things go wrong. Code references are to `app/`.

---

## 1. The problem in one paragraph

A popular library seat opens up for Tuesday 2–4pm. Hundreds of students click
it within the same second. Exactly one of them must get it. Everyone else must
be told "taken" quickly, the floor map everyone is watching must update live,
and none of that can depend on everything going right: servers restart, Redis
can fail over, phones retry requests on flaky Wi-Fi, people double-click.

## 2. How double-booking is prevented (the walkthrough)

Think of it as three locks, each cheaper and earlier than the next, with the
last one being the only one that *has* to work.

```mermaid
sequenceDiagram
    autonumber
    participant S as Student
    participant API
    participant R as Redis
    participant P as Postgres

    S->>API: POST /holds {seat, 10:00 to 12:00}
    API->>R: Lua: if any hold:{seat}:{slot} exists, fail,<br/>else SET all 4 slot keys PX 5 min (atomic)
    R-->>API: ok (everyone else racing gets 409 here)
    API->>P: any of these slots already booked?
    API-->>S: 201 {hold_id, hold_token (signed), expires_at}
    API--)R: PUBLISH floor:{id} "held" to every API instance, then WebSockets

    S->>API: POST /bookings {hold_token} + Idempotency-Key
    API->>P: same Idempotency-Key already used? return that booking
    API->>R: do I still own every slot key? (MGET)
    API->>P: BEGIN, lock my user row, re-check key,<br/>1 active booking? INSERT reservation + 4 slot rows, COMMIT
    Note over P: UNIQUE(seat_id, slot_start) rejects<br/>any second booking, even if Redis failed
    API->>R: release hold keys, bump seat-map version, PUBLISH "booked"
    API-->>S: 201 booking (a retry with the same key gets the same 201)
```

**Lock 1: the hold (Redis, fast, temporary).** When you click a seat for
10:00–12:00, the server asks Redis to place a sticky note on each 30-minute
slot: `hold:{seat}:{10:00}`, `hold:{seat}:{10:30}`, and so on. One small Lua
script runs atomically inside Redis: *"if any of these notes already exists,
fail; otherwise put all of them up, each expiring in 5 minutes."* Redis runs
one script at a time, so two people can never both see "free". Out of 60
simultaneous clicks, one script succeeds and 59 get a 409 in about a
millisecond, without touching Postgres. (`services/holds.py`, `ACQUIRE_LUA`)

**Lock 2: the hold is still yours at confirm time.** Holds expire. If you
wait 6 minutes, your notes vanish and someone else may have put up theirs.
Before booking, the server checks that every slot note still carries your
hold's ID. If not, you get a 410 "hold expired". (`services/bookings.py`,
`confirm`)

**Lock 3: the database constraint (Postgres, permanent, the real guarantee).**
A confirmed booking writes one `reservations` row plus one `reservation_slots`
row per 30-minute slot, in a single transaction. `reservation_slots` has
`UNIQUE(seat_id, slot_start)`. Postgres physically refuses a second row for
the same seat and slot, no matter how the request got there. If Redis lost
its data, raced, or is completely down, the second booking's INSERT fails and
that user gets a 409. This is what the "Redis is down" tests prove: 60
clients with valid hold tokens confirm at once with Redis unreachable, and
exactly one succeeds. (`models/reservation.py`, `tests/test_concurrency.py`)

Why one row per slot instead of one row per booking? A unique index on a
booking's *start time* would miss overlaps: 10:00–12:00 and 10:30–11:00 start
at different times but collide. Per-slot rows turn "do these ranges overlap?"
into "do these two rows have the same key?", which a plain unique index
answers. (Alternative: a Postgres exclusion constraint on `tstzrange`. It's
elegant but needs the `btree_gist` extension, and its errors are less obvious.)

Two more rules ride on top:
- **One active booking per user.** "Active" means confirmed and not yet over;
  past bookings stay CONFIRMED and time decides what's past. This can't be a
  unique constraint, because it depends on the clock. So confirm takes a row
  lock on the user's own row (`SELECT ... FOR UPDATE`) before checking. Two
  confirms by the same person run one after the other; confirms by different
  people never wait on each other.
- **Idempotency.** Confirm requires an `Idempotency-Key` header, and
  `UNIQUE(user_id, idempotency_key)` in Postgres means a retried request can
  never create a second booking. It gets the original booking back with the
  same status code, plus `Idempotent-Replayed: true`.

## 3. Why each design choice

| Choice | Why | What it costs |
|---|---|---|
| Redis for holds | Turns away hundreds of losers in microseconds, keeping Postgres for the winners. TTL gives free expiry. | Another moving part; holds are lost if Redis loses data (acceptable: holds are 5-minute intents, not bookings). |
| Lua for multi-slot holds | All-or-nothing across 1–8 keys. With separate `SET NX` calls, two users wanting overlapping blocks can each grab half, both fail, and retry into each other (livelock). | All keys in one script must live on one Redis node. Fine for a single node; Redis Cluster would need hash tags. |
| Check Postgres *after* taking the Redis hold | Confirm releases its hold only after committing. So once you own the keys, any booking of those slots is already visible. Checking before would leave a gap: read "free", the other user commits and releases, then your hold lands on a booked slot. | One extra indexed query per hold. |
| Signed hold token | Confirm can verify "this user was granted this hold, unexpired" without Redis. That lets confirm keep working during a Redis outage. | Token is ~320 bytes; same signing key as auth tokens, with a `type` claim so they can't be swapped. |
| Postgres `UNIQUE(seat_id, slot_start)` as final guard | Correctness can't depend on a cache. Databases are built for exactly this. | Slot rows must be deleted on cancel (same transaction), otherwise the seat stays blocked. |
| Per-user row lock for the 1-active-booking rule | No constraint can express "at most one booking whose end is in the future". The lock serializes only that user's own requests. | A short lock per confirm; zero contention between users. |
| Idempotency key in the DB, not Redis | The guarantee must survive Redis failures and live as long as the booking. A unique constraint also handles two identical requests racing. | Keys are kept forever (they're on the reservation row). |
| Fail closed for new holds, fail open for confirm | Without Redis, handing out "holds" that exclude nobody is meaningless, so return 503. But a user who already got a valid hold should still be able to book, because Postgres decides. | During a Redis outage, nobody can *start* booking. That's the honest state. |
| Rate limits: sliding-window log in Redis | Fixed windows allow 2× bursts at the boundary, which matters for login throttling. The log gives exact `Retry-After`. Lua + Redis `TIME` keeps it atomic, with one clock for all instances. | O(limit) memory per user (≤120 entries). Fails open if Redis is down: rate limiting protects capacity, it isn't a correctness guard. |
| Versioned seat-map cache keys | Delete-on-write has a race: a slow reader builds the map, a writer deletes the cache, then the reader writes its stale map back. With a version counter, the stale map lands under an old version nobody reads. | Old entries linger until their 30 s TTL. |
| Single-flight on cache misses | Every booking bumps the version, so hundreds of readers miss at once. One build per process, and the rest await it. | Per process, not global (4 instances = up to 4 builds). |
| WebSockets + Redis pub/sub | The instance that handles your booking usually isn't the one holding your neighbour's socket. Pub/sub delivers each event to every instance. | Fire-and-forget: a client offline at that moment misses the event, so clients refetch the map on reconnect. |
| Refresh tokens stored and rotated | Access tokens (30 min) are stateless and never looked up. Refresh tokens last 7 days, so they need revocation: single-use, rotated each refresh, and reusing an old one revokes the whole login family (a theft signal). | A DB write per refresh. |
| Role read from the DB on every request | Demoting an admin takes effect immediately, not when their token expires. | A primary-key lookup per request. |
| `/health/live` for the load balancer | If the ALB probed `/health` (which checks Redis), a Redis outage would make ECS kill every task, even though booking still works through Postgres. | Dependency failures show up in `/health` and logs, not in task restarts. |
| No NAT gateway | Saves about $32/month. Tasks get public IPs but their security group only admits the ALB; data stores are private. | Tasks are internet-addressable at the network layer (blocked by SG). A NAT or VPC endpoints is the fix with budget. |

## 4. Failure scenarios

**Redis goes down.**
- New holds: 503 `holds_unavailable` (fail closed).
- Confirming a hold you already have: works. The signed token is verified,
  the Redis ownership check is skipped with a warning, and Postgres decides.
  Tested with 60 concurrent confirms for the same slot: exactly one wins.
- Seat map: built straight from Postgres, with bookings shown and holds
  unknown, flagged `"degraded": true`, not cached.
- Rate limits: allow everything, logged.
- Live updates: stop until Redis returns. The hub reconnects on its own.
- Health: `/health` reports `redis: error` (503); `/health/live` stays 200,
  so ECS doesn't churn tasks.

**Redis loses data (failover to a stale replica).** Alice's hold vanishes and
Bob gets a hold on the same slot. If Redis is up, Alice's confirm sees the
keys belong to Bob → 410. If Redis is also down, both reach Postgres and
exactly one booking is created. (`test_redis_data_loss_then_outage`)

**Duplicate requests.**
- Retry after a timeout: same `Idempotency-Key` → same booking, same 201.
- 20 identical requests at the same instant: the first commits. The rest
  either see its row, or hit the unique constraint and look it up, or find
  the hold already consumed and then find their own booking by key. All 20
  get the same booking. (`test_concurrent_replays_create_one_booking`)
- Same key reused for a *different* hold: 422 `idempotency_key_reused`
  rather than guessing.
- Double-click on cancel: the reservation row is locked; the second request
  waits, sees CANCELLED, and returns it (no error, no double event).

**Expired holds.**
- The 5-minute TTL frees the seat in Redis automatically, with no code
  involved.
- A sweeper in every API instance claims expired holds with `ZREM` on a
  sorted set. Only the instance whose `ZREM` returns 1 processes a given
  hold, so each expiry is logged once, increments `metrics:holds_expired`
  once, and is recorded as one `EXPIRED` row.
- The sweeper waits a 5 s grace period past expiry, so a confirm that started
  just before expiry can finish first. If one ever does slip through,
  `UNIQUE(hold_id)` means a hold is either CONFIRMED or EXPIRED, never both.
- Confirming after expiry: 410. Releasing after expiry: 404.
- Late release by the old holder when someone else now owns the slot: the
  release script deletes only keys that still hold *your* hold ID.

**Postgres goes down.** Nothing can be held or booked, which is correct,
since there's no source of truth (placing a hold also checks the seat and
existing bookings in Postgres). Requests fail with 500s, and `/health`
reports `database: error`. RDS Multi-AZ is the first upgrade for a real
launch.

**An API instance dies mid-request.** Before commit, the transaction rolls
back and the hold expires on its own. After commit but before the response,
the booking exists; the client's retry with the same Idempotency-Key gets it.

## 5. What the load test showed

2,500 students raced for 50 seats on one laptop (full report in
[load-test-results.md](load-test-results.md)):
- **0 double-bookings** (checked two independent ways), 50 bookings on 50
  seats by 50 different students.
- 222,659 requests, 0 failures; seat-map p50/p95/p99 = 2/6/150 ms.
- During the 10-second spawn burst, p95 was 220–520 ms. That's over target
  and documented, not hidden.
- 60/60 WebSocket clients received all 100 updates, across 4 worker
  processes (so through Redis pub/sub).
- The first two runs missed badly. One was a YAML bug that ran a single
  worker; the other was a saturated single-process load generator hitting
  keep-alive races. Correctness held even then. The keep-alive finding
  changed the production config: uvicorn keep-alive 75 s, longer than the
  ALB's 60 s idle timeout.

## 6. What I'd improve

1. **Make the opening burst cheaper.** It's the one place the latency target
   was missed, and the moment that matters most. Options: cache the auth
   user lookup for a few seconds; merge the version GET, cache GET and
   rate-limit check into one Redis round trip; debounce cache invalidation
   (rebuild at most every 100 ms per floor while bookings stream in); have
   the WebSocket push carry enough for clients to patch their map instead of
   refetching.
2. **HTTPS** with a domain and ACM certificate. Tokens currently cross the
   internet in plaintext via the ALB's HTTP URL.
3. **High availability for the data stores**: RDS Multi-AZ and an
   ElastiCache replica with automatic failover (the tests already cover
   failover data loss).
4. **Durable event delivery.** Pub/sub drops messages for disconnected
   clients. Redis Streams with per-client last-seen IDs would let a
   reconnecting client catch up instead of refetching.
5. **Observability**: Prometheus/OpenTelemetry metrics (hold win/loss rates,
   confirm latency, Postgres guard hits, cache hit rate, WebSocket counts),
   plus alarms. Today these are logs and one Redis counter.
6. **Autoscaling** the ECS service on CPU/request count, with a scheduled
   scale-up before known booking-window openings.
7. **Waitlist / fairness**: when a seat frees up, offer it to the first
   person waiting instead of whoever's refresh lands first.
8. **Private subnets + VPC endpoints** for tasks once budget allows.
9. **Expand/contract migrations enforced in CI**. Migrations run before the
   new code deploys, so each must be compatible with the old code.
