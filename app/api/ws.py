from fastapi import APIRouter, WebSocket, status

from app.api.deps import user_from_access_token
from app.core.db import SessionLocal
from app.core.errors import NotFound, Unauthorized
from app.services import catalog, ws_hub

router = APIRouter(tags=["live"])

# Application close codes (4000-4999 are free for apps to define).
CLOSE_UNAUTHORIZED = 4401
CLOSE_NOT_FOUND = 4404


@router.websocket("/ws/floors/{floor_id}")
async def floor_updates(websocket: WebSocket, floor_id: int, token: str = "") -> None:
    """Live seat updates for one floor.

    Auth is a query parameter (?token=<access token>) because browsers can't
    set an Authorization header on a WebSocket handshake. Messages:
      {"type": "subscribed", "floor_id": 1}
      {"type": "seat_update", "floor_id", "seat_id", "slot_start", "slot_end",
       "status": "held" | "booked" | "free"}
      {"type": "floor_updated", "floor_id"}   (layout changed: refetch)
    """
    # A short-lived session just for the handshake, not Depends(get_session):
    # that would keep a pooled DB connection checked out for as long as the
    # socket stays open, and 50 idle sockets would starve the pool.
    #
    # Accept before rejecting so the client sees our close code (4401/4404);
    # closing before accept surfaces only as a generic failed handshake.
    await websocket.accept()
    try:
        async with SessionLocal() as session:
            await user_from_access_token(session, token)
            await catalog.get_floor(session, floor_id)
    except Unauthorized:
        await websocket.close(code=CLOSE_UNAUTHORIZED, reason="unauthorized")
        return
    except NotFound:
        await websocket.close(code=CLOSE_NOT_FOUND, reason="floor not found")
        return

    try:
        await ws_hub.hub.ensure_started()
    except TimeoutError:
        await websocket.close(code=status.WS_1011_INTERNAL_ERROR)
        return
    await ws_hub.serve(websocket, floor_id)
