"""Google Classroom connector and Gmail trigger (official APIs, read-only scopes).

Sign-in happens on the phone; it sends a one-time server auth code, exchanged here for a
refresh token that is stored encrypted. Classroom is checked every N minutes, and Gmail is
polled every ~2 minutes for Classroom notification emails, which triggers an immediate check.
"""

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

from . import config, db, store

log = logging.getLogger("google")

TOKEN_URL = "https://oauth2.googleapis.com/token"
CLASSROOM = "https://classroom.googleapis.com/v1"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
MAX_PAGES = 6  # per post type and sync: up to 300 announcements/assignments/materials

_tokens: dict[int, tuple[str, float]] = {}
_tokens_lock = threading.Lock()


class GoogleAuthError(RuntimeError):
    """The stored grant no longer works; the user must reconnect the account."""


# ---------- auth ----------

def exchange_code(server_auth_code: str, user_id: int) -> dict:
    """Exchange the phone's one-time code for one user's account; returns {email, id}."""
    if not config.google_enabled():
        raise RuntimeError("Google is not configured on the server (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET)")
    resp = requests.post(TOKEN_URL, data={
        "code": server_auth_code,
        "client_id": config.GOOGLE_CLIENT_ID,
        "client_secret": config.GOOGLE_CLIENT_SECRET,
        "grant_type": "authorization_code",
        "redirect_uri": "",
    }, timeout=30)
    data = resp.json()
    if resp.status_code != 200 or "access_token" not in data:
        raise RuntimeError(f"Google token exchange failed: {data.get('error_description') or data.get('error') or resp.text}")
    refresh = data.get("refresh_token")
    if not refresh:
        raise RuntimeError("Google did not return a refresh token; remove the app's access in your Google account and connect again")
    access = data["access_token"]
    profile = requests.get(f"{GMAIL}/profile", headers={"Authorization": f"Bearer {access}"}, timeout=30).json()
    email = profile.get("emailAddress")
    if not email:
        raise RuntimeError("Could not read the Google account's email address")

    encrypted = config.fernet().encrypt(refresh.encode()).decode()
    with db.pool().connection() as conn:
        row = conn.execute(
            """INSERT INTO google_accounts (user_id, email, refresh_token_enc, scopes, gmail_history_id, status)
               VALUES (%s, %s, %s, %s, %s, 'ok')
               ON CONFLICT (user_id, email) DO UPDATE SET refresh_token_enc = EXCLUDED.refresh_token_enc,
                    scopes = EXCLUDED.scopes, gmail_history_id = EXCLUDED.gmail_history_id, status = 'ok'
               RETURNING id, email""",
            (user_id, email, encrypted, data.get("scope", ""), profile.get("historyId")),
        ).fetchone()
        conn.commit()
    with _tokens_lock:
        _tokens[row["id"]] = (access, time.time() + int(data.get("expires_in", 3600)) - 60)
    return row


def _account(account_id: int) -> dict:
    with db.pool().connection() as conn:
        acc = conn.execute("SELECT * FROM google_accounts WHERE id = %s", (account_id,)).fetchone()
    if acc is None:
        raise GoogleAuthError(f"Google account {account_id} was removed")
    return acc


def _set_account_status(account_id: int, status: str) -> None:
    with db.pool().connection() as conn:
        conn.execute("UPDATE google_accounts SET status = %s WHERE id = %s", (status, account_id))
        conn.commit()


def access_token(account_id: int) -> str:
    with _tokens_lock:
        cached = _tokens.get(account_id)
        if cached and cached[1] > time.time():
            return cached[0]
    acc = _account(account_id)
    refresh = config.fernet().decrypt(acc["refresh_token_enc"].encode()).decode()
    resp = requests.post(TOKEN_URL, data={
        "client_id": config.GOOGLE_CLIENT_ID,
        "client_secret": config.GOOGLE_CLIENT_SECRET,
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }, timeout=30)
    data = resp.json()
    if resp.status_code != 200:
        if data.get("error") in ("invalid_grant", "unauthorized_client"):
            _set_account_status(account_id, "reconnect needed")
            raise GoogleAuthError("Google access was revoked or expired; reconnect the account in the app")
        raise RuntimeError(f"Google token refresh failed: {data}")
    if acc["status"] != "ok":
        _set_account_status(account_id, "ok")
    with _tokens_lock:
        _tokens[account_id] = (data["access_token"], time.time() + int(data.get("expires_in", 3600)) - 60)
    return data["access_token"]


def _get(account_id: int, url: str, params: dict | None = None) -> dict:
    resp = requests.get(url, params=params, headers={"Authorization": f"Bearer {access_token(account_id)}"}, timeout=30)
    if resp.status_code == 401:
        with _tokens_lock:
            _tokens.pop(account_id, None)
        resp = requests.get(url, params=params, headers={"Authorization": f"Bearer {access_token(account_id)}"}, timeout=30)
    if resp.status_code == 403:
        raise RuntimeError(f"Google refused access (403): {resp.text[:300]}")
    resp.raise_for_status()
    return resp.json()


# ---------- Classroom ----------

def list_courses(user_id: int) -> list[dict]:
    """Active courses across one user's connected accounts."""
    with db.pool().connection() as conn:
        accounts = conn.execute("SELECT id, email FROM google_accounts WHERE user_id = %s ORDER BY id",
                                (user_id,)).fetchall()
        added = {r["external_ref"]: r["id"] for r in conn.execute(
            "SELECT id, external_ref FROM sources WHERE kind = 'classroom' AND user_id = %s", (user_id,)).fetchall()}
    courses = []
    for acc in accounts:
        page = None
        while True:
            data = _get(acc["id"], f"{CLASSROOM}/courses",
                        {"courseStates": "ACTIVE", "pageSize": 100, **({"pageToken": page} if page else {})})
            for c in data.get("courses", []):
                courses.append({
                    "id": c["id"],
                    "name": c.get("name", c["id"]),
                    "section": c.get("section"),
                    "account_id": acc["id"],
                    "account_email": acc["email"],
                    "source_id": added.get(c["id"]),
                    "link": c.get("alternateLink"),
                })
            page = data.get("nextPageToken")
            if not page:
                break
    return courses


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _materials_text(materials: list[dict]) -> tuple[list[str], list[str]]:
    lines, links = [], []
    for m in materials or []:
        if "driveFile" in m:
            f = m["driveFile"].get("driveFile", {})
            lines.append(f"Attached file: {f.get('title', 'file')} ({f.get('alternateLink', '')})")
        elif "link" in m:
            url = m["link"].get("url", "")
            lines.append(f"Link: {m['link'].get('title') or url} ({url})")
            if url:
                links.append(url)
        elif "youtubeVideo" in m:
            v = m["youtubeVideo"]
            lines.append(f"Video: {v.get('title', '')} ({v.get('alternateLink', '')})")
        elif "form" in m:
            f = m["form"]
            lines.append(f"Form: {f.get('title', '')} ({f.get('formUrl', '')})")
    return lines, links


def _due(work: dict) -> str | None:
    d = work.get("dueDate")
    if not d:
        return None
    t = work.get("dueTime", {})
    return f"{d['year']:04d}-{d['month']:02d}-{d['day']:02d} {t.get('hours', 23):02d}:{t.get('minutes', 59):02d} UTC"


def compose_item(kind: str, obj: dict) -> tuple[str, dict]:
    """Turn a Classroom object into readable text + metadata for storage and the AI."""
    material_lines, links = _materials_text(obj.get("materials", []))
    if kind == "announcement":
        parts = ["Announcement", obj.get("text", "")]
    elif kind == "coursework":
        parts = [f"Assignment: {obj.get('title', '')}", obj.get("description", "")]
        if _due(obj):
            parts.append(f"Due: {_due(obj)}")
        if obj.get("maxPoints"):
            parts.append(f"Points: {obj['maxPoints']}")
    else:
        parts = [f"Course material: {obj.get('title', '')}", obj.get("description", "")]
    parts.extend(material_lines)
    body = "\n".join(p for p in parts if p and p.strip())
    meta = {"classroom_type": kind, "classroom_id": obj.get("id"), "links": links,
            "due": _due(obj) if kind == "coursework" else None, "updated": obj.get("updateTime")}
    return body, meta


def sync_course(source_id: int, full: bool = False) -> int:
    """Fetch a course's posts and store new or edited ones. Returns count stored.

    Imports posts updated within `classroom_backfill_days` before the course was added
    (or everything when full=True). Already-stored posts are skipped by their id+updateTime.
    """
    source = store.get_source(source_id)
    if source is None or not source["enabled"] or source["kind"] != "classroom":
        return 0
    account_id = int(source["config"].get("account_id", 0))
    course_id = source["external_ref"]
    backfill_days = int(store.get_settings(source["user_id"])["classroom_backfill_days"])
    since = None if full else source["created_at"] - timedelta(days=backfill_days)
    names: dict[str, str | None] = {}

    def author(user_id: str | None) -> str | None:
        if not user_id:
            return None
        if user_id not in names:
            try:
                names[user_id] = _get(account_id, f"{CLASSROOM}/userProfiles/{user_id}").get("name", {}).get("fullName")
            except requests.HTTPError:
                names[user_id] = None
        return names[user_id]

    endpoints = [
        ("announcement", "announcements", "announcements"),
        ("coursework", "courseWork", "courseWork"),
        ("material", "courseWorkMaterials", "courseWorkMaterial"),
    ]
    found = stored = too_old = graded = 0
    errors: list[str] = []
    works: dict[str, dict] = {}
    try:
        for kind, path, key in endpoints:
            page, pages = None, 0
            while True:
                params = {"pageSize": 50}
                if kind != "material":
                    params["orderBy"] = "updateTime desc"
                if page:
                    params["pageToken"] = page
                try:
                    data = _get(account_id, f"{CLASSROOM}/courses/{course_id}/{path}", params)
                except RuntimeError as exc:  # e.g. a permission not granted for one post type
                    log.warning("course %s %s: %s", course_id, path, exc)
                    errors.append(f"{kind}: no access")
                    break
                for obj in data.get(key, []):
                    if obj.get("state") not in (None, "PUBLISHED"):
                        continue
                    found += 1
                    if kind == "coursework":
                        works[obj["id"]] = obj
                    updated = _parse_time(obj.get("updateTime")) or _parse_time(obj.get("creationTime"))
                    if since and updated and updated < since:
                        too_old += 1
                        continue
                    body, meta = compose_item(kind, obj)
                    status, _ = store.store_item(
                        source,
                        external_id=f"{kind}:{obj['id']}:{obj.get('updateTime', '')}",
                        body=body,
                        author=author(obj.get("creatorUserId")),
                        published_at=_parse_time(obj.get("creationTime")),
                        url=obj.get("alternateLink"),
                        metadata=meta,
                    )
                    stored += status == "queued"
                page, pages = data.get("nextPageToken"), pages + 1
                if not page or pages >= MAX_PAGES:
                    break
        try:
            graded = sync_grades(source, account_id, course_id, works, since)
        except RuntimeError as exc:
            log.warning("course %s submissions: %s", course_id, exc)
            errors.append("grades: no access")
        summary = f"synced: {found} posts, {stored} new"
        if graded:
            summary += f", {graded} new grade(s)"
        if too_old:
            summary += f", {too_old} older than {backfill_days} days skipped"
        if errors:
            summary += "; " + ", ".join(errors)
        store.set_source_status(source_id, summary)
        log.info("course %s: %s", course_id, summary)
    except GoogleAuthError as exc:
        store.set_source_status(source_id, "reconnect Google account")
        raise
    except Exception as exc:
        store.set_source_status(source_id, f"sync error: {str(exc)[:120]}")
        raise
    return stored


def _grade_time(sub: dict):
    """When the grade was given (latest grade/return event), else the submission's update time."""
    times = []
    for h in sub.get("submissionHistory", []):
        if "gradeHistory" in h:
            times.append(_parse_time(h["gradeHistory"].get("gradeTimestamp")))
        elif h.get("stateHistory", {}).get("state") == "RETURNED":
            times.append(_parse_time(h["stateHistory"].get("stateTimestamp")))
    times = [t for t in times if t]
    return max(times) if times else _parse_time(sub.get("updateTime"))


def _num(x) -> str:
    return f"{x:g}" if isinstance(x, (int, float)) else str(x)


def sync_grades(source: dict, account_id: int, course_id: str, works: dict[str, dict], since) -> int:
    """Your own submissions: store an item when work is graded or returned (a changed grade = new item)."""
    stored, page, pages = 0, None, 0
    while True:
        params = {"pageSize": 50}
        if page:
            params["pageToken"] = page
        data = _get(account_id, f"{CLASSROOM}/courses/{course_id}/courseWork/-/studentSubmissions", params)
        for sub in data.get("studentSubmissions", []):
            grade = sub.get("assignedGrade")
            if grade is None and sub.get("state") != "RETURNED":
                continue
            when = _grade_time(sub)
            if since and when and when < since:
                continue
            work = works.get(sub.get("courseWorkId"), {})
            title = work.get("title") or "an assignment"
            max_points = work.get("maxPoints")
            score = (f"{_num(grade)}/{_num(max_points)}" if grade is not None and max_points else
                     _num(grade) if grade is not None else None)
            lines = [f"Graded: {title}" if score else f"Returned: {title}",
                     f"Score: {score}" if score else "Returned by the teacher (no grade given)",
                     f"Course: {source['name']}"]
            if sub.get("late"):
                lines.append("Submitted late")
            status, _ = store.store_item(
                source,
                external_id=f"grade:{sub['id']}:{grade}:{sub.get('state')}",
                body="\n".join(lines),
                published_at=when,
                url=sub.get("alternateLink") or work.get("alternateLink"),
                metadata={"classroom_type": "grade", "assignment": title, "score": score,
                          "course_work_id": sub.get("courseWorkId"), "late": bool(sub.get("late"))},
            )
            stored += status == "queued"
        page, pages = data.get("nextPageToken"), pages + 1
        if not page or pages >= MAX_PAGES:
            break
    return stored


def grade_facts(source: dict, item: dict) -> dict:
    """Facts for a grade item, built without the AI (it is already structured)."""
    meta = item.get("metadata") or {}
    title = (f"Graded: {meta.get('assignment')} – {meta['score']}" if meta.get("score")
             else f"Returned: {meta.get('assignment')}")
    summary = (f"Your work \"{meta.get('assignment')}\" in {source['name']} was "
               + (f"graded {meta['score']}." if meta.get("score") else "returned by the teacher without a grade.")
               + (" It was submitted late." if meta.get("late") else ""))
    return {"title": title, "category": "assignment", "summary": summary, "posted_by": None, "deadline": None,
            "key_points": [], "links": [], "action_required": False}


# ---------- Gmail trigger ----------

def poll_gmail(account_id: int) -> bool:
    """Check for new Classroom notification emails since the last check.

    Returns True when one arrived (caller then syncs that account's courses right away).
    Needs only gmail.metadata: it reads sender headers, never message bodies.
    """
    acc = _account(account_id)
    with db.pool().connection() as conn:
        conn.execute("UPDATE google_accounts SET last_polled_at = now() WHERE id = %s", (account_id,))
        conn.commit()
    start = acc["gmail_history_id"]
    if not start:
        profile = _get(account_id, f"{GMAIL}/profile")
        _save_history(account_id, profile["historyId"])
        return False

    found, newest, page = False, start, None
    try:
        while True:
            params = {"startHistoryId": start, "historyTypes": "messageAdded", "labelId": "INBOX"}
            if page:
                params["pageToken"] = page
            data = _get(account_id, f"{GMAIL}/history", params)
            newest = data.get("historyId", newest)
            for h in data.get("history", []):
                for added in h.get("messagesAdded", []):
                    msg_id = added["message"]["id"]
                    meta = _get(account_id, f"{GMAIL}/messages/{msg_id}",
                                {"format": "metadata", "metadataHeaders": "From"})
                    sender = next((x["value"] for x in meta.get("payload", {}).get("headers", [])
                                   if x["name"].lower() == "from"), "")
                    if "classroom.google.com" in sender.lower():
                        found = True
            page = data.get("nextPageToken")
            if not page:
                break
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 404:  # history too old: reset
            profile = _get(account_id, f"{GMAIL}/profile")
            _save_history(account_id, profile["historyId"])
            return True
        raise
    _save_history(account_id, newest)
    return found


def _save_history(account_id: int, history_id: str) -> None:
    with db.pool().connection() as conn:
        conn.execute("UPDATE google_accounts SET gmail_history_id = %s WHERE id = %s", (str(history_id), account_id))
        conn.commit()


def classroom_sources_for(account_id: int) -> list[int]:
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT s.id FROM sources s JOIN google_accounts g ON g.id = (s.config->>'account_id')::bigint
                WHERE s.kind = 'classroom' AND s.enabled AND g.id = %s AND s.user_id = g.user_id""",
            (account_id,),
        ).fetchall()
    return [r["id"] for r in rows]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
