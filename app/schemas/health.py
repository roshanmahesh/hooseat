from typing import Literal

from pydantic import BaseModel

ComponentStatus = Literal["ok", "error"]


class HealthResponse(BaseModel):
    status: ComponentStatus
    database: ComponentStatus
    redis: ComponentStatus
