"""Push notifications through Firebase Cloud Messaging (HTTP v1 API, outgoing only)."""

import logging
import threading

import requests
from google.auth.transport.requests import Request
from google.oauth2 import service_account

from . import config, db

log = logging.getLogger("fcm")
_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
_creds = None
_lock = threading.Lock()


def _bearer() -> str:
    global _creds
    with _lock:
        if _creds is None:
            _creds = service_account.Credentials.from_service_account_file(
                str(config.SERVICE_ACCOUNT_FILE), scopes=[_SCOPE])
        if not _creds.valid:
            _creds.refresh(Request())
        return _creds.token


def send_to_user(user_id: int, title: str, body: str, data: dict[str, str]) -> int:
    """Send a data message to every phone of one user. Returns how many were delivered."""
    if not config.fcm_enabled():
        return 0
    options = config.firebase_client_options()
    url = f"https://fcm.googleapis.com/v1/projects/{options['project_id']}/messages:send"
    with db.pool().connection() as conn:
        tokens = [r["token"] for r in conn.execute("SELECT token FROM devices WHERE user_id = %s", (user_id,)).fetchall()]
    delivered = 0
    for token in tokens:
        message = {
            "message": {
                "token": token,
                # Data-only + high priority: the app builds the notification itself, even in background.
                "data": {"title": title, "body": body, **data},
                "android": {"priority": "high"},
            }
        }
        resp = requests.post(url, json=message, headers={"Authorization": f"Bearer {_bearer()}"}, timeout=30)
        if resp.status_code == 200:
            delivered += 1
        elif resp.status_code == 404 or "UNREGISTERED" in resp.text:
            with db.pool().connection() as conn:  # app uninstalled or token rotated
                conn.execute("DELETE FROM devices WHERE token = %s", (token,))
                conn.commit()
        else:
            log.warning("FCM send failed (%s): %s", resp.status_code, resp.text[:300])
    return delivered
