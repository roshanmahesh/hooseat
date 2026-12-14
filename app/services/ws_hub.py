"""Per-process WebSocket hub, fed by Redis pub/sub.

Each API process keeps one Redis connection PSUBSCRIBEd to floor:* and a map
of floor_id -> local WebSocket clients. A message published by any instance
reaches every instance's listener, which forwards it to its local clients for
that floor. So a booking handled by instance A shows up on a phone connected
to instance B.

Tradeoffs:
- One pattern subscription per process (not one channel per floor): simpler,
  and every instance receives every floor's events. Fine at campus scale (a
  handful of libraries, events per second in the tens). At much larger scale
  you'd SUBSCRIBE per floor only while a local client is watching it.
- Pub/sub is fire-and-forget: a client disconnected at the moment of an
  event misses it. That's acceptable because events are hints; on (re)connect
  the client fetches the seat map, which is the source of truth.
- Each client gets a bounded queue. A slow or stalled client is disconnected
  when its queue fills, instead of making the hub wait on it (which would
  delay updates to every other client on the instance).
"""

import asyncio
import contextlib
import json
import logging

from fastapi import WebSocket
from redis.asyncio import Redis

from app.core.config import get_settings
from app.services.events import CHANNEL_PREFIX

logger = logging.getLogger(__name__)

CLIENT_QUEUE_SIZE = 100
RECONNECT_DELAY_SECONDS = 1.0


class Client:
    def __init__(self, websocket: WebSocket, floor_id: int):
        self.websocket = websocket
        self.floor_id = floor_id
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=CLIENT_QUEUE_SIZE)
        self.overflowed = asyncio.Event()


class FloorHub:
    def __init__(self) -> None:
        self._clients: dict[int, set[Client]] = {}
        self._listener: asyncio.Task | None = None
        self._subscribed = asyncio.Event()

    @property
    def client_count(self) -> int:
        return sum(len(c) for c in self._clients.values())

    async def ensure_started(self) -> None:
        if self._listener is None or self._listener.done():
            self._subscribed = asyncio.Event()
            self._listener = asyncio.create_task(self._listen(), name="floor-hub-listener")
        # Don't accept clients until we're subscribed, or the first events
        # after connect could be missed.
        await asyncio.wait_for(self._subscribed.wait(), timeout=5)

    def add(self, client: Client) -> None:
        self._clients.setdefault(client.floor_id, set()).add(client)

    def remove(self, client: Client) -> None:
        clients = self._clients.get(client.floor_id)
        if clients is not None:
            clients.discard(client)
            if not clients:
                del self._clients[client.floor_id]

    def dispatch(self, floor_id: int, data: str) -> int:
        delivered = 0
        for client in list(self._clients.get(floor_id, ())):
            try:
                client.queue.put_nowait(data)
                delivered += 1
            except asyncio.QueueFull:
                client.overflowed.set()
        return delivered

    async def _listen(self) -> None:
        # Its own connection with no socket timeout: listen() blocks until a
        # message arrives, which can be minutes on a quiet floor.
        while True:
            redis = Redis.from_url(
                get_settings().redis_url,
                decode_responses=True,
                socket_connect_timeout=2,
                health_check_interval=30,
            )
            pubsub = redis.pubsub()
            try:
                await pubsub.psubscribe(f"{CHANNEL_PREFIX}*")
                self._subscribed.set()
                async for message in pubsub.listen():
                    if message["type"] != "pmessage":
                        continue
                    try:
                        floor_id = int(message["channel"].removeprefix(CHANNEL_PREFIX))
                    except ValueError:
                        continue
                    self.dispatch(floor_id, message["data"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("pub/sub listener lost connection, reconnecting: %s", exc)
                await asyncio.sleep(RECONNECT_DELAY_SECONDS)
            finally:
                with contextlib.suppress(Exception):
                    await pubsub.aclose()
                    await redis.aclose()

    async def stop(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener
            self._listener = None


hub = FloorHub()


async def serve(websocket: WebSocket, floor_id: int) -> None:
    """Run one accepted WebSocket until it disconnects or falls behind."""
    client = Client(websocket, floor_id)
    hub.add(client)
    try:
        await websocket.send_text(json.dumps({"type": "subscribed", "floor_id": floor_id}))

        async def pump() -> None:
            while True:
                await websocket.send_text(await client.queue.get())

        async def drain() -> None:
            # Clients don't need to send anything, but we must read to notice
            # the close frame. Any text (e.g. "ping") is ignored.
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    return

        tasks = [
            asyncio.create_task(pump()),
            asyncio.create_task(drain()),
            asyncio.create_task(client.overflowed.wait()),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if not task.cancelled():
                task.exception()  # retrieve: a send to a closed socket is expected
        for task in pending:
            task.cancel()
        for task in pending:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if client.overflowed.is_set():
            logger.info("closing slow websocket client on floor %s", floor_id)
            with contextlib.suppress(Exception):
                await websocket.close(code=1013)  # "try again later"
    finally:
        hub.remove(client)
