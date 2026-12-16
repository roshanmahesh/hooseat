import asyncio
from datetime import timedelta

from sqlalchemy import func, select

from app.core import clock
from app.core.redis import get_redis
from app.models import Reservation, ReservationSlot, ReservationStatus
from app.services import holds
from tests.conftest import hold_body, slot_at


async def _hold(client, headers, seat_id, start, slots=1):
    response = await client.post("/holds", json=hold_body(seat_id, start, slots), headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


async def _confirm(client, headers, hold, key="key-1"):
    return await client.post(
        "/bookings",
        json={"hold_token": hold["hold_token"]},
        headers={**headers, "Idempotency-Key": key},
    )


async def _count(model) -> int:
    from app.core.db import SessionLocal

    async with SessionLocal() as s:
        return await s.scalar(select(func.count()).select_from(model))


async def test_confirm_creates_booking_and_slot_rows(client, seats, make_user):
    _, headers = await make_user()
    start = slot_at()
    hold = await _hold(client, headers, seats[0].id, start, slots=3)

    response = await _confirm(client, headers, hold)

    assert response.status_code == 201, response.text
    assert response.headers["Idempotent-Replayed"] == "false"
    body = response.json()
    assert body["status"] == "CONFIRMED"
    assert body["seat_id"] == seats[0].id
    assert await _count(Reservation) == 1
    assert await _count(ReservationSlot) == 3
    # The hold is consumed: keys gone, user free to hold again later.
    redis = get_redis()
    assert await redis.get(holds.slot_key(seats[0].id, start)) is None
    assert await redis.get(holds.user_hold_key(hold_user_id(hold))) is None


def hold_user_id(hold) -> int:
    from app.core.security import decode_token

    return int(decode_token(hold["hold_token"], "hold")["sub"])


async def test_confirm_requires_idempotency_key(client, seats, make_user):
    _, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at())

    response = await client.post("/bookings", json={"hold_token": hold["hold_token"]}, headers=headers)

    assert response.status_code == 422


async def test_replay_returns_same_booking(client, seats, make_user):
    _, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at())

    first = await _confirm(client, headers, hold, key="abc")
    second = await _confirm(client, headers, hold, key="abc")

    assert first.status_code == second.status_code == 201
    assert second.headers["Idempotent-Replayed"] == "true"
    assert first.json() == second.json()
    assert await _count(Reservation) == 1


async def test_replay_works_after_hold_token_expired(client, seats, make_user, monkeypatch):
    _, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at())
    first = await _confirm(client, headers, hold, key="abc")

    real_now = clock.utcnow
    monkeypatch.setattr(clock, "utcnow", lambda: real_now() + timedelta(minutes=10))
    # Access tokens last 30 minutes, so the request is still authenticated.
    second = await _confirm(client, headers, hold, key="abc")

    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]


async def test_concurrent_replays_create_one_booking(client, seats, make_user):
    """A client that times out and retries can race its own first request.
    20 copies of the same request at once must still produce one booking."""
    _, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at(), slots=2)

    responses = await asyncio.gather(*(_confirm(client, headers, hold, key="same") for _ in range(20)))

    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["id"] for r in responses}) == 1
    assert sum(r.headers["Idempotent-Replayed"] == "false" for r in responses) == 1
    assert await _count(Reservation) == 1
    assert await _count(ReservationSlot) == 2


async def test_idempotency_key_reused_for_different_hold(client, seats, make_user):
    _, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at())
    await _confirm(client, headers, hold, key="abc")
    booking_id = (await client.get("/bookings", headers=headers)).json()[0]["id"]
    await client.post(f"/bookings/{booking_id}/cancel", headers=headers)
    other = await _hold(client, headers, seats[1].id, slot_at())

    response = await _confirm(client, headers, other, key="abc")

    assert response.status_code == 422
    assert response.json()["code"] == "idempotency_key_reused"


async def test_same_hold_cannot_be_confirmed_twice_with_new_key(client, seats, make_user):
    _, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at())
    await _confirm(client, headers, hold, key="k1")

    response = await _confirm(client, headers, hold, key="k2")

    # The hold was consumed by the first confirm, so its keys are gone.
    assert response.status_code in (409, 410)
    assert await _count(Reservation) == 1


async def test_only_holder_can_confirm(client, seats, make_user):
    _, alice = await make_user()
    _, bob = await make_user()
    hold = await _hold(client, alice, seats[0].id, slot_at())

    response = await _confirm(client, bob, hold)

    assert response.status_code == 404
    assert await _count(Reservation) == 0


async def test_tampered_hold_token_rejected(client, seats, make_user):
    _, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at())
    hold["hold_token"] = hold["hold_token"][:-4] + "AAAA"

    response = await _confirm(client, headers, hold)

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_hold_token"


async def test_access_token_is_not_a_hold_token(client, seats, make_user):
    _, headers = await make_user()
    access = headers["Authorization"].removeprefix("Bearer ")

    response = await _confirm(client, headers, {"hold_token": access})

    assert response.status_code == 422


async def test_expired_hold_cannot_be_confirmed(client, seats, make_user, monkeypatch):
    _, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at())

    real_now = clock.utcnow
    monkeypatch.setattr(clock, "utcnow", lambda: real_now() + timedelta(minutes=6))
    response = await _confirm(client, headers, hold)

    assert response.status_code == 410
    assert response.json()["code"] == "hold_expired"


async def test_hold_lost_in_redis_cannot_be_confirmed(client, seats, make_user):
    """Alice's slot key vanished (expired early / evicted) and Bob grabbed it.
    Alice's token is still within its lifetime, but the seat is Bob's now."""
    _, alice = await make_user()
    _, bob = await make_user()
    start = slot_at()
    alice_hold = await _hold(client, alice, seats[0].id, start)
    await get_redis().delete(holds.slot_key(seats[0].id, start))
    await _hold(client, bob, seats[0].id, start)

    response = await _confirm(client, alice, alice_hold)

    assert response.status_code == 410


async def test_one_active_booking_per_user(client, seats, make_user):
    _, headers = await make_user()
    first = await _hold(client, headers, seats[0].id, slot_at())
    assert (await _confirm(client, headers, first, key="1")).status_code == 201

    # Blocked at hold time already...
    response = await client.post("/holds", json=hold_body(seats[1].id, slot_at(48)), headers=headers)
    assert response.status_code == 409
    assert response.json()["code"] == "active_booking_exists"


async def test_one_active_booking_enforced_at_confirm(client, seats, make_user, session):
    """Two holds obtained before either was confirmed: the second confirm is
    refused. (Holds are one-per-user, so build the second hold directly.)"""
    user, headers = await make_user()
    redis = get_redis()
    first = await _hold(client, headers, seats[0].id, slot_at())
    await redis.delete(holds.user_hold_key(user.id))
    second = await _hold(client, headers, seats[1].id, slot_at(48))

    r1, r2 = await asyncio.gather(
        _confirm(client, headers, first, key="1"), _confirm(client, headers, second, key="2")
    )

    assert sorted([r1.status_code, r2.status_code]) == [201, 409]
    assert await _count(Reservation) == 1


def _fresh_headers(user) -> dict:
    from app.core.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(user.id, 'student')}"}


async def test_past_booking_does_not_count_as_active(client, seats, make_user, monkeypatch):
    user, headers = await make_user()
    start = slot_at(hours_ahead=1)
    first = await _hold(client, headers, seats[0].id, start)
    assert (await _confirm(client, headers, first, key="1")).status_code == 201

    real_now = clock.utcnow
    monkeypatch.setattr(clock, "utcnow", lambda: real_now() + timedelta(hours=3))
    headers = _fresh_headers(user)
    second = await _hold(client, headers, seats[0].id, slot_at(24))
    assert (await _confirm(client, headers, second, key="2")).status_code == 201

    # The past booking is still CONFIRMED: "past" is about time, not status.
    statuses = [b["status"] for b in (await client.get("/bookings", headers=headers)).json()]
    assert statuses == ["CONFIRMED", "CONFIRMED"]


async def test_booked_slot_cannot_be_held(client, seats, make_user):
    """After confirm the Redis keys are released; Postgres now blocks the slot."""
    _, alice = await make_user()
    bob_user, bob = await make_user()
    start = slot_at()
    hold = await _hold(client, alice, seats[0].id, start, slots=2)
    await _confirm(client, alice, hold)

    response = await client.post("/holds", json=hold_body(seats[0].id, start + timedelta(minutes=30)), headers=bob)

    assert response.status_code == 409
    assert response.json()["code"] == "seat_unavailable"
    # And the failed attempt left no stray Redis keys behind.
    assert await get_redis().get(holds.user_hold_key(bob_user.id)) is None


async def test_cancel_frees_slot_and_keeps_history(client, seats, make_user):
    _, alice = await make_user()
    _, bob = await make_user()
    start = slot_at()
    hold = await _hold(client, alice, seats[0].id, start, slots=2)
    booking = (await _confirm(client, alice, hold)).json()

    response = await client.post(f"/bookings/{booking['id']}/cancel", headers=alice)

    assert response.status_code == 200
    assert response.json()["status"] == "CANCELLED"
    assert response.json()["cancelled_at"] is not None
    assert await _count(ReservationSlot) == 0
    assert await _count(Reservation) == 1
    # Seat is free for Bob, and Alice no longer has an active booking.
    assert (await client.post("/holds", json=hold_body(seats[0].id, start, 2), headers=bob)).status_code == 201
    assert (await client.post("/holds", json=hold_body(seats[1].id, start), headers=alice)).status_code == 201


async def test_cancel_is_idempotent(client, seats, make_user):
    _, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at())
    booking = (await _confirm(client, headers, hold)).json()

    first, second = await asyncio.gather(
        client.post(f"/bookings/{booking['id']}/cancel", headers=headers),
        client.post(f"/bookings/{booking['id']}/cancel", headers=headers),
    )

    assert first.status_code == second.status_code == 200
    assert first.json()["status"] == second.json()["status"] == "CANCELLED"


async def test_only_owner_can_cancel_or_view(client, seats, make_user):
    _, alice = await make_user()
    _, bob = await make_user()
    hold = await _hold(client, alice, seats[0].id, slot_at())
    booking = (await _confirm(client, alice, hold)).json()

    assert (await client.post(f"/bookings/{booking['id']}/cancel", headers=bob)).status_code == 404
    assert (await client.get(f"/bookings/{booking['id']}", headers=bob)).status_code == 404
    assert (await client.get(f"/bookings/{booking['id']}", headers=alice)).status_code == 200


async def test_finished_booking_cannot_be_cancelled(client, seats, make_user, monkeypatch):
    user, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at(hours_ahead=1))
    booking = (await _confirm(client, headers, hold)).json()

    real_now = clock.utcnow
    monkeypatch.setattr(clock, "utcnow", lambda: real_now() + timedelta(hours=3))
    response = await client.post(f"/bookings/{booking['id']}/cancel", headers=_fresh_headers(user))

    assert response.status_code == 409
    from app.core.db import SessionLocal

    async with SessionLocal() as s:
        assert (await s.get(Reservation, booking["id"])).status == ReservationStatus.CONFIRMED


async def test_bookings_include_seat_location(client, seats, make_user):
    _, headers = await make_user()
    hold = await _hold(client, headers, seats[0].id, slot_at())
    expected = {
        "id": seats[0].id,
        "label": "2A1",
        "floor_id": seats[0].floor_id,
        "floor_name": "L2",
        "library_name": "Test Library",
    }

    confirmed = (await _confirm(client, headers, hold)).json()
    listed = (await client.get("/bookings", headers=headers)).json()
    fetched = (await client.get(f"/bookings/{confirmed['id']}", headers=headers)).json()
    cancelled = (await client.post(f"/bookings/{confirmed['id']}/cancel", headers=headers)).json()

    for body in (confirmed, listed[0], fetched, cancelled):
        assert body["location"] == {**expected, "library_id": body["location"]["library_id"]}
    assert cancelled["status"] == "CANCELLED"
