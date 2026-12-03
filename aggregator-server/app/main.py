"""HTTP API used by the Android app (reached over Tailscale)."""

import hmac
import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import config, db, store


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_schema()
    yield


app = FastAPI(title="Aggregator API", version="0.2", lifespan=lifespan)


def require_token(x_api_key: str = Header(default="")) -> None:
    expected = os.environ["APP_API_TOKEN"]
    if not hmac.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="invalid API key")


auth = [Depends(require_token)]


# ---------- models ----------

class SourceIn(BaseModel):
    kind: str = Field(min_length=1, max_length=50)
    external_ref: str = Field(min_length=1, max_length=500)
    name: str = Field(min_length=1, max_length=200)
    enabled: bool = False
    interest_profile: str = ""
    config: dict[str, Any] = {}


class SourcePatch(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    interest_profile: str | None = None
    config: dict[str, Any] | None = None


class IngestIn(BaseModel):
    source_kind: str
    source_ref: str
    source_name: str | None = None
    external_id: str
    author: str | None = None
    published_at: datetime | None = None
    body: str = Field(min_length=1, max_length=100_000)
    url: str | None = None
    metadata: dict[str, Any] = {}


class DeviceIn(BaseModel):
    token: str = Field(min_length=10, max_length=4096)


class GoogleConnectIn(BaseModel):
    server_auth_code: str = Field(min_length=10)


class CourseIn(BaseModel):
    course_id: str
    account_id: int
    name: str
    interest_profile: str = ""


# ---------- basics ----------

@app.get("/health")
def health() -> dict:
    with db.pool().connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/app-config", dependencies=auth)
def app_config() -> dict:
    """What the phone needs to enable optional features."""
    return {
        "firebase": config.firebase_client_options() if config.fcm_enabled() else None,
        "google_web_client_id": config.GOOGLE_CLIENT_ID or None,
        "google_scopes": config.GOOGLE_SCOPES if config.google_enabled() else [],
        "github_token": bool(config.GITHUB_TOKEN),
    }


@app.get("/jobs/stats", dependencies=auth)
def job_stats() -> list[dict]:
    with db.pool().connection() as conn:
        return conn.execute("SELECT status, count(*) AS n FROM jobs GROUP BY status").fetchall()


# ---------- settings ----------

_LIMITS = {
    "max_link_depth": (0, 3),
    "max_links_per_item": (0, 10),
    "classroom_poll_minutes": (5, 1440),
    "gmail_poll_seconds": (60, 3600),
    "classroom_backfill_days": (7, 730),
}


@app.get("/settings", dependencies=auth)
def get_settings() -> dict:
    return store.get_settings()


@app.put("/settings", dependencies=auth)
def put_settings(changes: dict[str, Any]) -> dict:
    clean: dict[str, Any] = {}
    for key, value in changes.items():
        default = store.DEFAULT_SETTINGS.get(key)
        if default is None and key not in store.DEFAULT_SETTINGS:
            continue
        if isinstance(default, bool):
            clean[key] = bool(value)
        elif isinstance(default, int):
            low, high = _LIMITS.get(key, (0, 10**6))
            clean[key] = max(low, min(high, int(value)))
        elif isinstance(default, list):
            clean[key] = sorted({str(v).strip().lower() for v in (value or []) if str(v).strip()})
    return store.update_settings(clean)


# ---------- devices (push notifications) ----------

@app.post("/devices", dependencies=auth, status_code=204)
def register_device(device: DeviceIn) -> None:
    with db.pool().connection() as conn:
        conn.execute(
            """INSERT INTO devices (token) VALUES (%s)
               ON CONFLICT (token) DO UPDATE SET last_seen_at = now()""",
            (device.token,),
        )
        conn.commit()


@app.post("/devices/test", dependencies=auth)
def test_push() -> dict:
    if not config.fcm_enabled():
        raise HTTPException(400, "Push notifications are not configured on the server")
    from . import fcm

    sent = fcm.send_to_all("Test notification", "Push notifications work.", {"source_id": "", "item_id": ""})
    return {"delivered": sent}


# ---------- sources ----------

@app.get("/sources", dependencies=auth)
def list_sources() -> list[dict]:
    with db.pool().connection() as conn:
        return conn.execute("SELECT * FROM sources ORDER BY kind, name").fetchall()


@app.post("/sources", dependencies=auth, status_code=201)
def create_source(src: SourceIn) -> dict:
    with db.pool().connection() as conn:
        row = conn.execute(
            """INSERT INTO sources (kind, external_ref, name, enabled, interest_profile, config)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (kind, external_ref) DO UPDATE
                 SET name = EXCLUDED.name, enabled = EXCLUDED.enabled,
                     interest_profile = EXCLUDED.interest_profile, config = EXCLUDED.config
               RETURNING *""",
            (src.kind, src.external_ref, src.name, src.enabled, src.interest_profile, Jsonb(src.config)),
        ).fetchone()
        conn.commit()
        return row


@app.patch("/sources/{source_id}", dependencies=auth)
def update_source(source_id: int, patch: SourcePatch) -> dict:
    fields = patch.model_dump(exclude_none=True)
    if not fields:
        raise HTTPException(400, "nothing to update")
    if "config" in fields:
        fields["config"] = Jsonb(fields["config"])
    assignments = ", ".join(f"{name} = %s" for name in fields)  # names come from the model, not the client
    with db.pool().connection() as conn:
        row = conn.execute(
            f"UPDATE sources SET {assignments} WHERE id = %s RETURNING *",
            (*fields.values(), source_id),
        ).fetchone()
        conn.commit()
    if not row:
        raise HTTPException(404, "source not found")
    if row["kind"] == "classroom" and row["enabled"]:
        store.enqueue("sync_classroom", {"source_id": row["id"]}, unique=True)
    return row


@app.delete("/sources/{source_id}", dependencies=auth, status_code=204)
def delete_source(source_id: int) -> None:
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM sources WHERE id = %s", (source_id,))
        conn.commit()


@app.post("/sources/{source_id}/sync", dependencies=auth, status_code=202)
def sync_source(source_id: int, full: bool = False) -> dict:
    """Manual 'check now' (full=true: import all posts, no date limit). Chats update by themselves."""
    source = store.get_source(source_id)
    if source is None:
        raise HTTPException(404, "source not found")
    if source["kind"] != "classroom":
        return {"status": "automatic", "reason": "chat messages arrive automatically from the phone"}
    if not source["enabled"]:
        raise HTTPException(400, "turn the course on first")
    payload = {"source_id": source_id, "full": True} if full else {"source_id": source_id}
    store.enqueue("sync_classroom", payload, unique=True)
    return {"status": "queued"}


@app.post("/sources/{source_id}/reanalyze", dependencies=auth, status_code=202)
def reanalyze_source(source_id: int, hours: int = 24) -> dict:
    """Run the AI again over this source's recent items (oldest first, so replies see the
    new verdicts of the questions before them). Already-notified items don't push again."""
    source = store.get_source(source_id)
    if source is None:
        raise HTTPException(404, "source not found")
    if not source["enabled"]:
        raise HTTPException(400, "turn the source on first")
    hours = min(max(hours, 1), 24 * 30)
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT id FROM raw_items
                WHERE source_id = %s
                  AND COALESCE(published_at, collected_at) > now() - make_interval(hours => %s)
                ORDER BY COALESCE(published_at, collected_at), id""",
            (source_id, hours),
        ).fetchall()
        queued = sum(store.enqueue("analyze_item", {"raw_item_id": r["id"]}, unique=True, conn=conn) for r in rows)
        conn.commit()
    return {"status": "queued", "items": queued}


@app.post("/ingest", dependencies=auth, status_code=202)
def ingest(item: IngestIn) -> dict:
    """Receives one collected item (e.g. a Messenger notification from the phone).

    Unknown sources are registered as *disabled* with no content stored, so you can
    opt in from the app. Content from disabled sources is dropped.
    """
    with db.pool().connection() as conn:
        source = conn.execute(
            "SELECT * FROM sources WHERE kind = %s AND external_ref = %s",
            (item.source_kind, item.source_ref),
        ).fetchone()
        if source is None:
            conn.execute(
                """INSERT INTO sources (kind, external_ref, name, enabled)
                   VALUES (%s, %s, %s, FALSE) ON CONFLICT DO NOTHING""",
                (item.source_kind, item.source_ref, item.source_name or item.source_ref),
            )
            conn.commit()
            return {"status": "ignored", "reason": "new source registered as disabled"}
    if not source["enabled"]:
        return {"status": "ignored", "reason": "source disabled"}
    status, raw_id = store.store_item(
        source, external_id=item.external_id, body=item.body, author=item.author,
        published_at=item.published_at, url=item.url, metadata=item.metadata,
    )
    return {"status": status, "raw_item_id": raw_id}


@app.get("/sources/{source_id}/items", dependencies=auth)
def source_items(source_id: int, limit: int = 50, relevant_only: bool = False) -> list[dict]:
    """Raw items with latest triage, extraction, explored links and matches in other sources."""
    with db.pool().connection() as conn:
        return conn.execute(
            """SELECT r.id, r.source_id, r.external_id, r.author, r.published_at, r.collected_at,
                      r.body, r.url, r.metadata, r.notified_at,
                      t.result AS triage,
                      e.result AS extraction,
                      COALESCE((
                        SELECT json_agg(json_build_object(
                                 'url', l.url, 'depth', l.depth, 'kind', l.kind, 'status', l.status,
                                 'title', l.title, 'summary', l.summary, 'parent_url', p.url) ORDER BY l.id)
                          FROM linked_resources l
                          LEFT JOIN linked_resources p ON p.id = l.parent_id
                         WHERE l.raw_item_id = r.id), '[]'::json) AS links,
                      COALESCE((
                        SELECT json_agg(json_build_object(
                                 'item_id', o.id, 'source_id', s2.id, 'source_name', s2.name,
                                 'relation', il.relation, 'explanation', il.explanation,
                                 'direction', CASE WHEN il.item_id = r.id THEN 'newer' ELSE 'older' END,
                                 'title', (SELECT a.result->>'title' FROM analyses a
                                            WHERE a.raw_item_id = o.id AND a.stage = 'extract'
                                            ORDER BY a.created_at DESC LIMIT 1)))
                          FROM item_links il
                          JOIN raw_items o ON o.id = CASE WHEN il.item_id = r.id THEN il.other_item_id ELSE il.item_id END
                          JOIN sources s2 ON s2.id = o.source_id
                         WHERE il.item_id = r.id OR il.other_item_id = r.id), '[]'::json) AS related
                 FROM raw_items r
                 LEFT JOIN LATERAL (SELECT result, created_at FROM analyses
                                     WHERE raw_item_id = r.id AND stage = 'triage'
                                     ORDER BY created_at DESC LIMIT 1) t ON TRUE
                 -- only the extraction from the latest run (a re-check can turn an item irrelevant)
                 LEFT JOIN LATERAL (SELECT result FROM analyses
                                     WHERE raw_item_id = r.id AND stage = 'extract'
                                       AND created_at >= t.created_at
                                     ORDER BY created_at DESC LIMIT 1) e ON TRUE
                WHERE r.source_id = %s
                  AND (NOT %s OR (t.result->>'relevant')::boolean)
                ORDER BY COALESCE(r.published_at, r.collected_at) DESC
                LIMIT %s""",
            (source_id, relevant_only, min(max(limit, 1), 500)),
        ).fetchall()


# ---------- Google Classroom ----------

def _google():
    if not config.google_enabled():
        raise HTTPException(400, "Google is not configured on the server (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET)")
    from . import google_api

    return google_api


@app.get("/google/accounts", dependencies=auth)
def google_accounts() -> list[dict]:
    with db.pool().connection() as conn:
        return conn.execute(
            "SELECT id, email, status, last_polled_at, created_at FROM google_accounts ORDER BY id").fetchall()


@app.post("/google/connect", dependencies=auth)
def google_connect(body: GoogleConnectIn) -> dict:
    google_api = _google()
    try:
        return google_api.exchange_code(body.server_auth_code)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # show the real cause on the phone instead of a bare 500
        raise HTTPException(500, f"{type(exc).__name__}: {exc}") from exc


@app.delete("/google/accounts/{account_id}", dependencies=auth, status_code=204)
def google_disconnect(account_id: int) -> None:
    with db.pool().connection() as conn:
        conn.execute(
            "UPDATE sources SET enabled = FALSE WHERE kind = 'classroom' AND (config->>'account_id')::bigint = %s",
            (account_id,),
        )
        conn.execute("DELETE FROM google_accounts WHERE id = %s", (account_id,))
        conn.commit()


@app.get("/google/courses", dependencies=auth)
def google_courses() -> list[dict]:
    google_api = _google()
    try:
        return google_api.list_courses()
    except google_api.GoogleAuthError as exc:
        raise HTTPException(401, str(exc)) from exc
    except Exception as exc:  # surface Google errors (e.g. blocked by the university admin) to the app
        raise HTTPException(502, f"Google Classroom error: {exc}") from exc


@app.post("/classroom/courses", dependencies=auth, status_code=201)
def add_course(course: CourseIn) -> dict:
    """Opt a Classroom course in: creates an enabled source and fetches it right away."""
    _google()
    with db.pool().connection() as conn:
        row = conn.execute(
            """INSERT INTO sources (kind, external_ref, name, enabled, interest_profile, config)
               VALUES ('classroom', %s, %s, TRUE, %s, %s)
               ON CONFLICT (kind, external_ref) DO UPDATE SET enabled = TRUE, name = EXCLUDED.name,
                    config = EXCLUDED.config
               RETURNING *""",
            (course.course_id, course.name, course.interest_profile, Jsonb({"account_id": course.account_id})),
        ).fetchone()
        conn.commit()
    store.enqueue("sync_classroom", {"source_id": row["id"]}, unique=True)
    return row
