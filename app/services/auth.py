"""Registration, login and refresh-token rotation."""

import asyncio
import logging
import uuid
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.config import get_settings
from app.core.errors import BadRequest, Conflict, Unauthorized
from app.core.security import (
    InvalidToken,
    create_access_token,
    decode_token,
    encode_token,
    hash_password,
    verify_password,
)
from app.models import RefreshToken, User

logger = logging.getLogger(__name__)

ALLOWED_DOMAIN = "virginia.edu"

# Compared against when the email is unknown, so "no such user" takes as long
# as "wrong password" and response timing doesn't reveal who has an account.
_DUMMY_HASH: str | None = None


def normalize_email(email: str) -> str:
    return email.strip().lower()


def check_domain(email: str) -> None:
    # Exact domain match: "x@virginia.edu" yes; "x@evil-virginia.edu" and
    # "x@virginia.edu.evil.com" no. Subdomains (cs.virginia.edu) are not
    # accepted either: UVA computing IDs live at @virginia.edu.
    if email.rpartition("@")[2] != ALLOWED_DOMAIN:
        raise BadRequest("email_domain_not_allowed", "Registration requires a @virginia.edu email.")


async def _hash(password: str) -> str:
    # bcrypt is deliberately slow (~200ms at 12 rounds) and CPU-bound. Run it in
    # a thread so one login doesn't stall every other request on this worker's
    # event loop.
    return await asyncio.to_thread(hash_password, password)


async def _verify(password: str, hashed: str) -> bool:
    return await asyncio.to_thread(verify_password, password, hashed)


async def register(session: AsyncSession, email: str, password: str, full_name: str | None) -> User:
    email = normalize_email(email)
    check_domain(email)
    user = User(email=email, hashed_password=await _hash(password), full_name=full_name)
    session.add(user)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise Conflict("email_taken", "An account with this email already exists.") from exc
    await session.refresh(user)
    logger.info("user registered id=%s", user.id)
    return user


async def _issue_pair(session: AsyncSession, user: User, family_id: str) -> dict:
    settings = get_settings()
    jti = uuid.uuid4().hex
    expires_at = clock.utcnow() + timedelta(days=settings.refresh_token_days)
    session.add(RefreshToken(jti=jti, user_id=user.id, family_id=family_id, expires_at=expires_at))
    refresh = encode_token("refresh", str(user.id), expires_at, jti=jti, fam=family_id)
    return {
        "access_token": create_access_token(user.id, user.role.value),
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": settings.access_token_minutes * 60,
    }


async def login(session: AsyncSession, email: str, password: str) -> dict:
    global _DUMMY_HASH
    user = await session.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = await _hash("dummy-password-for-timing")
        await _verify(password, _DUMMY_HASH)
        raise Unauthorized("invalid_credentials", "Incorrect email or password.")
    if not await _verify(password, user.hashed_password) or not user.is_active:
        raise Unauthorized("invalid_credentials", "Incorrect email or password.")
    tokens = await _issue_pair(session, user, family_id=uuid.uuid4().hex)
    await session.commit()
    return tokens


async def refresh(session: AsyncSession, refresh_token: str) -> dict:
    try:
        claims = decode_token(refresh_token, "refresh")
    except InvalidToken as exc:
        raise Unauthorized("invalid_refresh_token", "Refresh token is invalid or expired.") from exc
    now = clock.utcnow()

    # Single use, atomically: only one request can flip revoked_at from NULL.
    # Two concurrent refreshes with the same token -> exactly one succeeds.
    used = await session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.jti == claims["jti"],
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > now,
        )
        .values(revoked_at=now)
        .returning(RefreshToken.user_id, RefreshToken.family_id)
    )
    row = used.first()
    if row is None:
        known = await session.get(RefreshToken, claims["jti"])
        if known is not None and known.revoked_at is not None:
            # Reuse of a rotated token: someone has a stolen copy. Kill every
            # token descended from that login; the real user signs in again.
            await session.execute(
                update(RefreshToken)
                .where(RefreshToken.family_id == known.family_id, RefreshToken.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            await session.commit()
            logger.warning("refresh token reuse detected user=%s family=%s", known.user_id, known.family_id)
        raise Unauthorized("invalid_refresh_token", "Refresh token is invalid or expired.")

    user = await session.get(User, row.user_id)
    if user is None or not user.is_active:
        await session.rollback()
        raise Unauthorized("invalid_refresh_token", "Refresh token is invalid or expired.")
    tokens = await _issue_pair(session, user, family_id=row.family_id)
    await session.commit()
    return tokens


async def logout(session: AsyncSession, refresh_token: str) -> None:
    try:
        claims = decode_token(refresh_token, "refresh", verify_exp=False)
    except InvalidToken:
        return
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == claims["fam"], RefreshToken.revoked_at.is_(None))
        .values(revoked_at=clock.utcnow())
    )
    await session.commit()
