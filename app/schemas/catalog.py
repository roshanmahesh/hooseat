from pydantic import BaseModel, ConfigDict, Field


class SeatBase(BaseModel):
    label: str = Field(min_length=1, max_length=20)
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    has_outlet: bool = False
    is_window: bool = False
    is_quiet_zone: bool = False


class SeatCreate(SeatBase):
    pass


class SeatUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=20)
    x: int | None = Field(default=None, ge=0)
    y: int | None = Field(default=None, ge=0)
    has_outlet: bool | None = None
    is_window: bool | None = None
    is_quiet_zone: bool | None = None


class SeatOut(SeatBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    floor_id: int


class FloorCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    level: int


class FloorUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    level: int | None = None


class FloorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    library_id: int
    name: str
    level: int


class FloorDetail(FloorOut):
    seats: list[SeatOut]


class LibraryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    address: str | None = Field(default=None, max_length=300)


class LibraryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    address: str | None = Field(default=None, max_length=300)


class LibraryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    address: str | None
    floors: list[FloorOut]
