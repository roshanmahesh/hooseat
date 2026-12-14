import enum
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin
from app.models.seat import Seat
from app.models.user import User

SLOT_SECONDS = 30 * 60
MAX_BOOKING_HOURS = 4


class ReservationStatus(enum.StrEnum):
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


def _aligned(column: str) -> str:
    # Epoch arithmetic rather than EXTRACT(MINUTE ...): minute extraction on a
    # timestamptz depends on the session time zone, which breaks for zones with
    # half-hour offsets. Epoch seconds are zone-independent.
    return f"extract(epoch from {column}) % {SLOT_SECONDS} = 0"


class Reservation(TimestampMixin, Base):
    """One booking: a contiguous range of 30-minute slots on one seat.

    Status meanings: CONFIRMED (a booking; "past" is decided by slot_end, not
    status), CANCELLED (user cancelled; slot rows deleted), EXPIRED (a hold
    that was never confirmed, recorded by the sweeper for metrics; it never
    had slot rows).

    This row is the booking's record and history. It does NOT by itself stop
    double-booking; see ReservationSlot for that.
    """

    __tablename__ = "reservations"
    __table_args__ = (
        # Same Idempotency-Key from the same user must map to one booking.
        UniqueConstraint("user_id", "idempotency_key"),
        # A hold becomes at most one reservation row: CONFIRMED, or EXPIRED if
        # the sweeper recorded it as never confirmed. Never both.
        UniqueConstraint("hold_id"),
        # Bookings made by a user always carry their Idempotency-Key; only
        # sweeper-written EXPIRED rows have none.
        CheckConstraint(
            "status = 'EXPIRED' OR idempotency_key IS NOT NULL",
            name="idempotency_key_required",
        ),
        CheckConstraint("slot_end > slot_start", name="end_after_start"),
        CheckConstraint(
            f"slot_end - slot_start <= interval '{MAX_BOOKING_HOURS} hours'",
            name="max_duration",
        ),
        CheckConstraint(_aligned("slot_start"), name="start_aligned"),
        CheckConstraint(_aligned("slot_end"), name="end_aligned"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # RESTRICT: a seat with booking history should be retired, not deleted.
    seat_id: Mapped[int] = mapped_column(
        ForeignKey("seats.id", ondelete="RESTRICT"), index=True
    )
    slot_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    slot_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[ReservationStatus] = mapped_column(
        Enum(ReservationStatus, name="reservation_status"),
        default=ReservationStatus.CONFIRMED,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    hold_id: Mapped[str | None] = mapped_column(String(64))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship()
    seat: Mapped[Seat] = relationship()
    slots: Mapped[list["ReservationSlot"]] = relationship(
        back_populates="reservation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ReservationSlot.slot_start",
    )


class ReservationSlot(Base):
    """One occupied 30-minute slot of a CONFIRMED reservation.

    Design tradeoff: a booking spans up to 8 slots, so a unique index on the
    reservation's start time alone would miss overlaps (10:00-12:00 vs
    10:30-11:00). Writing one row per slot lets a plain UNIQUE(seat_id,
    slot_start) be the database's final guard against double-booking, even if
    the Redis hold layer fails or races. Rows exist only while the booking is
    CONFIRMED: cancelling or expiring a reservation deletes its slot rows, which
    frees the seat while the Reservation row stays as history.

    The alternative, an exclusion constraint over tstzrange, needs the
    btree_gist extension and gives less obvious errors; per-slot rows keep the
    guard a simple unique violation.
    """

    __tablename__ = "reservation_slots"
    __table_args__ = (
        UniqueConstraint("seat_id", "slot_start"),
        CheckConstraint(_aligned("slot_start"), name="start_aligned"),
    )

    reservation_id: Mapped[int] = mapped_column(
        ForeignKey("reservations.id", ondelete="CASCADE"), primary_key=True
    )
    slot_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True
    )
    seat_id: Mapped[int] = mapped_column(ForeignKey("seats.id", ondelete="RESTRICT"))

    reservation: Mapped[Reservation] = relationship(back_populates="slots")
    seat: Mapped[Seat] = relationship()
