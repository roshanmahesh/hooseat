from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict

from app.models import ReservationStatus


class HoldCreate(BaseModel):
    seat_id: int
    slot_start: AwareDatetime
    slot_end: AwareDatetime


class HoldOut(BaseModel):
    hold_id: str
    hold_token: str
    seat_id: int
    floor_id: int
    slot_start: datetime
    slot_end: datetime
    expires_at: datetime


class BookingConfirm(BaseModel):
    hold_token: str


class BookingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    seat_id: int
    slot_start: datetime
    slot_end: datetime
    status: ReservationStatus
    created_at: datetime
    cancelled_at: datetime | None


class HoldMetrics(BaseModel):
    holds_expired: int
