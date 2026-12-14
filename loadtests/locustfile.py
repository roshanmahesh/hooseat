"""2,500 students race for 50 seats in the same 2-hour slot.

Each simulated student:
  1. on start, races: load the seat map, pick a random seat that looks free
     for the target slot, hold it, confirm it. On losing (409/410) they look
     again, up to 3 attempts, like a real person clicking another seat.
  2. then keeps browsing: re-reads the seat map every 1-3 s for the rest of
     the run. This is what the seat-map p95 target is measured on.

Expected 409s (seat taken) and 410s (hold lost) are counted as successful
requests: they're the system working. Failures are anything else: 5xx,
429s, timeouts, connection errors.

Run headless (see loadtests/run.sh):
    locust -f locustfile.py --headless -u 2500 -r 250 -t 3m --host http://api:8000
"""

import json
import os
import random
import threading
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path

from locust import FastHttpUser, between, events, task
from locust.exception import StopUser

DATA_FILE = Path(os.environ.get("HOOSEAT_DATA", Path(__file__).parent / "data" / "run.json"))
RESULTS_DIR = Path(os.environ.get("HOOSEAT_RESULTS", Path(__file__).parent / "results"))
MAX_ATTEMPTS = 3

DATA = json.loads(DATA_FILE.read_text())
SLOT_START = datetime.fromisoformat(DATA["slot_start"])
SLOT_END = datetime.fromisoformat(DATA["slot_end"])
SEATMAP_URL = f"/floors/{DATA['floor_id']}/seatmap?day={DATA['day']}"

_lock = threading.Lock()
_next_token = 0
outcomes: Counter = Counter()


def _take_token(environment) -> str | None:
    """Hand each simulated user a distinct student.

    With --processes N, every worker process imports this module separately,
    so tokens are partitioned by worker index (worker i takes i, i+N, ...)
    to keep two processes from ever using the same student.
    """
    global _next_token
    runner = environment.runner
    index = getattr(runner, "worker_index", 0) or 0
    stride = max(1, int(os.environ.get("HOOSEAT_PROCESSES", "1")))
    mine = DATA["tokens"][index::stride]
    with _lock:
        if _next_token >= len(mine):
            return None
        token = mine[_next_token]
        _next_token += 1
        return token


def _free_seats(seat_map: dict) -> list[int]:
    free = []
    for seat in seat_map["seats"]:
        if not any(
            datetime.fromisoformat(b["start"]) < SLOT_END and datetime.fromisoformat(b["end"]) > SLOT_START
            for b in seat["busy"]
        ):
            free.append(seat["id"])
    return free


class Student(FastHttpUser):
    wait_time = between(1, 3)

    def on_start(self) -> None:
        token = _take_token(self.environment)
        if token is None:
            raise StopUser()
        self.auth = {"Authorization": f"Bearer {token}"}
        self.race()

    def seat_map(self) -> dict | None:
        with self.client.get(
            SEATMAP_URL, headers=self.auth, name="GET /floors/[id]/seatmap", catch_response=True
        ) as r:
            if r.status_code != 200:
                # status 0 = no HTTP response at all; r.error says why.
                r.failure(f"{r.status_code} {r.error!r}"[:160])
                return None
            outcomes[f"seatmap_cache_{r.headers.get('X-Cache', '?').lower()}"] += 1
            return r.json()

    def race(self) -> None:
        for _ in range(MAX_ATTEMPTS):
            seat_map = self.seat_map()
            if seat_map is None:
                continue
            free = _free_seats(seat_map)
            if not free:
                outcomes["saw_sold_out"] += 1
                return
            seat_id = random.choice(free)

            with self.client.post(
                "/holds",
                json={"seat_id": seat_id, "slot_start": DATA["slot_start"], "slot_end": DATA["slot_end"]},
                headers=self.auth,
                name="POST /holds",
                catch_response=True,
            ) as r:
                if r.status_code == 201:
                    hold = r.json()
                    outcomes["hold_won"] += 1
                elif r.status_code == 409:
                    r.success()
                    outcomes["hold_lost_409"] += 1
                    continue
                else:
                    r.failure(f"{r.status_code} {r.text[:120]}")
                    outcomes[f"hold_error_{r.status_code}"] += 1
                    continue

            with self.client.post(
                "/bookings",
                json={"hold_token": hold["hold_token"]},
                headers={**self.auth, "Idempotency-Key": uuid.uuid4().hex},
                name="POST /bookings",
                catch_response=True,
            ) as r:
                if r.status_code == 201:
                    outcomes["booking_confirmed"] += 1
                    return
                if r.status_code in (409, 410):
                    r.success()
                    outcomes[f"booking_lost_{r.status_code}"] += 1
                    continue
                r.failure(f"{r.status_code} {r.text[:120]}")
                outcomes[f"booking_error_{r.status_code}"] += 1
        outcomes["gave_up_after_attempts"] += 1

    @task
    def browse(self) -> None:
        self.seat_map()


@events.quitting.add_listener
def _write_outcomes(environment, **_kwargs) -> None:
    # One file per process; run.sh sums them. The master in --processes mode
    # runs no users and has nothing to write.
    if not outcomes:
        return
    index = getattr(environment.runner, "worker_index", 0) or 0
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / f"outcomes-{index}.json").write_text(json.dumps(dict(sorted(outcomes.items())), indent=2))
