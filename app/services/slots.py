"""30-minute slot arithmetic and booking-window validation."""

from datetime import UTC, datetime, timedelta

from app.core.config import get_settings
from app.core.errors import BadRequest
from app.models.reservation import MAX_BOOKING_HOURS, SLOT_SECONDS

SLOT = timedelta(seconds=SLOT_SECONDS)
MAX_SLOTS = MAX_BOOKING_HOURS * 3600 // SLOT_SECONDS


def is_aligned(dt: datetime) -> bool:
    return int(dt.timestamp()) % SLOT_SECONDS == 0 and dt.microsecond == 0


def floor_to_slot(dt: datetime) -> datetime:
    epoch = int(dt.timestamp())
    return datetime.fromtimestamp(epoch - epoch % SLOT_SECONDS, UTC)


def slot_starts(start: datetime, end: datetime) -> list[datetime]:
    slots, t = [], start
    while t < end:
        slots.append(t)
        t += SLOT
    return slots


def validate_range(start: datetime, end: datetime, now: datetime) -> list[datetime]:
    """Check a requested [start, end) booking range; return its slot starts.

    Rules: timezone-aware, on 30-minute boundaries, 1-8 slots (max 4 hours),
    not already over, and within the booking horizon. The slot in progress
    may be booked (its start is in the past but it has time left).
    """
    if start.tzinfo is None or end.tzinfo is None:
        raise BadRequest("invalid_time", "Times must include a timezone.")
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    if not (is_aligned(start) and is_aligned(end)):
        raise BadRequest("invalid_time", "Times must fall on :00 or :30.")
    if end <= start:
        raise BadRequest("invalid_time", "slot_end must be after slot_start.")
    if end - start > timedelta(hours=MAX_BOOKING_HOURS):
        raise BadRequest("too_long", f"Bookings are at most {MAX_BOOKING_HOURS} hours.")
    if start < floor_to_slot(now):
        raise BadRequest("in_past", "That time has already passed.")
    horizon = get_settings().booking_horizon_days
    if start > now + timedelta(days=horizon):
        raise BadRequest("too_far_ahead", f"Bookings open {horizon} days ahead.")
    return slot_starts(start, end)
