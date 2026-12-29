# Load test results

All numbers below are measured, not estimated. Raw Locust CSVs, outcome counts,
WebSocket results and the SQL integrity output for each run are in
[`docs/load-test-runs/`](load-test-runs/).

## Scenario

- **2,500 simulated students race for 50 seats in the same slot**: one floor,
  50 seats, every student wants the same 2-hour block tomorrow 14:00–16:00
  (campus time).
- Each student loads the seat map, picks a random seat that looks free, holds
  it, and confirms it. On losing (409/410) they look again, up to 3 attempts.
  After that they keep re-reading the seat map every 1–3 s until the run ends.
  Those reads are what the seat-map p95 target is measured on.
- **60 WebSocket clients** watch the floor for the whole run.
- Expected losses (409 seat taken, 410 hold lost) count as successful
  requests, because that's the system working. Failures are everything else:
  5xx, 429, timeouts, connection errors.

**Targets:** zero double-bookings · seat-map p95 < 100 ms · 50+ WebSocket clients receiving updates.

## Environment

Everything on one laptop, so absolute numbers are a floor, not a ceiling:

| | |
|---|---|
| Host | Apple M3, macOS 26.5, Docker 29.1.3 |
| Docker VM | 8 vCPU, 7.6 GiB RAM, shared by API, Postgres, Redis **and** the load generator |
| API | 4 uvicorn workers (uvloop/httptools), no reload, no access log, DB pool 10+10 per worker |
| Postgres / Redis | postgres:16 (`max_connections=200`), redis:7, stock settings |
| Load generator | Locust 2.48.0, `FastHttpUser`, 4 processes, spawn rate 250 users/s (all 2,500 in 10 s), 3 min |

## How to run it

```bash
loadtests/run.sh 2500 250 3m 60   # users, spawn rate per second, duration, WebSocket clients
```

The script restarts the API with 4 workers, seeds 2,500 students and a 50-seat floor, then
runs Locust (4 processes) and 60 WebSocket listeners. When the run ends it checks Postgres with
`loadtests/verify.sql`. Results go to `loadtests/results/`. Run `docker compose up -d`
afterwards to put the API back in dev mode.

## Final result (run 3)

| Metric | Result | Target |
|---|---|---|
| Total requests | **222,659** | |
| Failures | **0 (0.00%)** | |
| Throughput | 1,237 req/s overall | |
| Seat map p50 / p95 / p99 | **2 ms / 6 ms / 150 ms** (222,386 requests) | p95 < 100 ms ✅ |
| `POST /holds` p50 / p95 / p99 | 240 / 630 / 790 ms (223 requests) | |
| `POST /bookings` p50 / p95 / p99 | 310 / 590 / 690 ms (50 requests) | |
| All requests p50 / p95 / p99 | 2 / 7 / 160 ms | |
| **Double-booked slots** | **0** | 0 ✅ |
| Overlapping confirmed reservations (range check) | 0 | 0 |
| Users with >1 active booking | 0 | 0 |
| Confirmed bookings / distinct seats / distinct winners | 50 / 50 / 50 | |
| WebSocket clients connected / receiving updates | **60 / 60** | 50+ ✅ |
| Seat updates received | 6,000 total: exactly 100 per client (50 `held` + 50 `booked`) | |
| WebSocket errors | 0 | |

Race outcomes (summed across the 4 Locust processes):

| Outcome | Count |
|---|---|
| Holds won | 50 |
| Holds lost (409: seat taken) | 173 |
| Bookings confirmed | 50 (every hold winner confirmed) |
| Students who saw the floor sold out | 2,450 (= 2,500 − 50) |
| Seat-map cache hits / misses | 221,779 / 607 (99.7% hit rate) |

All 50 seats were booked exactly once, by 50 different students, and nobody
else got anything.

### The honest caveat: the spawn burst

The whole-run p95 of 6 ms is dominated by the 2.5 minutes of steady browsing.
**The race itself happens in the first ~10 s, while users spawn at 250/s**, and
that window is much slower. Locust's rolling aggregate (all endpoints) during
the burst:

| Seconds into run | Users | p50 | p95 | p99 |
|---|---|---|---|---|
| 4 | 750 | 140 ms | 520 ms | 830 ms |
| 6 | 1,500 | 72 ms | 370 ms | 650 ms |
| 10 | 2,500 | 44 ms | 270 ms | 510 ms |
| 15 | 2,500 | 3 ms | 220 ms | 420 ms |
| 60 | 2,500 | 2 ms | 100 ms | 250 ms |
| 180 (end) | 2,500 | 2 ms | 7 ms | 160 ms |

So during the burst, seat-map p95 was **over** the 100 ms target. The hold and
confirm p95s of ~600 ms come entirely from that window (every hold and confirm
happens in it). Causes, in likely order: 2,500 new TCP connections in 10 s on
a shared 8-vCPU VM; cache misses while the floor changes 100 times in a few
seconds (each change bumps the version); and every request's auth lookup and
rate-limit script competing with the booking writes.

## How we got here: earlier runs

The first two full runs missed the target. Both turned out to be test-setup
problems, not application problems. Recorded here because they're real
measurements and the fixes are instructive.

| Run | Setup | Requests | Failures | Seat map p50 / p95 / p99 | Double-bookings | WS clients receiving |
|---|---|---|---|---|---|---|
| 1 | API accidentally **1 worker**; Locust 1 process | 142,855 | 11,974 (8.4%) | 460 / 4,200 / 7,100 ms | 0 | 60/60 |
| 2 | API 4 workers; Locust 1 process | 199,531 | 28,416 (14.2%) | 38 / 1,400 / 4,500 ms | 0 | 60/60 |
| 3 | API 4 workers; Locust 4 processes; keep-alive 75 s | 222,659 | **0** | **2 / 6 / 150 ms** | 0 | 60/60 |

**Run 1: the API was running one process.** The load-test compose override
used a YAML folded block (`>`) for the command. More-indented lines in a
folded block keep their newlines, so `sh` ran `--workers 4 ...` as a separate
(failing) command and uvicorn started with defaults. Found by reading
`/proc` inside the container: one uvicorn process at 80% CPU and no worker
children. Fixed by writing the command as an exec-form list.

**Run 2: the load generator was the bottleneck.** With 4 API workers, `docker
stats` showed the API at ~190% of 800% available CPU, but the single Locust
process pinned at ~100% (one full core). A saturated Locust measures its own
queueing. Its delayed greenlets also left connections idle past uvicorn's
default **5 s** keep-alive timeout. The server closed them just as the client
reused them, so every failure was `OSError` (no HTTP response at all). A 40 s
probe run had zero errors; they built up as Locust fell behind.

Fixes for run 3:
1. Locust runs as 4 processes, with tokens partitioned by worker index so no
   two processes share a student.
2. uvicorn `--timeout-keep-alive 75`. This is also the production setting
   (Dockerfile). The ALB idle timeout is 60 s, and AWS's guidance is that the
   backend keep-alive must be longer, or the ALB intermittently returns 502s
   for requests sent on a socket the app just closed.

**Correctness held in every run, including the broken ones**: 0 double-booked
slots, 0 overlapping reservations, exactly 50 bookings on 50 distinct seats,
and all 60 WebSocket clients received all 100 updates. Overload made the
system slow and dropped connections, but it never made it wrong.

## How double-bookings were verified

`loadtests/verify.sql`, run against Postgres after each run (output in each
run's `verify.txt`):

1. Slots claimed by more than one CONFIRMED booking (via `reservation_slots`).
   The unique constraint makes this 0 by construction, so it's a sanity check.
2. **Overlapping CONFIRMED reservations on the same seat, compared by time
   range** (`tstzrange(a) && tstzrange(b)`). This doesn't trust
   `reservation_slots` at all, so it would catch a bug where a booking skipped
   writing its slot rows.
3. Users with more than one active CONFIRMED booking.
4. CONFIRMED reservations whose slot-row count doesn't match their duration.

All four returned 0 in every run.

## What this doesn't show

- **Production capacity.** One laptop VM ran the API, both datastores and the
  load generator. On Fargate the API gets its own CPUs, but RDS and
  ElastiCache add network round trips (~0.5–1 ms each, several per request).
- **Redis/Postgres failure under load.** Those paths are covered by the
  pytest suite (`tests/test_concurrency.py`), not by this load test.
- **The login path.** Tokens are minted directly (`loadtests/setup_data.py`).
  Login is deliberately limited to 5/min per IP, and all simulated users share
  one IP; 2,500 bcrypt checks would also measure password hashing rather than
  booking.
- **Burst latency is the weak spot.** If the opening seconds of a booking
  window matter most (they do), the next step is to make that phase cheaper:
  see "What I'd improve" in [DESIGN.md](DESIGN.md).
