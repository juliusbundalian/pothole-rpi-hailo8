"""Validated configuration for the deployed RoadWatch API connection."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ApiConnectionConfig:
    """Connection settings whose credential is deliberately excluded from repr."""

    environment: str
    api_url: str
    device_api_key: str = field(repr=False)
    state_dir: Path = Path("roadwatch_state")

    @classmethod
    def from_environment(cls, environ: Mapping[str, str]) -> "ApiConnectionConfig":
        environment = environ.get("ROADWATCH_ENVIRONMENT", "development").strip().lower()
        if environment not in {"development", "staging", "production"}:
            raise ValueError("ROADWATCH_ENVIRONMENT must be development, staging, or production")

        api_url = environ.get("ROADWATCH_API_URL", "").strip().rstrip("/")
        try:
            parsed = urlsplit(api_url)
        except ValueError:
            raise ValueError("ROADWATCH_API_URL is invalid") from None
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("ROADWATCH_API_URL must be HTTP(S)")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("ROADWATCH_API_URL must not contain credentials, query, or fragment")
        if environment == "production" and parsed.scheme != "https":
            raise ValueError("production ROADWATCH_API_URL must use HTTPS")

        key = environ.get("ROADWATCH_DEVICE_API_KEY", "").strip()
        if not key:
            raise ValueError("ROADWATCH_DEVICE_API_KEY is required")

        return cls(environment, api_url, key, Path(environ.get("ROADWATCH_STATE_DIR", "roadwatch_state")))
