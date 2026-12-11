"""Settings, read once from the environment (and an optional ``.env``) into a typed object.

Every variable is optional; see ``.env.example`` for the full list with defaults.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import __version__

PROVIDERS = ("openlibrary", "googlebooks")


def _read_dotenv(path: Path) -> dict[str, str]:
    """``KEY=VALUE`` lines; never executed. Values already in the environment win."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _flag(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    db_path: Path = Path("bookstore.db")
    offline: bool = False
    user_agent: str = f"bookstore/{__version__}"
    providers: tuple[str, ...] = PROVIDERS
    google_books_api_key: str | None = None
    auto_accept: float = 0.88
    review_floor: float = 0.45
    request_interval: float = 1.0
    http_timeout: float = 15.0
    cache_days: int = 90
    currency: str = "USD"
    cors_origins: tuple[str, ...] = field(default_factory=tuple)
    log_level: str = "INFO"
    log_format: str = "text"

    def with_db(self, path: str | Path | None) -> "Settings":
        return self if path is None else replace(self, db_path=Path(path))


def load_settings(env: dict[str, str] | None = None, dotenv: Path | None = Path(".env")) -> Settings:
    """Build Settings from ``env`` (default: ``os.environ`` over ``.env``)."""
    if env is None:
        merged = _read_dotenv(dotenv) if dotenv else {}
        merged.update(os.environ)
        env = merged
    providers = tuple(p.strip() for p in env.get("BOOKSTORE_PROVIDERS", ",".join(PROVIDERS)).split(",") if p.strip())
    unknown = sorted(set(providers) - set(PROVIDERS))
    if unknown:
        raise ValueError(f"BOOKSTORE_PROVIDERS names unknown providers: {', '.join(unknown)} (known: {', '.join(PROVIDERS)})")
    origins = tuple(o.strip() for o in env.get("BOOKSTORE_CORS_ORIGINS", "").split(",") if o.strip())
    settings = Settings(
        db_path=Path(env.get("BOOKSTORE_DB", "bookstore.db")),
        offline=_flag(env.get("BOOKSTORE_OFFLINE")),
        user_agent=env.get("BOOKSTORE_USER_AGENT") or f"bookstore/{__version__}",
        providers=providers,
        google_books_api_key=env.get("GOOGLE_BOOKS_API_KEY") or None,
        auto_accept=float(env.get("BOOKSTORE_AUTO_ACCEPT", 0.88)),
        review_floor=float(env.get("BOOKSTORE_REVIEW_FLOOR", 0.45)),
        request_interval=float(env.get("BOOKSTORE_REQUEST_INTERVAL", 1.0)),
        http_timeout=float(env.get("BOOKSTORE_HTTP_TIMEOUT", 15.0)),
        cache_days=int(env.get("BOOKSTORE_CACHE_DAYS", 90)),
        currency=env.get("BOOKSTORE_CURRENCY", "USD").upper(),
        cors_origins=origins,
        log_level=env.get("LOG_LEVEL", "INFO").upper(),
        log_format=env.get("LOG_FORMAT", "text").lower(),
    )
    if not 0 < settings.review_floor <= settings.auto_accept <= 1:
        raise ValueError("need 0 < BOOKSTORE_REVIEW_FLOOR <= BOOKSTORE_AUTO_ACCEPT <= 1")
    return settings
