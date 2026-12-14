import asyncio
from datetime import date, timedelta

from app.core import clock
from app.core.redis import get_redis
from app.main import app
from app.services import seatmap
from tests.conftest import dead_redis, hold_body


def _day_of(dt) -> str:
    return dt.astimezone(seatmap.campus_tz()).date().isoformat()


async def _map(client, headers, floor_id, day):
    response = await client.get(f"/floors/{floor_id}/seatmap", params={"day": day}, headers=headers)
    assert response.status_code == 200, response.text
    return response


def _busy(body, seat_id):
    return next(s["busy"] for s in body["seats"] if s["id"] == seat_id)


# Mid-day local slot, so the booking never straddles campus midnight.
def _midday_slot(days_ahead: int = 1):
    tz = seatmap.campus_tz()
    local = (clock.utcnow().astimezone(tz) + timedelta(days=days_ahead)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    return local.astimezone(seatmap.day_bounds(local.date())[0].tzinfo)


async def test_seat_map_shows_free_held_booked(client, seats, make_user):
    _, alice = await make_user()
    _, bob = await make_user()
    start = _midday_slot()
    day = _day_of(start)

    empty = (await _map(client, alice, seats[0].floor_id, day)).json()
    assert len(empty["seats"]) == 3
    assert all(s["busy"] == [] for s in empty["seats"])
    assert empty["seats"][0]["label"] == "2A1"

    hold = (await client.post("/holds", json=hold_body(seats[0].id, start, 2), headers=alice)).json()
    held = (await _map(client, alice, seats[0].floor_id, day)).json()
    assert _busy(held, seats[0].id) == [
        {"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "status": "held"}
    ]

    await client.post("/bookings", json={"hold_token": hold["hold_token"]}, headers={**alice, "Idempotency-Key": "k"})
    await client.post("/holds", json=hold_body(seats[0].id, start + timedelta(hours=1)), headers=bob)
    mixed = (await _map(client, alice, seats[0].floor_id, day)).json()
    assert [r["status"] for r in _busy(mixed, seats[0].id)] == ["booked", "held"]
    assert _busy(mixed, seats[1].id) == []


async def test_seat_map_is_cached_until_a_change(client, seats, make_user):
    _, headers = await make_user()
    start = _midday_slot()
    day = _day_of(start)

    first = await _map(client, headers, seats[0].floor_id, day)
    second = await _map(client, headers, seats[0].floor_id, day)
    assert first.headers["X-Cache"] == "MISS"
    assert second.headers["X-Cache"] == "HIT"
    assert first.content == second.content

    # A hold invalidates the floor's cache...
    hold = (await client.post("/holds", json=hold_body(seats[0].id, start), headers=headers)).json()
    after_hold = await _map(client, headers, seats[0].floor_id, day)
    assert after_hold.headers["X-Cache"] == "MISS"
    assert _busy(after_hold.json(), seats[0].id)[0]["status"] == "held"

    # ...and so do release, confirm and cancel.
    await client.delete(f"/holds/{hold['hold_id']}", headers=headers)
    after_release = await _map(client, headers, seats[0].floor_id, day)
    assert after_release.headers["X-Cache"] == "MISS"
    assert _busy(after_release.json(), seats[0].id) == []

    hold = (await client.post("/holds", json=hold_body(seats[0].id, start), headers=headers)).json()
    booking = (await client.post("/bookings", json={"hold_token": hold["hold_token"]},
                                 headers={**headers, "Idempotency-Key": "k"})).json()
    assert _busy((await _map(client, headers, seats[0].floor_id, day)).json(), seats[0].id)[0]["status"] == "booked"

    await client.post(f"/bookings/{booking['id']}/cancel", headers=headers)
    assert _busy((await _map(client, headers, seats[0].floor_id, day)).json(), seats[0].id) == []


async def test_expired_hold_invalidates_cache(client, seats, make_user, monkeypatch):
    from app.core.config import get_settings
    from app.core.db import SessionLocal
    from app.services import holds

    _, headers = await make_user()
    monkeypatch.setattr(get_settings(), "hold_ttl_seconds", 0.2)
    start = _midday_slot()
    day = _day_of(start)
    await client.post("/holds", json=hold_body(seats[0].id, start), headers=headers)
    assert _busy((await _map(client, headers, seats[0].floor_id, day)).json(), seats[0].id) != []

    await asyncio.sleep(0.3)
    await holds.sweep_expired_holds(get_redis(), SessionLocal, now=clock.utcnow() + timedelta(seconds=10))

    response = await _map(client, headers, seats[0].floor_id, day)
    assert response.headers["X-Cache"] == "MISS"
    assert _busy(response.json(), seats[0].id) == []


async def test_other_floors_and_days_unaffected(client, seats, make_user):
    _, headers = await make_user()
    start = _midday_slot(days_ahead=1)
    other_day = _day_of(_midday_slot(days_ahead=2))
    await client.post("/holds", json=hold_body(seats[0].id, start), headers=headers)

    body = (await _map(client, headers, seats[0].floor_id, other_day)).json()
    assert all(s["busy"] == [] for s in body["seats"])


async def test_admin_layout_change_invalidates(client, seats, make_user):
    _, admin = await make_user(role="admin")
    day = _day_of(_midday_slot())
    await _map(client, admin, seats[0].floor_id, day)

    await client.post(f"/admin/floors/{seats[0].floor_id}/seats", json={"label": "2B1", "x": 0, "y": 1}, headers=admin)

    response = await _map(client, admin, seats[0].floor_id, day)
    assert response.headers["X-Cache"] == "MISS"
    assert len(response.json()["seats"]) == 4


async def test_stale_build_never_served_after_change(seats, make_user, session):
    """The race versioned keys exist for: a map built before a change, but
    written to cache after it, must not be served."""
    redis = get_redis()
    day = date.fromisoformat(_day_of(_midday_slot()))
    floor_id = seats[0].floor_id
    from app.services import events

    version = await redis.get(events.version_key(floor_id)) or "0"
    stale_key = f"seatmap:{floor_id}:{day.isoformat()}:{version}"
    await events.seat_changed(redis, floor_id, seats[0].id, _midday_slot(), _midday_slot(), "held")
    # The slow reader finally writes its (pre-change) result under the old version.
    await redis.set(stale_key, '{"stale": true}')

    body, hit = await seatmap.get(session, redis, floor_id, day)
    assert not hit
    assert "stale" not in body


async def test_concurrent_misses_build_once(seats, make_user, session, monkeypatch):
    calls = {"n": 0}
    real_build = seatmap.build

    async def counting_build(*args, **kwargs):
        calls["n"] += 1
        await asyncio.sleep(0.05)
        return await real_build(*args, **kwargs)

    monkeypatch.setattr(seatmap, "build", counting_build)
    day = date.fromisoformat(_day_of(_midday_slot()))

    results = await asyncio.gather(
        *(seatmap.get(session, get_redis(), seats[0].floor_id, day) for _ in range(25))
    )

    assert calls["n"] == 1
    assert len({body for body, _ in results}) == 1


async def test_seat_map_works_without_redis(client, seats, make_user):
    _, headers = await make_user()
    start = _midday_slot()
    hold = (await client.post("/holds", json=hold_body(seats[0].id, start), headers=headers)).json()
    await client.post("/bookings", json={"hold_token": hold["hold_token"]}, headers={**headers, "Idempotency-Key": "k"})

    app.dependency_overrides[get_redis] = dead_redis
    response = await _map(client, headers, seats[0].floor_id, _day_of(start))

    body = response.json()
    assert body["degraded"] is True
    assert _busy(body, seats[0].id)[0]["status"] == "booked"  # bookings still come from Postgres


async def test_seat_map_requires_auth_and_known_floor(client, seats, make_user):
    _, headers = await make_user()
    assert (await client.get(f"/floors/{seats[0].floor_id}/seatmap")).status_code == 401
    assert (await client.get("/floors/999/seatmap", headers=headers)).status_code == 404


async def test_day_bounds_handle_dst():
    # US DST starts 2027-03-14 (23-hour day) and ends 2027-11-07 (25-hour day).
    for day, hours in [(date(2027, 3, 14), 23), (date(2027, 11, 7), 25), (date(2027, 6, 1), 24)]:
        start, end = seatmap.day_bounds(day)
        assert end - start == timedelta(hours=hours)
