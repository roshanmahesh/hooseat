from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.library import Floor


class Seat(Base):
    __tablename__ = "seats"
    __table_args__ = (UniqueConstraint("floor_id", "label"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    floor_id: Mapped[int] = mapped_column(
        ForeignKey("floors.id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str] = mapped_column(String(20))
    # Position on the floor map, in abstract grid units the frontend scales.
    x: Mapped[int]
    y: Mapped[int]
    has_outlet: Mapped[bool] = mapped_column(server_default=false())
    is_window: Mapped[bool] = mapped_column(server_default=false())
    is_quiet_zone: Mapped[bool] = mapped_column(server_default=false())

    floor: Mapped["Floor"] = relationship(back_populates="seats")
