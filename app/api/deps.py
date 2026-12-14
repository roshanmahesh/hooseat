from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import Unauthorized
from app.core.security import InvalidToken, decode_token
from app.models import User

bearer = HTTPBearer(auto_error=False)


def _unauthorized(message: str = "Not authenticated.") -> Unauthorized:
    return Unauthorized("not_authenticated", message, headers={"WWW-Authenticate": "Bearer"})


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
) -> User:
    if credentials is None:
        raise _unauthorized()
    try:
        claims = decode_token(credentials.credentials, "access")
    except InvalidToken as exc:
        raise _unauthorized("Invalid or expired token.") from exc
    user = await session.get(User, int(claims["sub"]))
    if user is None or not user.is_active:
        raise _unauthorized()
    return user
