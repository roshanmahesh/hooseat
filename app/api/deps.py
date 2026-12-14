from collections.abc import Awaitable, Callable

from fastapi import Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import Forbidden, TooManyRequests, Unauthorized
from app.core.redis import get_redis
from app.core.security import InvalidToken, decode_token
from app.models import User, UserRole
from app.services import rate_limit

bearer = HTTPBearer(auto_error=False)


def _unauthorized(message: str = "Not authenticated.") -> Unauthorized:
    return Unauthorized("not_authenticated", message, headers={"WWW-Authenticate": "Bearer"})


async def user_from_access_token(session: AsyncSession, token: str) -> User:
    try:
        claims = decode_token(token, "access")
    except InvalidToken as exc:
        raise _unauthorized("Invalid or expired token.") from exc
    # Load the user on every request (a primary-key lookup) rather than
    # trusting the token's role claim: deactivating or demoting someone then
    # takes effect immediately instead of when their token expires.
    user = await session.get(User, int(claims["sub"]))
    if user is None or not user.is_active:
        raise _unauthorized()
    return user


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
) -> User:
    if credentials is None:
        raise _unauthorized()
    return await user_from_access_token(session, credentials.credentials)


async def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != UserRole.ADMIN:
        raise Forbidden("admin_only", "Admin access required.")
    return user


def _enforce(decision: rate_limit.Decision, rule: rate_limit.Limit, response: Response) -> None:
    response.headers["X-RateLimit-Limit"] = str(rule.limit)
    response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
    if not decision.allowed:
        raise TooManyRequests(
            "rate_limited",
            f"Too many requests. Try again in {decision.retry_after_seconds}s.",
            headers={
                "Retry-After": str(decision.retry_after_seconds),
                "X-RateLimit-Limit": str(rule.limit),
                "X-RateLimit-Remaining": "0",
            },
        )


def user_rate_limit(name: str) -> Callable[..., Awaitable[None]]:
    """Per-user limit; `name` matches a rate_limit_<name> setting."""

    async def dependency(
        response: Response,
        user: User = Depends(get_current_user),
        redis: Redis = Depends(get_redis),
    ) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return
        rule = rate_limit.Limit(name, getattr(settings, f"rate_limit_{name}"))
        _enforce(await rate_limit.hit(redis, rule, f"user:{user.id}"), rule, response)

    return dependency


def ip_rate_limit(name: str) -> Callable[..., Awaitable[None]]:
    """Per-client-IP limit, for unauthenticated endpoints like login.

    Behind the ALB the client IP comes from X-Forwarded-For; uvicorn runs with
    --proxy-headers so request.client.host is already the real client.
    """

    async def dependency(
        request: Request, response: Response, redis: Redis = Depends(get_redis)
    ) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return
        rule = rate_limit.Limit(name, getattr(settings, f"rate_limit_{name}"))
        ip = request.client.host if request.client else "unknown"
        _enforce(await rate_limit.hit(redis, rule, f"ip:{ip}"), rule, response)

    return dependency


limit_login = ip_rate_limit("login")
limit_holds = user_rate_limit("holds")
limit_confirms = user_rate_limit("confirms")
limit_reads = user_rate_limit("reads")
