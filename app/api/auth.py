from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, limit_login
from app.core.db import get_session
from app.models import User
from app.schemas.auth import LoginRequest, RefreshRequest, RegisterRequest, TokenPair, UserOut
from app.services import auth

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    # Registration hashes a password too: same per-IP budget as login, so
    # it can't be used to burn CPU or enumerate emails.
    dependencies=[Depends(limit_login)],
)
async def register(body: RegisterRequest, session: AsyncSession = Depends(get_session)) -> UserOut:
    user = await auth.register(session, body.email, body.password, body.full_name)
    return UserOut.model_validate(user)


@router.post("/login", response_model=TokenPair, dependencies=[Depends(limit_login)])
async def login(body: LoginRequest, session: AsyncSession = Depends(get_session)) -> TokenPair:
    return TokenPair(**await auth.login(session, body.email, body.password))


# No per-IP limit on refresh: a refresh token is a signed, single-use secret,
# so there is nothing to brute-force, and a 5/min IP budget would hurt
# students sharing campus NAT.
@router.post("/refresh", response_model=TokenPair)
async def refresh(body: RefreshRequest, session: AsyncSession = Depends(get_session)) -> TokenPair:
    return TokenPair(**await auth.refresh(session, body.refresh_token))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: RefreshRequest, session: AsyncSession = Depends(get_session)) -> Response:
    await auth.logout(session, body.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.model_validate(user)
