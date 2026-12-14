"""Races for the same seat. These are the tests that matter most: the system
exists to make sure exactly one person gets each seat."""

import asyncio
import uuid
from datetime import timedelta

from sqlalchemy import func, select, text

from app.core import clock
from app.core.db import SessionLocal
from app.core.redis import get_redis
from app.main import app
from app.models import Reservation, ReservationSlot, ReservationStatus
from app.services import holds
from tests.conftest import dead_redis, hold_body, slot_at

RACERS = 60


async def _double_bookings() -> int:
    """Slots claimed by more than one CONFIRMED booking. Must always be 0."""
    async with SessionLocal() as s:
        return await s.scalar(
            text(
                """
                SELECT count(*) FROM (
                  SELECT rs.seat_id, rs.slot_start
                  FROM reservation_slots rs
                  JOIN reservations r ON r.id = rs.reservation_id
                  WHERE r.status = 'CONFIRMED'
                  GROUP BY rs.seat_id, rs.slot_start
                  HAVING count(*) > 1
                ) d
                """
            )
        )


def _forged_hold(user, seat, start, slots=1) -> holds.Hold:
    """A validly signed hold that never went through Redis: what each client
    would be holding if the Redis layer had failed to keep them apart."""
    return holds.Hold(
        hold_id=uuid.uuid4().hex,
        user_id=user.id,
        seat_id=seat.id,
        floor_id=seat.floor_id,
        slot_start=start,
        slot_end=start + slots * timedelta(minutes=30),
        expires_at=clock.utcnow() + timedelta(minutes=5),
    )


async def test_many_users_race_for_one_seat_exactly_one_wins(client, seats, make_user):
    users = [await make_user() for _ in range(RACERS)]
    start = slot_at()

    async def attempt(headers, i):
        hold = await client.post("/holds", json=hold_body(seats[0].id, start, 2), headers=headers)
        if hold.status_code != 201:
            return hold.status_code
        confirm = await client.post(
            "/bookings",
            json={"hold_token": hold.json()["hold_token"]},
            headers={**headers, "Idempotency-Key": f"race-{i}"},
        )
        return confirm.status_code

    results = await asyncio.gather(*(attempt(h, i) for i, (_, h) in enumerate(users)))

    assert results.count(201) == 1, results
    assert results.count(409) == RACERS - 1
    async with SessionLocal() as s:
        assert await s.scalar(select(func.count()).select_from(Reservation)) == 1
        assert await s.scalar(select(func.count()).select_from(ReservationSlot)) == 2
    assert await _double_bookings() == 0


async def test_holds_race_exactly_one_redis_winner(client, seats, make_user):
    """Just the Redis layer: 60 simultaneous holds, one success."""
    users = [await make_user() for _ in range(RACERS)]
    start = slot_at()

    responses = await asyncio.gather(
        *(client.post("/holds", json=hold_body(seats[0].id, start), headers=h) for _, h in users)
    )

    codes = [r.status_code for r in responses]
    assert codes.count(201) == 1
    assert codes.count(409) == RACERS - 1
    winner = next(r.json() for r in responses if r.status_code == 201)
    assert await get_redis().get(holds.slot_key(seats[0].id, start)) == winner["hold_id"]


async def test_overlapping_blocks_race(client, seats, make_user):
    """Racers want different but overlapping multi-slot blocks on one seat.
    Every winner's block must be disjoint from every other winner's."""
    users = [await make_user() for _ in range(RACERS)]
    base = slot_at()

    async def attempt(i, headers):
        start = base + timedelta(minutes=30 * (i % 6))
        hold = await client.post("/holds", json=hold_body(seats[0].id, start, 3), headers=headers)
        if hold.status_code != 201:
            return None
        await client.post(
            "/bookings",
            json={"hold_token": hold.json()["hold_token"]},
            headers={**headers, "Idempotency-Key": f"k{i}"},
        )

    await asyncio.gather(*(attempt(i, h) for i, (_, h) in enumerate(users)))

    async with SessionLocal() as s:
        booked = (await s.scalars(select(Reservation))).all()
    assert len(booked) >= 1
    assert await _double_bookings() == 0


async def test_redis_down_postgres_still_prevents_double_booking(client, seats, make_user):
    """Redis is unreachable and 50+ users each present a validly signed hold for
    the same seat and slot (as if Redis had failed to keep them apart).
    Confirm fails open on Redis, so all of them reach Postgres at once; the
    UNIQUE(seat_id, slot_start) constraint must let exactly one through."""
    users = [await make_user() for _ in range(RACERS)]
    start = slot_at()
    app.dependency_overrides[get_redis] = dead_redis

    async def confirm(user, headers, i):
        hold = _forged_hold(user, seats[0], start, slots=2)
        return await client.post(
            "/bookings",
            json={"hold_token": hold.token()},
            headers={**headers, "Idempotency-Key": f"down-{i}"},
        )

    responses = await asyncio.gather(*(confirm(u, h, i) for i, (u, h) in enumerate(users)))

    codes = [r.status_code for r in responses]
    assert codes.count(201) == 1, codes
    assert codes.count(409) == RACERS - 1
    assert {r.json()["code"] for r in responses if r.status_code == 409} == {"seat_unavailable"}
    assert await _double_bookings() == 0


async def test_redis_data_loss_then_outage(client, seats, make_user):
    """A realistic failover: Alice holds the seat, Redis loses its data (e.g. a
    failover to a replica that hadn't synced), so Bob gets a hold on the same
    slot. Then Redis goes down entirely and both confirm at once."""
    _, alice = await make_user()
    _, bob = await make_user()
    start = slot_at()
    alice_hold = (await client.post("/holds", json=hold_body(seats[0].id, start), headers=alice)).json()
    await get_redis().flushdb()
    bob_hold = (await client.post("/holds", json=hold_body(seats[0].id, start), headers=bob)).json()
    assert bob_hold["hold_id"] != alice_hold["hold_id"]

    app.dependency_overrides[get_redis] = dead_redis
    r_alice, r_bob = await asyncio.gather(
        client.post("/bookings", json={"hold_token": alice_hold["hold_token"]},
                    headers={**alice, "Idempotency-Key": "a"}),
        client.post("/bookings", json={"hold_token": bob_hold["hold_token"]},
                    headers={**bob, "Idempotency-Key": "b"}),
    )

    assert sorted([r_alice.status_code, r_bob.status_code]) == [201, 409]
    assert await _double_bookings() == 0


async def test_redis_down_confirm_and_replay_still_work(client, seats, make_user):
    """With Redis down, a single valid confirm succeeds (fail open) and its
    retry is answered from Postgres, not double-applied."""
    user, headers = await make_user()
    hold = _forged_hold(user, seats[0], slot_at())
    app.dependency_overrides[get_redis] = dead_redis
    body = {"hold_token": hold.token()}

    first = await client.post("/bookings", json=body, headers={**headers, "Idempotency-Key": "x"})
    retry = await client.post("/bookings", json=body, headers={**headers, "Idempotency-Key": "x"})

    assert first.status_code == retry.status_code == 201
    assert first.json() == retry.json()
    async with SessionLocal() as s:
        rows = (await s.scalars(select(Reservation))).all()
    assert [r.status for r in rows] == [ReservationStatus.CONFIRMED]
