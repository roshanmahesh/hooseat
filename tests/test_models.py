from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.models import (
    Floor,
    Library,
    Reservation,
    ReservationSlot,
    ReservationStatus,
    Seat,
    User,
)

SLOT = timedelta(minutes=30)
T10 = datetime(2027, 1, 15, 10, 0, tzinfo=UTC)


def book(user: User, seat: Seat, start: datetime, end: datetime, key: str) -> Reservation:
    """Build a confirmed reservation with one slot row per 30 minutes."""
    slots = []
    t = start
    while t < end:
        slots.append(ReservationSlot(seat=seat, slot_start=t))
        t += SLOT
    return Reservation(
        user=user, seat=seat, slot_start=start, slot_end=end, idempotency_key=key, slots=slots
    )


@pytest.fixture
async def graph(session):
    seat = Seat(label="2A1", x=0, y=0, has_outlet=True)
    library = Library(name="Test Library", floors=[Floor(name="Level 2", level=2, seats=[seat])])
    alice = User(email="alice@virginia.edu", hashed_password="x")
    bob = User(email="bob@virginia.edu", hashed_password="x")
    session.add_all([library, alice, bob])
    await session.commit()
    return {"seat": seat, "library": library, "alice": alice, "bob": bob}


async def test_full_graph_round_trips(session, graph):
    session.add(book(graph["alice"], graph["seat"], T10, T10 + 2 * SLOT, "k1"))
    await session.commit()

    reservation = await session.scalar(select(Reservation))
    await session.refresh(reservation, ["slots", "seat"])
    assert reservation.status is ReservationStatus.CONFIRMED
    assert [s.slot_start for s in reservation.slots] == [T10, T10 + SLOT]
    assert reservation.seat.floor_id == graph["library"].floors[0].id
    assert reservation.created_at is not None


async def test_same_slot_cannot_be_double_booked(session, graph):
    session.add(book(graph["alice"], graph["seat"], T10, T10 + SLOT, "k1"))
    await session.commit()

    session.add(book(graph["bob"], graph["seat"], T10, T10 + SLOT, "k2"))
    with pytest.raises(IntegrityError, match="uq_reservation_slots_seat_id_slot_start"):
        await session.commit()


async def test_overlapping_ranges_cannot_be_double_booked(session, graph):
    # 10:00-12:00 vs 10:30-11:00: different start times, still an overlap.
    session.add(book(graph["alice"], graph["seat"], T10, T10 + 4 * SLOT, "k1"))
    await session.commit()

    session.add(book(graph["bob"], graph["seat"], T10 + SLOT, T10 + 2 * SLOT, "k2"))
    with pytest.raises(IntegrityError, match="uq_reservation_slots_seat_id_slot_start"):
        await session.commit()


async def test_cancelled_booking_frees_the_slot(session, graph):
    first = book(graph["alice"], graph["seat"], T10, T10 + SLOT, "k1")
    session.add(first)
    await session.commit()

    first.status = ReservationStatus.CANCELLED
    first.cancelled_at = datetime.now(UTC)
    first.slots.clear()
    await session.commit()

    session.add(book(graph["bob"], graph["seat"], T10, T10 + SLOT, "k2"))
    await session.commit()
    assert await session.scalar(select(func.count()).select_from(Reservation)) == 2


async def test_four_hour_booking_allowed(session, graph):
    session.add(book(graph["alice"], graph["seat"], T10, T10 + timedelta(hours=4), "k1"))
    await session.commit()


async def test_booking_over_four_hours_rejected(session, graph):
    session.add(book(graph["alice"], graph["seat"], T10, T10 + timedelta(hours=4, minutes=30), "k1"))
    with pytest.raises(IntegrityError, match="ck_reservations_max_duration"):
        await session.commit()


async def test_unaligned_slot_rejected(session, graph):
    start = T10 + timedelta(minutes=15)
    session.add(book(graph["alice"], graph["seat"], start, start + SLOT, "k1"))
    with pytest.raises(IntegrityError, match="aligned"):
        await session.commit()


async def test_end_must_follow_start(session, graph):
    session.add(
        Reservation(
            user=graph["alice"], seat=graph["seat"], slot_start=T10, slot_end=T10, idempotency_key="k1"
        )
    )
    with pytest.raises(IntegrityError, match="ck_reservations_end_after_start"):
        await session.commit()


async def test_idempotency_key_unique_per_user(session, graph):
    session.add(book(graph["alice"], graph["seat"], T10, T10 + SLOT, "same-key"))
    # Another user may reuse the same key string.
    session.add(book(graph["bob"], graph["seat"], T10 + SLOT, T10 + 2 * SLOT, "same-key"))
    await session.commit()

    session.add(book(graph["alice"], graph["seat"], T10 + 4 * SLOT, T10 + 5 * SLOT, "same-key"))
    with pytest.raises(IntegrityError, match="uq_reservations_user_id_idempotency_key"):
        await session.commit()


async def test_deleting_library_cascades_to_floors_and_seats(session, graph):
    await session.delete(graph["library"])
    await session.commit()

    assert await session.scalar(select(func.count()).select_from(Floor)) == 0
    assert await session.scalar(select(func.count()).select_from(Seat)) == 0
