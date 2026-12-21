"""Runtime configuration loaded from environment variables."""

from dataclasses import dataclass
from os import getenv


def _cors_origins() -> list[str]:
    raw_origins = getenv("API_CORS_ORIGINS", "http://localhost:5173")
    return [origin.strip() for origin in raw_origins.split(",") if origin.strip()]


@dataclass(frozen=True)
class Settings:
    """Application settings that do not contain secrets in logs or responses."""

    database_url: str
    cors_origins: list[str]
    auth_secret: str
    auth_access_token_minutes: int
    provider_credentials_key: str
    provider_sync_interval_seconds: int


def get_settings() -> Settings:
    """Return settings for the current process."""
    return Settings(
        database_url=getenv("DATABASE_URL", ""),
        cors_origins=_cors_origins(),
        auth_secret=getenv("AUTH_SECRET", ""),
        auth_access_token_minutes=int(getenv("AUTH_ACCESS_TOKEN_MINUTES", "480")),
        provider_credentials_key=getenv("PROVIDER_CREDENTIALS_KEY", ""),
        provider_sync_interval_seconds=int(getenv("PROVIDER_SYNC_INTERVAL_SECONDS", "300")),
    )

