import asyncio
from datetime import timedelta

from sqlalchemy import select

from app.core import clock
from app.core.security import decode_token
from app.models import RefreshToken, User, UserRole

PASSWORD = "correct horse battery"


async def _register(client, email="wahoo@virginia.edu", password=PASSWORD):
    return await client.post("/auth/register", json={"email": email, "password": password, "full_name": "Wahoo"})


async def _login(client, email="wahoo@virginia.edu", password=PASSWORD):
    return await client.post("/auth/login", json={"email": email, "password": password})


async def test_register_and_login(client, session):
    response = await _register(client, email="  Wahoo@Virginia.EDU ")
    assert response.status_code == 201, response.text
    assert response.json()["email"] == "wahoo@virginia.edu"
    assert response.json()["role"] == "student"

    user = await session.scalar(select(User))
    assert user.hashed_password.startswith("$2b$")  # bcrypt, never plaintext
    assert PASSWORD not in user.hashed_password

    login = await _login(client, email="WAHOO@virginia.edu")
    assert login.status_code == 200
    tokens = login.json()
    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] == 30 * 60
    claims = decode_token(tokens["access_token"], "access")
    assert claims["exp"] - claims["iat"] == 30 * 60
    refresh_claims = decode_token(tokens["refresh_token"], "refresh")
    assert refresh_claims["exp"] - refresh_claims["iat"] == 7 * 24 * 3600

    me = await client.get("/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert me.status_code == 200
    assert me.json()["email"] == "wahoo@virginia.edu"


async def test_register_only_virginia_edu(client):
    for email in [
        "a@gmail.com",
        "a@cs.virginia.edu",
        "a@notvirginia.edu",
        "a@virginia.edu.evil.com",
        "virginia.edu@gmail.com",
    ]:
        response = await _register(client, email=email)
        assert response.status_code == 422, email


async def test_register_duplicate_email(client):
    await _register(client)
    response = await _register(client, email="WAHOO@virginia.edu")
    assert response.status_code == 409


async def test_register_password_rules(client):
    assert (await _register(client, password="short")).status_code == 422
    assert (await _register(client, password="é" * 40)).status_code == 422  # 80 bytes > bcrypt's 72


async def test_register_cannot_choose_role(client):
    response = await client.post(
        "/auth/register",
        json={"email": "sneaky@virginia.edu", "password": PASSWORD, "role": "admin"},
    )
    assert response.json()["role"] == "student"


async def test_login_wrong_password_and_unknown_user_look_the_same(client):
    await _register(client)
    wrong = await _login(client, password="nope nope nope")
    unknown = await _login(client, email="ghost@virginia.edu")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


async def test_inactive_user_rejected(client, session):
    await _register(client)
    tokens = (await _login(client)).json()
    user = await session.scalar(select(User))
    user.is_active = False
    await session.commit()

    assert (await _login(client)).status_code == 401
    me = await client.get("/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert me.status_code == 401


async def test_protected_endpoints_reject_bad_tokens(client):
    await _register(client)
    tokens = (await _login(client)).json()
    for token in ["garbage", tokens["refresh_token"], tokens["access_token"][:-3] + "abc"]:
        response = await client.get("/bookings", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_expired_access_token_rejected(client, monkeypatch):
    await _register(client)
    tokens = (await _login(client)).json()
    real_now = clock.utcnow
    monkeypatch.setattr(clock, "utcnow", lambda: real_now() + timedelta(minutes=31))
    response = await client.get("/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert response.status_code == 401


async def test_refresh_rotates_tokens(client):
    await _register(client)
    first = (await _login(client)).json()

    response = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})

    assert response.status_code == 200
    second = response.json()
    assert second["refresh_token"] != first["refresh_token"]
    me = await client.get("/auth/me", headers={"Authorization": f"Bearer {second['access_token']}"})
    assert me.status_code == 200


async def test_refresh_token_reuse_revokes_family(client, session):
    await _register(client)
    first = (await _login(client)).json()
    second = (await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})).json()

    # An attacker replays the already-used first token...
    reuse = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert reuse.status_code == 401
    # ...which also kills the legitimate newer token from the same login.
    legit = await client.post("/auth/refresh", json={"refresh_token": second["refresh_token"]})
    assert legit.status_code == 401
    tokens = (await session.scalars(select(RefreshToken))).all()
    assert all(t.revoked_at is not None for t in tokens)


async def test_concurrent_refresh_only_one_succeeds(client):
    await _register(client)
    tokens = (await _login(client)).json()

    results = await asyncio.gather(
        *(client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}) for _ in range(5))
    )

    assert sorted(r.status_code for r in results) == [200, 401, 401, 401, 401]


async def test_expired_refresh_token_rejected(client, monkeypatch):
    await _register(client)
    tokens = (await _login(client)).json()
    real_now = clock.utcnow
    monkeypatch.setattr(clock, "utcnow", lambda: real_now() + timedelta(days=7, minutes=1))
    response = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 401


async def test_access_token_cannot_refresh(client):
    await _register(client)
    tokens = (await _login(client)).json()
    response = await client.post("/auth/refresh", json={"refresh_token": tokens["access_token"]})
    assert response.status_code == 401


async def test_logout_revokes_refresh_tokens(client):
    await _register(client)
    tokens = (await _login(client)).json()

    assert (await client.post("/auth/logout", json={"refresh_token": tokens["refresh_token"]})).status_code == 204
    response = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 401


async def test_demoted_admin_loses_access_immediately(client, make_user, session):
    user, headers = await make_user(role="admin")
    assert (await client.get("/admin/metrics", headers=headers)).status_code == 200

    user.role = UserRole.STUDENT
    await session.commit()

    # Same (unexpired) token: role is read from the database, not the token.
    assert (await client.get("/admin/metrics", headers=headers)).status_code == 403
