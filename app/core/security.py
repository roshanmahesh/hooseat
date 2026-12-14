"""JWTs and password hashing.

Three token types share one signing key but are never interchangeable: each
carries a `type` claim that decode_token checks, so a hold token can't be used
as an access token or vice versa.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any, Literal

import bcrypt
import jwt

from app.core import clock
from app.core.config import get_settings

TokenType = Literal["access", "refresh", "hold"]


class InvalidToken(Exception):
    pass


def encode_token(
    token_type: TokenType, subject: str, expires_at: datetime, **claims: Any
) -> str:
    settings = get_settings()
    payload = {
        "sub": subject,
        "type": token_type,
        "iat": int(clock.utcnow().timestamp()),
        "exp": int(expires_at.timestamp()),
        "jti": claims.pop("jti", None) or uuid.uuid4().hex,
        **claims,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str, expected_type: TokenType, *, verify_exp: bool = True) -> dict:
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={
                "verify_exp": False,
                "verify_iat": False,
                "require": ["sub", "type", "exp", "jti"],
            },
        )
    except jwt.PyJWTError as exc:
        raise InvalidToken(str(exc)) from exc
    if payload["type"] != expected_type:
        raise InvalidToken("wrong token type")
    # Time claims are checked against our clock rather than PyJWT's, so tests
    # that move app time stay consistent with token lifetimes.
    if verify_exp and payload["exp"] <= clock.utcnow().timestamp():
        raise InvalidToken("token expired")
    return payload


def create_access_token(user_id: int, role: str) -> str:
    minutes = get_settings().access_token_minutes
    expires = clock.utcnow() + timedelta(minutes=minutes)
    return encode_token("access", str(user_id), expires, role=role)


def hash_password(password: str) -> str:
    rounds = get_settings().bcrypt_rounds
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=rounds)).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False
