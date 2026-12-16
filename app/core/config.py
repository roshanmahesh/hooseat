from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

INSECURE_DEV_SECRET = "dev-insecure-secret-change-me-0123456789"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"
    database_url: str = "postgresql+asyncpg://hooseat:hooseat@postgres:5432/hooseat"
    redis_url: str = "redis://redis:6379/0"
    db_pool_size: int = 10
    db_max_overflow: int = 20

    # Auth
    jwt_secret: str = INSECURE_DEV_SECRET
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 30
    refresh_token_days: int = 7
    bcrypt_rounds: int = 12

    # Holds and bookings
    hold_ttl_seconds: float = 300
    # The sweeper waits this long past a hold's expiry before recording it as
    # EXPIRED, so a confirm that started just before expiry can finish first.
    hold_expiry_grace_seconds: float = 5
    hold_sweep_interval_seconds: float = 1
    booking_horizon_days: int = 14

    # Seat map: "a day" is a calendar day on campus.
    campus_timezone: str = "America/New_York"
    seat_map_cache_seconds: int = 30

    # Rate limits (per minute). Login is per client IP; the rest per user.
    rate_limit_enabled: bool = True
    rate_limit_login: int = 5
    rate_limit_holds: int = 10
    rate_limit_confirms: int = 20
    rate_limit_reads: int = 120

    # Built React app (npm run build in frontend/). Served at / when present;
    # the Docker image sets this to /srv/frontend.
    frontend_dist: str = "frontend/dist"

    # Background work (hold sweeper). Off in tests, which call it directly.
    run_background_tasks: bool = True

    @model_validator(mode="after")
    def _no_dev_secret_in_production(self) -> "Settings":
        if self.environment == "production" and self.jwt_secret == INSECURE_DEV_SECRET:
            raise ValueError("JWT_SECRET must be set in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
