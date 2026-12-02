"""Paths and optional integrations. Every integration is optional: missing config disables it."""

import json
import os
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet

SECRETS_DIR = Path(os.environ.get("SECRETS_DIR", "/run/app-secrets"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))

SERVICE_ACCOUNT_FILE = SECRETS_DIR / "service-account.json"
GOOGLE_SERVICES_FILE = SECRETS_DIR / "google-services.json"

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/classroom.courses.readonly",
    "https://www.googleapis.com/auth/classroom.announcements.readonly",
    "https://www.googleapis.com/auth/classroom.coursework.me.readonly",
    "https://www.googleapis.com/auth/classroom.courseworkmaterials.readonly",
    "https://www.googleapis.com/auth/classroom.rosters.readonly",
    "https://www.googleapis.com/auth/gmail.metadata",
]


def google_enabled() -> bool:
    return bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)


def fcm_enabled() -> bool:
    return SERVICE_ACCOUNT_FILE.is_file() and GOOGLE_SERVICES_FILE.is_file()


@lru_cache(maxsize=1)
def firebase_client_options() -> dict | None:
    """Client config the phone needs to start Firebase, read from google-services.json."""
    if not GOOGLE_SERVICES_FILE.is_file():
        return None
    data = json.loads(GOOGLE_SERVICES_FILE.read_text(encoding="utf-8"))
    project = data["project_info"]
    client = next(
        (c for c in data["client"]
         if c["client_info"]["android_client_info"]["package_name"] == "app.aggregator.listener"),
        data["client"][0],
    )
    return {
        "project_id": project["project_id"],
        "sender_id": project["project_number"],
        "app_id": client["client_info"]["mobilesdk_app_id"],
        "api_key": client["api_key"][0]["current_key"],
    }


@lru_cache(maxsize=1)
def fernet() -> Fernet:
    """Encryption key for stored Google tokens, generated once into the data volume."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not os.access(DATA_DIR, os.W_OK):
        raise RuntimeError(
            f"{DATA_DIR} is not writable by the app. On the server run: "
            "docker compose exec -u root api chown -R app:app /data"
        )
    key_file = DATA_DIR / "secret.key"
    if not key_file.exists():
        try:
            with open(key_file, "xb") as fh:  # exclusive create: api and worker may race
                fh.write(Fernet.generate_key())
            key_file.chmod(0o600)
        except FileExistsError:
            pass
    return Fernet(key_file.read_bytes().strip())
