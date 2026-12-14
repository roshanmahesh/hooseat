import asyncio

from app.core.config import get_settings
from app.core.redis import get_redis
from app.main import app
from app.services import rate_limit
from tests.conftest import dead_redis, hold_body, slot_at


async def test_login_limited_per_ip(client):
    body = {"email": "x@virginia.edu", "password": "whatever123"}
    codes = [(await client.post("/auth/login", json=body)).status_code for _ in range(6)]

    assert codes == [401] * 5 + [429]


async def test_429_has_retry_after(client):
    body = {"email": "x@virginia.edu", "password": "whatever123"}
    for _ in range(5):
        await client.post("/auth/login", json=body)

    response = await client.post("/auth/login", json=body)

    assert response.status_code == 429
    assert response.json()["code"] == "rate_limited"
    assert 1 <= int(response.headers["Retry-After"]) <= 60
    assert response.headers["X-RateLimit-Remaining"] == "0"


async def test_holds_limited_per_user(client, make_user, seats):
    _, alice = await make_user()
    _, bob = await make_user()
    start = slot_at()

    async def hold_and_release(headers):
        r = await client.post("/holds", json=hold_body(seats[0].id, start), headers=headers)
        if r.status_code == 201:
            await client.delete(f"/holds/{r.json()['hold_id']}", headers=headers)
        return r.status_code

    # Create + release both count against the holds budget (10/min).
    codes = [await hold_and_release(alice) for _ in range(6)]
    assert codes == [201, 201, 201, 201, 201, 429]
    # Per user: Bob is unaffected by Alice's usage.
    assert await hold_and_release(bob) == 201


async def test_reads_limited_per_user(client, make_user, monkeypatch):
    monkeypatch.setattr(get_settings(), "rate_limit_reads", 3)
    _, headers = await make_user()
    codes = [(await client.get("/bookings", headers=headers)).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


async def test_confirms_limited_per_user(client, make_user, monkeypatch):
    monkeypatch.setattr(get_settings(), "rate_limit_confirms", 2)
    _, headers = await make_user()
    body = {"hold_token": "x"}
    codes = [
        (await client.post("/bookings", json=body, headers={**headers, "Idempotency-Key": str(i)})).status_code
        for i in range(3)
    ]
    assert codes == [422, 422, 429]


async def test_concurrent_requests_cannot_exceed_limit(make_user):
    """The check-and-record is one Lua script, so a burst can't slip extra
    requests through between the count and the insert."""
    rule = rate_limit.Limit("burst", 10)
    decisions = await asyncio.gather(*(rate_limit.hit(get_redis(), rule, "u1") for _ in range(50)))
    assert sum(d.allowed for d in decisions) == 10


async def test_window_slides(make_user):
    rule = rate_limit.Limit("tiny", 2, window_seconds=1)
    redis = get_redis()
    assert [(await rate_limit.hit(redis, rule, "u")).allowed for _ in range(3)] == [True, True, False]
    await asyncio.sleep(1.05)
    assert (await rate_limit.hit(redis, rule, "u")).allowed


async def test_fails_open_when_redis_down(client, make_user):
    _, headers = await make_user()
    app.dependency_overrides[get_redis] = dead_redis
    response = await client.get("/bookings", headers=headers)
    assert response.status_code == 200


async def test_rate_limit_can_be_disabled(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", False)
    body = {"email": "x@virginia.edu", "password": "whatever123"}
    codes = {(await client.post("/auth/login", json=body)).status_code for _ in range(8)}
    assert codes == {401}
