import asyncio
from datetime import timedelta

from sqlalchemy import select

from app.core import clock
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.redis import get_redis
from app.main import app
from app.models import Reservation, ReservationStatus
from app.services import holds
from tests.conftest import dead_redis, hold_body, slot_at


async def test_hold_requires_auth(client, seats):
    response = await client.post("/holds", json=hold_body(seats[0].id, slot_at()))
    assert response.status_code == 401


async def test_create_hold_locks_every_slot(client, seats, make_user):
    _, headers = await make_user()
    start = slot_at()

    response = await client.post("/holds", json=hold_body(seats[0].id, start, slots=4), headers=headers)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["seat_id"] == seats[0].id
    assert body["floor_id"] == seats[0].floor_id
    redis = get_redis()
    for i in range(4):
        key = holds.slot_key(seats[0].id, start + timedelta(minutes=30 * i))
        assert await redis.get(key) == body["hold_id"]
        assert 0 < await redis.pttl(key) <= 300_000
    # The slot right after the block is untouched.
    assert await redis.get(holds.slot_key(seats[0].id, start + timedelta(hours=2))) is None


async def test_overlapping_block_fails_as_a_whole(client, seats, make_user):
    _, alice = await make_user()
    _, bob = await make_user()
    start = slot_at()
    await client.post("/holds", json=hold_body(seats[0].id, start, slots=4), headers=alice)

    # Bob's 11:30-13:30 overlaps Alice's 10:00-12:00 on the last half hour.
    response = await client.post(
        "/holds", json=hold_body(seats[0].id, start + timedelta(hours=1, minutes=30), slots=4), headers=bob
    )

    assert response.status_code == 409
    assert response.json()["code"] == "seat_unavailable"
    # All-or-nothing: none of Bob's non-overlapping slots were taken.
    later = start + timedelta(hours=2)
    assert await get_redis().get(holds.slot_key(seats[0].id, later)) is None


async def test_adjacent_blocks_and_other_seats_are_independent(client, seats, make_user):
    _, alice = await make_user()
    _, bob = await make_user()
    _, carol = await make_user()
    start = slot_at()

    r1 = await client.post("/holds", json=hold_body(seats[0].id, start, slots=2), headers=alice)
    r2 = await client.post("/holds", json=hold_body(seats[0].id, start + timedelta(hours=1)), headers=bob)
    r3 = await client.post("/holds", json=hold_body(seats[1].id, start), headers=carol)

    assert [r1.status_code, r2.status_code, r3.status_code] == [201, 201, 201]


async def test_one_open_hold_per_user(client, seats, make_user):
    _, headers = await make_user()
    start = slot_at()
    await client.post("/holds", json=hold_body(seats[0].id, start), headers=headers)

    response = await client.post("/holds", json=hold_body(seats[1].id, start), headers=headers)

    assert response.status_code == 409
    assert response.json()["code"] == "user_has_hold"


async def test_current_hold(client, seats, make_user):
    _, headers = await make_user()
    assert (await client.get("/holds/current", headers=headers)).status_code == 404
    created = (await client.post("/holds", json=hold_body(seats[0].id, slot_at()), headers=headers)).json()

    current = await client.get("/holds/current", headers=headers)

    assert current.status_code == 200
    assert current.json()["hold_id"] == created["hold_id"]


async def test_release_frees_the_seat(client, seats, make_user):
    _, alice = await make_user()
    _, bob = await make_user()
    start = slot_at()
    hold = (await client.post("/holds", json=hold_body(seats[0].id, start, 2), headers=alice)).json()

    response = await client.delete(f"/holds/{hold['hold_id']}", headers=alice)

    assert response.status_code == 204
    retry = await client.post("/holds", json=hold_body(seats[0].id, start, 2), headers=bob)
    assert retry.status_code == 201
    # Alice may hold again too: her per-user hold key was cleared.
    other = await client.post("/holds", json=hold_body(seats[1].id, start), headers=alice)
    assert other.status_code == 201


async def test_only_holder_can_release(client, seats, make_user):
    _, alice = await make_user()
    _, bob = await make_user()
    hold = (await client.post("/holds", json=hold_body(seats[0].id, slot_at()), headers=alice)).json()

    response = await client.delete(f"/holds/{hold['hold_id']}", headers=bob)

    assert response.status_code == 404
    assert await get_redis().get(holds.slot_key(seats[0].id, slot_at())) == hold["hold_id"]


async def test_release_does_not_free_someone_elses_newer_hold(seats, make_user, session):
    """If Alice's hold expired and Bob took the slot, Alice's late release must
    leave Bob's key alone. RELEASE_LUA deletes only keys it still owns."""
    alice, _ = await make_user()
    bob, _ = await make_user()
    redis = get_redis()
    start = slot_at()
    alice_hold = await holds.create_hold(session, redis, alice, seats[0].id, start, start + timedelta(minutes=30))
    await redis.delete(holds.slot_key(seats[0].id, start))  # simulate expiry of the slot key
    bob_hold = await holds.create_hold(session, redis, bob, seats[0].id, start, start + timedelta(minutes=30))

    await holds.release_keys(redis, alice_hold)

    assert await redis.get(holds.slot_key(seats[0].id, start)) == bob_hold.hold_id


async def test_hold_validation(client, seats, make_user):
    _, headers = await make_user()
    start = slot_at()
    cases = {
        "unaligned": {**hold_body(seats[0].id, start), "slot_start": (start + timedelta(minutes=15)).isoformat()},
        "too long": hold_body(seats[0].id, start, slots=9),
        "past": hold_body(seats[0].id, slot_at(hours_ahead=-2)),
        "too far": hold_body(seats[0].id, slot_at(hours_ahead=24 * 30)),
        "end before start": {**hold_body(seats[0].id, start), "slot_end": start.isoformat()},
        "naive": {"seat_id": seats[0].id, "slot_start": "2030-01-01T10:00:00", "slot_end": "2030-01-01T10:30:00"},
    }
    for name, body in cases.items():
        response = await client.post("/holds", json=body, headers=headers)
        assert response.status_code == 422, name

    missing = await client.post("/holds", json=hold_body(9999, start), headers=headers)
    assert missing.status_code == 404


async def test_four_hour_hold_allowed(client, seats, make_user):
    _, headers = await make_user()
    response = await client.post("/holds", json=hold_body(seats[0].id, slot_at(), slots=8), headers=headers)
    assert response.status_code == 201


async def test_current_slot_can_be_held(client, seats, make_user):
    _, headers = await make_user()
    response = await client.post("/holds", json=hold_body(seats[0].id, slot_at(hours_ahead=0)), headers=headers)
    assert response.status_code == 201


async def test_hold_fails_closed_when_redis_down(client, seats, make_user):
    _, headers = await make_user()
    app.dependency_overrides[get_redis] = dead_redis

    response = await client.post("/holds", json=hold_body(seats[0].id, slot_at()), headers=headers)

    assert response.status_code == 503
    assert response.json()["code"] == "holds_unavailable"


async def test_expired_holds_are_swept_logged_and_counted(client, seats, make_user, monkeypatch, caplog):
    user, headers = await make_user()
    monkeypatch.setattr(get_settings(), "hold_ttl_seconds", 0.3)
    start = slot_at()
    hold = (await client.post("/holds", json=hold_body(seats[0].id, start, 2), headers=headers)).json()

    await asyncio.sleep(0.4)
    redis = get_redis()
    # Redis TTL freed the slot on its own...
    assert await redis.get(holds.slot_key(seats[0].id, start)) is None
    # ...but the sweeper waits out the grace period before recording it.
    assert await holds.sweep_expired_holds(redis, SessionLocal) == 0

    later = clock.utcnow() + timedelta(seconds=10)
    with caplog.at_level("INFO", logger="app.services.holds"):
        assert await holds.sweep_expired_holds(redis, SessionLocal, now=later) == 1
    assert f"hold expired hold_id={hold['hold_id']}" in caplog.text

    # Swept exactly once, even if the sweeper runs again (or on another instance).
    assert await holds.sweep_expired_holds(redis, SessionLocal, now=later) == 0
    assert await holds.expired_count(redis) == 1
    _, admin = await make_user(role="admin")
    metrics = await client.get("/admin/metrics", headers=admin)
    assert metrics.json() == {"holds_expired": 1}

    async with SessionLocal() as s:
        row = await s.scalar(select(Reservation))
    assert row.status == ReservationStatus.EXPIRED
    assert row.hold_id == hold["hold_id"]
    assert row.user_id == user.id
    assert row.idempotency_key is None
    # EXPIRED rows are metrics, not bookings: they don't show in the user's list.
    assert (await client.get("/bookings", headers=headers)).json() == []


async def test_released_holds_are_not_counted_as_expired(client, seats, make_user):
    _, headers = await make_user()
    hold = (await client.post("/holds", json=hold_body(seats[0].id, slot_at()), headers=headers)).json()
    await client.delete(f"/holds/{hold['hold_id']}", headers=headers)

    later = clock.utcnow() + timedelta(minutes=10)
    assert await holds.sweep_expired_holds(get_redis(), SessionLocal, now=later) == 0
    assert await holds.expired_count(get_redis()) == 0
