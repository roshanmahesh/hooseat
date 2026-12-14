"""Operator commands.

    python -m app.manage create-admin <email> <password>
    python -m app.manage promote <email>

Admins can't self-register (register always creates students), so the first
admin is created here, by someone with shell access to the deployment.
"""

import asyncio
import sys

from sqlalchemy import select

from app.core.db import SessionLocal, engine
from app.core.security import hash_password
from app.models import User, UserRole
from app.services.auth import normalize_email


async def create_admin(email: str, password: str) -> None:
    async with SessionLocal() as session:
        user = User(
            email=normalize_email(email), hashed_password=hash_password(password), role=UserRole.ADMIN
        )
        session.add(user)
        await session.commit()
        print(f"created admin id={user.id}")


async def promote(email: str) -> None:
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == normalize_email(email)))
        if user is None:
            sys.exit(f"no user {email}")
        user.role = UserRole.ADMIN
        await session.commit()
        print(f"promoted id={user.id}")


async def main(argv: list[str]) -> None:
    try:
        match argv:
            case ["create-admin", email, password]:
                await create_admin(email, password)
            case ["promote", email]:
                await promote(email)
            case _:
                sys.exit(__doc__)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
