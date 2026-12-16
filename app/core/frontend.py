"""Serve the built React app (frontend/dist) from the API process.

One origin for the UI and the API: no CORS, and the WebSocket and the refresh
token flow work the same locally and behind the ALB. The tradeoff is that
static files go through uvicorn instead of a CDN. At campus scale that's a
few hundred KB per visitor, cached for a year after the first load (Vite
fingerprints every asset name), so it doesn't justify CloudFront + S3 yet.

Routing: a catch-all GET route, registered after every API router, returns a
file from dist if one matches, else index.html so client-side routes
(/library/1/floor/2, /my-booking) survive a reload. Its path pattern refuses
anything under an API prefix, so API paths never reach it: an unknown API
path still gets the JSON 404, and GET on a POST-only route still gets 405,
exactly as before the frontend existed.
"""

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from starlette.convertors import Convertor, register_url_convertor

logger = logging.getLogger(__name__)

# First path segments owned by the API (plus FastAPI's docs). Client-side
# routes must not use these; the frontend uses /library/... (singular), not
# /libraries/..., for that reason.
API_PREFIXES = (
    "health", "auth", "libraries", "floors", "holds", "bookings", "admin", "ws",
    "docs", "redoc", "openapi.json",
)  # fmt: skip

IMMUTABLE = "public, max-age=31536000, immutable"  # fingerprinted: name changes with content
REVALIDATE = "no-cache"  # index.html must always be fresh so new deploys take effect


class _ClientPath(Convertor):
    # Any path whose first segment is not an API prefix (the empty path, "/", included).
    regex = r"(?!(?:" + "|".join(p.replace(".", r"\.") for p in API_PREFIXES) + r")(?:/|$)).*"

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


register_url_convertor("clientpath", _ClientPath())


def register_frontend(app: FastAPI, dist: str | Path) -> bool:
    """Add the SPA route if a build exists. Returns whether it was added."""
    root = Path(dist).resolve()
    index = root / "index.html"
    if not index.is_file():
        logger.info("no frontend build at %s; serving the API only", root)
        return False

    @app.api_route("/{path:clientpath}", methods=["GET", "HEAD"], include_in_schema=False)
    async def spa(path: str):
        if path:
            candidate = (root / path).resolve()
            # is_relative_to: refuse ../ traversal out of dist.
            if candidate.is_relative_to(root) and candidate.is_file():
                cache = IMMUTABLE if path.startswith("assets/") else REVALIDATE
                return FileResponse(candidate, headers={"Cache-Control": cache})
            if path.startswith("assets/") or "." in path.rsplit("/", 1)[-1]:
                # A missing file (stale asset hash, typo'd favicon) is a 404,
                # not the HTML page: a browser parsing HTML as JS fails obscurely.
                return JSONResponse({"detail": "Not found.", "code": "not_found"}, status_code=404)
        return FileResponse(index, headers={"Cache-Control": REVALIDATE})

    logger.info("serving frontend from %s", root)
    return True
