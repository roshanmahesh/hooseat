"""Open N WebSocket clients on the load-test floor and count what they receive.

Run inside the api container alongside Locust (see loadtests/run.sh):
    python loadtests/ws_listeners.py --clients 60 --duration 200

With several uvicorn workers, these sockets land on different processes than
the requests that cause the updates, so every message received here crossed
process boundaries through Redis pub/sub.
"""

import argparse
import asyncio
import json
import statistics
import time
from collections import Counter
from pathlib import Path

from websockets.asyncio.client import connect


async def listen(url: str, stop_at: float, stats: dict) -> None:
    counts: Counter = Counter()
    first_update_at = None
    try:
        async with connect(url, open_timeout=10, max_queue=None) as ws:
            stats["connected"] += 1
            while (remaining := stop_at - time.monotonic()) > 0:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                except TimeoutError:
                    break
                message = json.loads(raw)
                counts[message["type"]] += 1
                if message["type"] == "seat_update" and first_update_at is None:
                    first_update_at = time.monotonic()
    except Exception as exc:  # report, don't crash the other listeners
        stats["errors"].append(repr(exc)[:200])
    stats["per_client"].append(dict(counts))


async def main(args) -> None:
    data = json.loads(Path(args.data).read_text())
    # Use the last N users' tokens; any valid token works for watching.
    tokens = data["tokens"][-args.clients:]
    url = f"{args.base}/ws/floors/{data['floor_id']}?token="
    stats = {"connected": 0, "errors": [], "per_client": []}
    stop_at = time.monotonic() + args.duration
    await asyncio.gather(*(listen(url + t, stop_at, stats) for t in tokens))

    updates = [c.get("seat_update", 0) for c in stats["per_client"]]
    result = {
        "clients_requested": args.clients,
        "clients_connected": stats["connected"],
        "clients_receiving_updates": sum(1 for u in updates if u > 0),
        "seat_updates_total": sum(updates),
        "seat_updates_per_client_min": min(updates, default=0),
        "seat_updates_per_client_median": statistics.median(updates) if updates else 0,
        "seat_updates_per_client_max": max(updates, default=0),
        "errors": stats["errors"][:10],
        "error_count": len(stats["errors"]),
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--clients", type=int, default=60)
    parser.add_argument("--duration", type=float, default=200)
    parser.add_argument("--base", default="ws://localhost:8000")
    parser.add_argument("--data", default="loadtests/data/run.json")
    parser.add_argument("--out", default="loadtests/results/ws.json")
    asyncio.run(main(parser.parse_args()))
