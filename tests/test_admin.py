

from tests.conftest import hold_body, slot_at


async def test_admin_endpoints_require_admin(client, make_user):
    _, student = await make_user()
    assert (await client.post("/admin/libraries", json={"name": "X"})).status_code == 401
    response = await client.post("/admin/libraries", json={"name": "X"}, headers=student)
    assert response.status_code == 403
    assert response.json()["code"] == "admin_only"


async def test_admin_builds_a_library(client, make_user):
    _, admin = await make_user(role="admin")

    library = await client.post("/admin/libraries", json={"name": "Alderman", "address": "160 McCormick Rd"}, headers=admin)
    assert library.status_code == 201, library.text
    lib_id = library.json()["id"]

    floor = await client.post(f"/admin/libraries/{lib_id}/floors", json={"name": "Level 1", "level": 1}, headers=admin)
    assert floor.status_code == 201
    floor_id = floor.json()["id"]

    seat = await client.post(
        f"/admin/floors/{floor_id}/seats",
        json={"label": "1A1", "x": 0, "y": 0, "has_outlet": True},
        headers=admin,
    )
    assert seat.status_code == 201
    assert seat.json()["has_outlet"] is True
    assert seat.json()["is_window"] is False

    # Readable by any signed-in user.
    detail = await client.get(f"/floors/{floor_id}", headers=admin)
    assert [s["label"] for s in detail.json()["seats"]] == ["1A1"]
    listing = await client.get("/libraries", headers=admin)
    assert listing.json()[0]["floors"][0]["name"] == "Level 1"


async def test_admin_updates_and_deletes(client, make_user, seats):
    _, admin = await make_user(role="admin")
    seat_id = seats[0].id

    patched = await client.patch(f"/admin/seats/{seat_id}", json={"is_window": True, "label": "2Z9"}, headers=admin)
    assert patched.status_code == 200
    assert patched.json()["is_window"] is True
    assert patched.json()["label"] == "2Z9"
    assert patched.json()["x"] == seats[0].x  # untouched fields keep their values

    floor = await client.patch(f"/admin/floors/{seats[0].floor_id}", json={"name": "Renamed"}, headers=admin)
    assert floor.json()["name"] == "Renamed"

    assert (await client.delete(f"/admin/seats/{seat_id}", headers=admin)).status_code == 204
    assert (await client.patch(f"/admin/seats/{seat_id}", json={"x": 1}, headers=admin)).status_code == 404


async def test_duplicates_rejected(client, make_user, seats):
    _, admin = await make_user(role="admin")
    dup_seat = await client.post(
        f"/admin/floors/{seats[0].floor_id}/seats", json={"label": seats[0].label, "x": 9, "y": 9}, headers=admin
    )
    assert dup_seat.status_code == 409
    assert (await client.post("/admin/libraries", json={"name": "Test Library"}, headers=admin)).status_code == 409


async def test_seat_with_booking_history_cannot_be_deleted(client, make_user, seats):
    _, admin = await make_user(role="admin")
    _, student = await make_user()
    hold = (await client.post("/holds", json=hold_body(seats[0].id, slot_at()), headers=student)).json()
    await client.post("/bookings", json={"hold_token": hold["hold_token"]}, headers={**student, "Idempotency-Key": "k"})

    response = await client.delete(f"/admin/seats/{seats[0].id}", headers=admin)

    assert response.status_code == 409
    assert response.json()["code"] == "has_bookings"
    library = await client.get("/libraries", headers=admin)
    lib_id = library.json()[0]["id"]
    assert (await client.delete(f"/admin/libraries/{lib_id}", headers=admin)).status_code == 409


async def test_validation(client, make_user):
    _, admin = await make_user(role="admin")
    assert (await client.post("/admin/libraries", json={"name": ""}, headers=admin)).status_code == 422
    assert (await client.post("/admin/libraries/999/floors", json={"name": "F", "level": 1}, headers=admin)).status_code == 404
