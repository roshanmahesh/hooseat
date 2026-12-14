import asyncio
import json

import pytest
from httpx import AsyncClient
from httpx_ws import WebSocketDisconnect, aconnect_ws
from httpx_ws.transport import ASGIWebSocketTransport

from app.core.redis import get_redis
from app.main import app
from app.services import events, ws_hub
from tests.conftest import hold_body, slot_at


def ws_app_client() -> AsyncClient:
    # Entered inside each test, not as a fixture: the transport runs an anyio
    # task group, which must be exited by the same task that entered it, and
    # pytest-asyncio runs fixture setup and teardown in different tasks.
    return AsyncClient(transport=ASGIWebSocketTransport(app), base_url="http://test")


def _close_code(exc: BaseException) -> int | None:
    if isinstance(exc, WebSocketDisconnect):
        return exc.code
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            if (code := _close_code(inner)) is not None:
                return code
    return None


def _token(headers) -> str:
    return headers["Authorization"].removeprefix("Bearer ")


async def _next_update(ws, timeout=3.0) -> dict:
    while True:
        message = await ws.receive_json(timeout=timeout)
        if message["type"] != "subscribed":
            return message


async def test_hold_confirm_cancel_are_pushed_live(seats, make_user):
    async with ws_app_client() as ws_client:
        _, alice = await make_user()
        floor_id = seats[0].floor_id
        start = slot_at()

        async with aconnect_ws(f"/ws/floors/{floor_id}?token={_token(alice)}", ws_client) as ws:
            assert (await ws.receive_json(timeout=3)) == {"type": "subscribed", "floor_id": floor_id}

            hold = (await ws_client.post("/holds", json=hold_body(seats[0].id, start, 2), headers=alice)).json()
            update = await _next_update(ws)
            assert update == {
                "type": "seat_update",
                "floor_id": floor_id,
                "seat_id": seats[0].id,
                "slot_start": start.isoformat(),
                "slot_end": hold["slot_end"].replace("Z", "+00:00"),
                "status": "held",
            }

            booking = (await ws_client.post("/bookings", json={"hold_token": hold["hold_token"]},
                                            headers={**alice, "Idempotency-Key": "k"})).json()
            assert (await _next_update(ws))["status"] == "booked"

            await ws_client.post(f"/bookings/{booking['id']}/cancel", headers=alice)
            assert (await _next_update(ws))["status"] == "free"


async def test_many_clients_all_receive_updates(seats, make_user):
    async with ws_app_client() as ws_client:
        _, headers = await make_user()
        floor_id = seats[0].floor_id
        url = f"/ws/floors/{floor_id}?token={_token(headers)}"
        n = 60

        async def watcher(ready: asyncio.Event, go: asyncio.Event, counter: list):
            async with aconnect_ws(url, ws_client) as ws:
                await ws.receive_json(timeout=5)
                counter.append(1)
                if len(counter) == n:
                    ready.set()
                await go.wait()
                return await _next_update(ws, timeout=5)

        ready, go, counter = asyncio.Event(), asyncio.Event(), []
        tasks = [asyncio.create_task(watcher(ready, go, counter)) for _ in range(n)]
        await asyncio.wait_for(ready.wait(), timeout=10)
        go.set()
        await ws_client.post("/holds", json=hold_body(seats[0].id, slot_at()), headers=headers)
        received = await asyncio.gather(*tasks)

        assert len(received) == n
        assert all(m["status"] == "held" and m["seat_id"] == seats[0].id for m in received)


async def test_cross_instance_fan_out(seats, make_user):
    """An event published by ANOTHER API instance (simulated by publishing
    straight to Redis, bypassing this process) still reaches our clients."""
    async with ws_app_client() as ws_client:
        _, headers = await make_user()
        floor_id = seats[0].floor_id
        async with aconnect_ws(f"/ws/floors/{floor_id}?token={_token(headers)}", ws_client) as ws:
            await ws.receive_json(timeout=3)
            payload = {"type": "seat_update", "floor_id": floor_id, "seat_id": 42, "status": "booked"}
            await get_redis().publish(events.channel(floor_id), json.dumps(payload))

            assert await _next_update(ws) == payload


async def test_only_subscribed_floor_is_delivered(seats, make_user):
    async with ws_app_client() as ws_client:
        _, headers = await make_user()
        floor_id = seats[0].floor_id
        async with aconnect_ws(f"/ws/floors/{floor_id}?token={_token(headers)}", ws_client) as ws:
            await ws.receive_json(timeout=3)
            await events.floor_changed(get_redis(), floor_id + 1000)
            await events.floor_changed(get_redis(), floor_id)

            assert await _next_update(ws) == {"type": "floor_updated", "floor_id": floor_id}


async def test_rejects_bad_token_and_unknown_floor(seats, make_user):
    async with ws_app_client() as ws_client:
        _, headers = await make_user()
        for url, code in [
            (f"/ws/floors/{seats[0].floor_id}?token=nope", 4401),
            (f"/ws/floors/{seats[0].floor_id}", 4401),
            (f"/ws/floors/999?token={_token(headers)}", 4404),
        ]:
            with pytest.raises(BaseException) as exc:
                async with aconnect_ws(url, ws_client) as ws:
                    await ws.receive_json(timeout=3)
            assert _close_code(exc.value) == code, url


async def test_disconnect_unregisters_client(seats, make_user):
    async with ws_app_client() as ws_client:
        _, headers = await make_user()
        before = ws_hub.hub.client_count
        async with aconnect_ws(f"/ws/floors/{seats[0].floor_id}?token={_token(headers)}", ws_client) as ws:
            await ws.receive_json(timeout=3)
            assert ws_hub.hub.client_count == before + 1
        for _ in range(50):
            if ws_hub.hub.client_count == before:
                break
            await asyncio.sleep(0.02)
        assert ws_hub.hub.client_count == before


async def test_slow_client_is_dropped_not_waited_on(seats):
    """dispatch() never blocks: a client whose queue is full is flagged for
    disconnect while the others keep receiving."""
    hub = ws_hub.FloorHub()
    slow, fast = ws_hub.Client(None, 1), ws_hub.Client(None, 1)
    hub.add(slow)
    hub.add(fast)
    for _ in range(ws_hub.CLIENT_QUEUE_SIZE):
        slow.queue.put_nowait("x")

    delivered = hub.dispatch(1, "update")

    assert delivered == 1
    assert slow.overflowed.is_set()
    assert fast.queue.get_nowait() == "update"
