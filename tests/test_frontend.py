"""SPA serving: client routes get index.html; API paths behave exactly as before."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.errors import NotFound
from app.core.frontend import IMMUTABLE, REVALIDATE, register_frontend

INDEX = "<!doctype html><title>HooSeat</title>"


@pytest.fixture
def dist(tmp_path):
    (tmp_path / "index.html").write_text(INDEX)
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-abc123.js").write_text("console.log('hi')")
    (tmp_path / "favicon.svg").write_text("<svg/>")
    (tmp_path.parent / "secret.txt").write_text("outside dist")
    return tmp_path


@pytest.fixture
async def spa_client(dist):
    """A small app shaped like the real one: API routes first, then the SPA."""
    app = FastAPI()

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/holds")
    async def create_hold():
        return {}

    @app.get("/libraries/{library_id}")
    async def get_library(library_id: int):
        raise NotFound("library_not_found", "nope")

    from app.core.errors import ServiceError
    from app.main import service_error_handler

    app.add_exception_handler(ServiceError, service_error_handler)
    assert register_frontend(app, dist)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.mark.parametrize("path", ["/", "/login", "/library/1/floor/2", "/my-booking", "/healthy"])
async def test_client_routes_get_index(spa_client, path):
    response = await spa_client.get(path)

    assert response.status_code == 200
    assert response.text == INDEX
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == REVALIDATE


async def test_fingerprinted_assets_cached_forever(spa_client):
    response = await spa_client.get("/assets/index-abc123.js")

    assert response.status_code == 200
    assert response.headers["cache-control"] == IMMUTABLE


async def test_other_static_files_revalidate(spa_client):
    response = await spa_client.get("/favicon.svg")

    assert response.status_code == 200
    assert response.headers["cache-control"] == REVALIDATE


@pytest.mark.parametrize("path", ["/assets/index-old999.js", "/robots.txt"])
async def test_missing_files_are_404_not_html(spa_client, path):
    response = await spa_client.get(path)

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


async def test_path_traversal_refused(spa_client):
    response = await spa_client.get("/..%2Fsecret.txt")

    assert response.status_code == 404
    assert "outside dist" not in response.text


async def test_api_routes_unaffected(spa_client):
    assert (await spa_client.get("/health")).json() == {"status": "ok"}
    # GET on a POST-only API route: still 405, not the SPA.
    assert (await spa_client.get("/holds")).status_code == 405
    # Unknown paths under API prefixes: the API's JSON 404, never index.html.
    for path in ["/libraries/999", "/bookings/1/nope", "/floors/1/nope", "/ws/x", "/openapi.json/x"]:
        response = await spa_client.get(path)
        assert response.status_code in (404, 405), path
        assert response.text != INDEX, path


async def test_head_supported(spa_client):
    assert (await spa_client.head("/")).status_code == 200


def test_no_build_means_no_route(tmp_path):
    app = FastAPI()

    assert register_frontend(app, tmp_path / "missing") is False
    assert [r.path for r in app.routes] == [r.path for r in FastAPI().routes]
