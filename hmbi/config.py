"""Application configuration."""

from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional
import os
from pathlib import Path


def _read_version() -> str:
    """VERSION is the record (hm CLAUDE.md §6b); the image COPYs it to /app.
    A literal here drifted from it the moment someone bumped one and not the
    other, so it is read, never written twice."""
    for p in (Path(__file__).resolve().parent.parent / "VERSION", Path("/app/VERSION")):
        if p.is_file():
            return p.read_text().strip()
    return "0.0.0"


class Settings(BaseSettings):
    app_name: str = "HMbi"
    version: str = _read_version()
    debug: bool = False

    # Database
    database_url: str = "sqlite+aiosqlite:////data/hmbi/data/hmbi.db"

    # Seals the secrets stored in the database (hmbi/seal.py: the CalDAV and source
    # credentials; the instance settings are HMC's since 2.0.0). Required: the
    # app refuses to start on the default or on anything short (check_secret_key).
    secret_key: str = "changeme-in-production"

    # Peers whose X-Forwarded-For uvicorn believes. Traefik reaches the host
    # port through the podman bridge, so it arrives as the gateway 10.89.0.1;
    # a tunnel sidecar would arrive as 127.0.0.1. NOT the LAN: a LAN client
    # hitting :8143 directly could then forge its address and pass as a
    # home-network caller (display keys, /metrics; hmbi#8, phase 1).
    trusted_proxies: list[str] = ["127.0.0.1", "10.89.0.1"]

    # The time zone is one house's detail, so the stack file sets it (TZ)
    # and the built-in value is what a stranger's
    # fresh install sees (hmkit blocks/oss.md): UTC. No model address or key
    # lives here: a model is asked through HMC's gateway (hmbi/llm.py).
    tz: str = "UTC"

    # Telegram
    telegram_bot_token: Optional[str] = None
    telegram_webhook_url: Optional[str] = None

    # CalDAV: each person enters their own account in Account. There is no
    # instance-wide login: with one, a person who saved a URL and no password
    # had the operator's Posteo credentials sent there (removed in 1.0.0).

    # In-app SQLite snapshots (snapshot.py). Empty dir = <db dir>/backups,
    # the contract's `storage.snapshots`. Taken on request only, so there is
    # no hour: the caller runs the server backup right after (contract 1.3).
    # Keep is short on purpose: history is the server backup's retention.
    backup_dir: str = ""
    backup_keep: int = 3

    # Prometheus scrape from outside the private ranges. Unset means nobody.
    metrics_token: str = ""

    # Each document's original bytes, `<owner id>/<sha256>` (hmbi/documents.py), on the data volume.
    documents_dir: str = "/data/hmbi/data/documents"

    # Local folder watch
    incoming_folder: str = "/data/hmbi/incoming"

    # SVG rasteriser for PNG export (Debian package `resvg`). No browser:
    # Chromium was 0.5 GB of image for one picture (hmbi#8).
    resvg_path: str = "/usr/bin/resvg"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()

_WEAK_KEYS = {"", "changeme-in-production", "changeme", "secret"}


def check_secret_key() -> None:
    """Refuse to run with a guessable SECRET_KEY. It seals every stored
    credential, so a default key is as good as storing them in the clear."""
    if settings.debug or os.environ.get("HMBI_ALLOW_WEAK_KEY") == "1":
        return
    k = settings.secret_key or ""
    if k in _WEAK_KEYS or len(k) < 32:
        raise SystemExit(
            "SECRET_KEY is unset, a default, or shorter than 32 characters. "
            "Generate one with: python -c 'import secrets; print(secrets.token_hex(32))'")

# Ensure data directories exist
os.makedirs("/data/hmbi/data", exist_ok=True)
os.makedirs(settings.incoming_folder, exist_ok=True)