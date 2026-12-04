"""HTTP API used by the Android app (reached over Tailscale)."""

from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import config, db, store, usage, users, worker


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_schema()
    yield


app = FastAPI(title="Aggregator API", version="0.2", lifespan=lifespan)


def current_user(x_api_key: str = Header(default="")) -> dict:
    """Each person's token identifies them; everything below only sees that person's data."""
    user = users.authenticate(x_api_key)
    if user is None:
        raise HTTPException(status_code=401, detail="invalid API key")
    return user


User = Annotated[dict, Depends(current_user)]
auth = [Depends(current_user)]


def admin_user(user: User) -> dict:
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail="only the server owner can manage people")
    return user


Admin = Annotated[dict, Depends(admin_user)]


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


@app.get("/me")
def me(user: User) -> dict:
    """Who this token belongs to, and their weekly AI share."""
    return {"name": user["name"], "is_admin": user["is_admin"], "week": usage.user_week(user)}


# ---------- people (owner only) ----------

class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    cap_percent: float | None = Field(default=users.DEFAULT_CAP_PERCENT, ge=0, le=100)


class PersonPatch(BaseModel):
    cap_percent: float | None = Field(default=None, ge=0, le=100)  # null = no cap


def _person(person_id: int) -> dict:
    person = users.get_by_id(person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="no such person")
    return person


def _user_call(fn, *args):
    try:
        return fn(*args)
    except users.UserError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/people")
def list_people(_: Admin) -> list[dict]:
    return users.people()


@app.post("/people", status_code=201)
def invite_person(_: Admin, body: PersonIn) -> dict:
    """Adds a person and returns their token (only now): the app puts it in an invite link."""
    person, token = _user_call(users.create, body.name, body.cap_percent)
    return {"id": person["id"], "name": person["name"], "token": token}


@app.patch("/people/{person_id}")
def update_person(_: Admin, person_id: int, body: PersonPatch) -> dict:
    person = _person(person_id)
    if "cap_percent" in body.model_fields_set:
        _user_call(users.set_cap, person, body.cap_percent)
    return next(p for p in users.people() if p["id"] == person_id)


@app.post("/people/{person_id}/token")
def renew_token(_: Admin, person_id: int) -> dict:
    """A new invite for someone: their old token (and any phone using it) stops working."""
    person = _person(person_id)
    return {"id": person["id"], "name": person["name"], "token": _user_call(users.new_token, person)}


@app.delete("/people/{person_id}", status_code=204)
def remove_person(_: Admin, person_id: int) -> None:
    _user_call(users.remove, _person(person_id))


_JOIN_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer"><title>Aggregator invite</title>
<style>
 body { font-family: system-ui, sans-serif; max-width: 30rem; margin: 2rem auto; padding: 0 1rem; line-height: 1.45; }
 a.button, button { display: block; width: 100%; box-sizing: border-box; text-align: center; padding: .9rem;
   margin: .6rem 0; border-radius: .6rem; font-size: 1.05rem; text-decoration: none; border: 0; }
 a.button { background: #3558d4; color: #fff; } button { background: #e4e7f2; color: #111; }
 .ok { color: #11743b; } .bad { color: #b00020; } small { color: #555; }
</style></head><body>
<h2>Aggregator invite</h2>
<p class="ok">&#10003; Tailscale is working: this page came from the server.</p>
<div id="invite">
 <p id="who">Your invite is ready.</p>
 <a class="button" id="open" href="#">Open in the Aggregator app</a>
 <button id="copy" type="button">Copy invite</button>
 <p><small>Install the Aggregator app first. If the button doesn't open it, tap <b>Copy invite</b>,
 then in the app go to <b>Settings &rarr; Server &rarr; Paste invite</b>.</small></p>
</div>
<p id="error" class="bad" hidden>This invite link is incomplete. Ask for a new one.</p>
<script>
 window.onhashchange = () => location.reload();
 const p = new URLSearchParams(location.hash.slice(1));
 const token = p.get("t") || "", name = p.get("n") || "";
 if (!/^[0-9a-f]{64}$/.test(token)) {
   document.getElementById("invite").hidden = true; document.getElementById("error").hidden = false;
 } else {
   if (name) document.getElementById("who").textContent = "Invite for " + name + ".";
   const q = "server=" + encodeURIComponent(location.origin) + "&token=" + token + "&name=" + encodeURIComponent(name);
   document.getElementById("open").href =
     "intent://join?" + q + "#Intent;scheme=aggregator;package=app.aggregator.listener;end";
   document.getElementById("copy").onclick = () => {
     const t = document.createElement("textarea"); t.value = location.href; document.body.appendChild(t);
     t.select(); document.execCommand("copy"); t.remove();
     document.getElementById("copy").textContent = "Copied. Now open the app: Settings → Paste invite";
   };
 }
</script></body></html>"""


@app.get("/join", response_class=HTMLResponse, include_in_schema=False)
def join_page() -> HTMLResponse:
    """Opened from an invite link on the new person's phone. The token is in the #fragment, which
    the browser never sends to the server; the page hands it to the app."""
    return HTMLResponse(_JOIN_PAGE, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@app.get("/jobs/stats")
def job_stats(user: User) -> list[dict]:
    with db.pool().connection() as conn:
        return conn.execute("SELECT status, count(*) AS n FROM jobs WHERE user_id = %s GROUP BY status",
                            (user["id"],)).fetchall()


# ---------- settings ----------

_LIMITS = {
    "max_link_depth": (0, 3),
    "max_links_per_item": (0, 10),
    "classroom_poll_minutes": (5, 1440),
    "gmail_poll_seconds": (60, 3600),
    "classroom_backfill_days": (7, 730),
    "website_poll_hours": (1, 48),
    "website_backfill_days": (0, 730),
}


@app.get("/usage")
def get_usage(user: User, days: int = 7) -> dict:
    """Your AI use over the last N days (tokens, API-equivalent $), by source, purpose and day,
    plus this week's share. The owner also sees everyone's week."""
    result = usage.summary(min(max(days, 1), 90), user["id"])
    result["week"] = usage.user_week(user)
    if user["is_admin"]:
        result["users"] = usage.all_users_week()
    return result


@app.get("/settings")
def get_settings(user: User) -> dict:
    return store.get_settings(user["id"])


@app.put("/settings")
def put_settings(user: User, changes: dict[str, Any]) -> dict:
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
    return store.update_settings(user["id"], clean)


# ---------- devices (push notifications) ----------

@app.post("/devices", status_code=204)
def register_device(user: User, device: DeviceIn) -> None:
    with db.pool().connection() as conn:  # a phone that switched accounts now belongs to the new one
        conn.execute(
            """INSERT INTO devices (token, user_id) VALUES (%s, %s)
               ON CONFLICT (token) DO UPDATE SET last_seen_at = now(), user_id = EXCLUDED.user_id""",
            (device.token, user["id"]),
        )
        conn.commit()


@app.post("/devices/test")
def test_push(user: User) -> dict:
    if not config.fcm_enabled():
        raise HTTPException(400, "Push notifications are not configured on the server")
    from . import fcm

    sent = fcm.send_to_user(user["id"], "Test notification", "Push notifications work.", {"source_id": "", "item_id": ""})
    return {"delivered": sent}


# ---------- sources ----------

def _own_source(source_id: int, user: dict) -> dict:
    source = store.get_source(source_id, user["id"])
    if source is None:
        raise HTTPException(404, "source not found")
    return source


@app.get("/sources")
def list_sources(user: User) -> list[dict]:
    with db.pool().connection() as conn:
        return conn.execute("SELECT * FROM sources WHERE user_id = %s ORDER BY kind, name", (user["id"],)).fetchall()


@app.post("/sources", status_code=201)
def create_source(user: User, src: SourceIn) -> dict:
    with db.pool().connection() as conn:
        row = conn.execute(
            """INSERT INTO sources (user_id, kind, external_ref, name, enabled, interest_profile, config)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (user_id, kind, external_ref) DO UPDATE
                 SET name = EXCLUDED.name, enabled = EXCLUDED.enabled,
                     interest_profile = EXCLUDED.interest_profile, config = EXCLUDED.config
               RETURNING *""",
            (user["id"], src.kind, src.external_ref, src.name, src.enabled, src.interest_profile, Jsonb(src.config)),
        ).fetchone()
        conn.commit()
        return row


@app.patch("/sources/{source_id}")
def update_source(user: User, source_id: int, patch: SourcePatch) -> dict:
    fields = patch.model_dump(exclude_none=True)
    if not fields:
        raise HTTPException(400, "nothing to update")
    if "config" in fields:
        fields["config"] = Jsonb(fields["config"])
    assignments = ", ".join(f"{name} = %s" for name in fields)  # names come from the model, not the client
    with db.pool().connection() as conn:
        row = conn.execute(
            f"UPDATE sources SET {assignments} WHERE id = %s AND user_id = %s RETURNING *",
            (*fields.values(), source_id, user["id"]),
        ).fetchone()
        conn.commit()
    if not row:
        raise HTTPException(404, "source not found")
    if row["kind"] == "classroom" and row["enabled"]:
        store.enqueue("sync_classroom", {"source_id": row["id"]}, unique=True)
    return row


@app.delete("/sources/{source_id}", status_code=204)
def delete_source(user: User, source_id: int) -> None:
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM sources WHERE id = %s AND user_id = %s", (source_id, user["id"]))
        conn.commit()


@app.post("/sources/{source_id}/sync", status_code=202)
def sync_source(user: User, source_id: int, full: bool = False) -> dict:
    """Manual 'check now' (full=true: import all posts, no date limit). Chats update by themselves."""
    source = _own_source(source_id, user)
    if source["kind"] not in ("classroom", "website"):
        return {"status": "automatic", "reason": "chat messages arrive automatically from the phone"}
    if not source["enabled"]:
        raise HTTPException(400, "turn the source on first")
    if source["kind"] == "website" and source["config"].get("mode") == "phone":
        return {"status": "phone", "reason": "this site blocks automated visitors: check it from the phone"}
    payload = {"source_id": source_id, "full": True} if full else {"source_id": source_id}
    store.enqueue("sync_classroom" if source["kind"] == "classroom" else "sync_website", payload, unique=True)
    return {"status": "queued"}


# ---------- websites ----------

class WebsiteIn(BaseModel):
    url: str = Field(min_length=3, max_length=2000)
    name: str | None = None
    interest_profile: str = ""


class CaptureListIn(BaseModel):
    url: str
    html: str = Field(max_length=10_000_000)


class CapturePageIn(BaseModel):
    post: dict[str, Any]
    html: str = Field(max_length=10_000_000)


@app.post("/websites", status_code=201)
def add_website(user: User, body: WebsiteIn) -> dict:
    """Watch a website's news. Checks whether the server may read it, or whether the phone must."""
    from . import websites

    try:
        url = websites.normalize_url(body.url)
        websites.links.check_public(url)
        adapter, mode, note = websites.probe(url)
    except (ValueError, websites.links.UnsafeUrl) as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"could not open the site: {exc}") from exc
    ref = adapter.name if adapter.name != "website" else url
    config_ = {"start_url": url, "mode": mode, "capture_url": adapter.capture_url, "adapter": adapter.name}
    with db.pool().connection() as conn:
        row = conn.execute(
            """INSERT INTO sources (user_id, kind, external_ref, name, enabled, interest_profile, config)
               VALUES (%s, 'website', %s, %s, TRUE, %s, %s)
               ON CONFLICT (user_id, kind, external_ref)
                 DO UPDATE SET enabled = TRUE, config = sources.config || EXCLUDED.config
               RETURNING *""",
            (user["id"], ref, body.name or adapter.display_name(), body.interest_profile, Jsonb(config_)),
        ).fetchone()
        conn.commit()
    if mode == "server":
        store.enqueue("sync_website", {"source_id": row["id"]}, unique=True)
        store.set_source_status(row["id"], "first check queued")
    else:
        store.set_source_status(row["id"], f"tap Check to read it from the phone ({note})")
    return {**store.get_source(row["id"]), "note": note}


def _website_source(source_id: int, user: dict) -> dict:
    source = store.get_source(source_id, user["id"])
    if source is None or source["kind"] != "website":
        raise HTTPException(404, "website source not found")
    if not source["enabled"]:
        raise HTTPException(400, "turn the source on first")
    return source


@app.post("/sources/{source_id}/capture/list")
def capture_list(user: User, source_id: int, body: CaptureListIn) -> dict:
    """The phone sends the news page it has open; the server answers which posts to open next."""
    from . import websites

    source = _website_source(source_id, user)
    adapter = websites.adapter_for_source(source)
    if websites.looks_like_challenge(403, body.html):
        return {"ready": False, "fetch": [], "reason": "the page is still showing the site's check"}
    posts = adapter.parse_list(body.html, body.url)
    if not posts:
        return {"ready": False, "fetch": [], "reason": "no posts found on this page yet"}
    backfill = not source["config"].get("synced_once")
    try:
        to_read, skipped = worker.select_posts(source, posts, backfill, allow_ai=True)
    except worker.ClaudeRateLimited:
        to_read, skipped = worker.select_posts(source, posts, backfill, allow_ai=False)
    store.update_source_config(source_id, {"synced_once": True})
    store.set_source_status(source_id, f"checked from the phone: {len(posts)} posts listed, {len(to_read)} to read"
                            + (f", {skipped} older skipped by headline" if skipped else ""))
    return {"ready": True, "listed": len(posts), "skipped": skipped,
            "fetch": [{**p.as_dict(), "backfill": backfill} for p in to_read]}


@app.post("/sources/{source_id}/capture/page")
def capture_page(user: User, source_id: int, body: CapturePageIn) -> dict:
    """One post page the phone opened, as HTML. Stored and queued for the AI."""
    from . import websites

    source = _website_source(source_id, user)
    adapter = websites.adapter_for_source(source)
    p = body.post
    if not p.get("external_id") or not p.get("url"):
        raise HTTPException(400, "post needs external_id and url")
    if websites.looks_like_challenge(403, body.html):
        return {"status": "blocked"}
    published = None
    if p.get("published_at"):
        try:
            published = datetime.fromisoformat(p["published_at"])
        except ValueError:
            pass
    post = websites.Post(str(p["external_id"]), str(p["url"]), str(p.get("title") or ""), published)
    status = worker.store_post(source, adapter, post, body.html, bool(p.get("backfill")))
    return {"status": status}


@app.post("/sources/{source_id}/reanalyze", status_code=202)
def reanalyze_source(user: User, source_id: int, hours: int = 24) -> dict:
    """Run the AI again over this source's recent items (oldest first, so replies see the
    new verdicts of the questions before them). Already-notified items don't push again."""
    source = _own_source(source_id, user)
    if not source["enabled"]:
        raise HTTPException(400, "turn the source on first")
    hours = min(max(hours, 1), 24 * 30)
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT id FROM raw_items
                WHERE source_id = %s AND deleted_at IS NULL
                  AND COALESCE(published_at, collected_at) > now() - make_interval(hours => %s)
                ORDER BY COALESCE(published_at, collected_at), id""",
            (source_id, hours),
        ).fetchall()
        queued = sum(store.enqueue("analyze_item", {"raw_item_id": r["id"]}, unique=True, conn=conn) for r in rows)
        conn.commit()
    return {"status": "queued", "items": queued}


@app.post("/ingest", status_code=202)
def ingest(user: User, item: IngestIn) -> dict:
    """Receives one collected item (e.g. a Messenger notification from the phone).

    Unknown sources are registered as *disabled* with no content stored, so you can
    opt in from the app. Content from disabled sources is dropped.
    """
    with db.pool().connection() as conn:
        source = conn.execute(
            "SELECT * FROM sources WHERE user_id = %s AND kind = %s AND external_ref = %s",
            (user["id"], item.source_kind, item.source_ref),
        ).fetchone()
        if source is None:
            conn.execute(
                """INSERT INTO sources (user_id, kind, external_ref, name, enabled)
                   VALUES (%s, %s, %s, %s, FALSE) ON CONFLICT DO NOTHING""",
                (user["id"], item.source_kind, item.source_ref, item.source_name or item.source_ref),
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


@app.get("/sources/{source_id}/items")
def source_items(user: User, source_id: int, limit: int = 50, relevant_only: bool = False,
                 q: str | None = None) -> list[dict]:
    """Raw items with latest triage, extraction, explored links and matches in other sources.

    q searches the items (every word must appear, "quoted phrases" stay together). In the summary
    view (relevant_only) it looks in the summary, the original message and explored pages, and
    returns snippets for matches the card doesn't show; in the raw view, in the messages."""
    from . import search

    _own_source(source_id, user)
    words = search.terms(q)
    if relevant_only:
        haystack = """concat_ws(' ', r.author, r.body, e.result->>'title', e.result->>'summary',
                                e.result->>'posted_by', e.result->>'deadline', (e.result->'key_points')::text,
                                (SELECT string_agg(concat_ws(' ', l.title, l.summary->>'summary',
                                                            (l.summary->'key_points')::text, l.content), ' ')
                                   FROM linked_resources l WHERE l.raw_item_id = r.id))"""
    else:
        haystack = "concat_ws(' ', r.author, r.body)"
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT r.id, r.source_id, r.external_id, r.author, r.published_at, r.collected_at,
                      r.body, r.url, r.metadata, r.notified_at,
                      t.result AS triage,
                      e.result AS extraction,
                      COALESCE((
                        SELECT json_agg(json_build_object(
                                 'url', l.url, 'depth', l.depth, 'kind', l.kind, 'status', l.status,
                                 'title', l.title, 'summary', l.summary, 'parent_url', p.url,
                                 'content', CASE WHEN %(search)s THEN l.content END) ORDER BY l.id)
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
                          JOIN sources s2 ON s2.id = o.source_id AND s2.user_id = %(user)s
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
                WHERE r.source_id = %(source)s AND r.deleted_at IS NULL
                  AND (NOT %(relevant)s OR (t.result->>'relevant')::boolean)
                  AND (NOT %(search)s OR """ + haystack + """ ILIKE ALL(%(patterns)s::text[]))
                ORDER BY COALESCE(r.published_at, r.collected_at) DESC
                LIMIT %(limit)s""",
            {"user": user["id"], "source": source_id, "relevant": relevant_only, "search": bool(words),
             "patterns": search.like_patterns(words), "limit": min(max(limit, 1), 500)},
        ).fetchall()
    return [search.add_snippets(row, words, relevant_only) for row in rows]


# ---------- deleting items ----------

class ItemIds(BaseModel):
    ids: list[int] = Field(max_length=100_000)


@app.post("/items/delete")
def delete_items(user: User, body: ItemIds) -> dict:
    """Delete items (and their summaries, explored links, matches). Undo with /items/restore
    within about a minute; after that they are gone and won't be collected again."""
    return {"ids": store.delete_items(user["id"], body.ids), "undo_seconds": store.DELETE_GRACE_SECONDS}


@app.post("/items/restore")
def restore_items(user: User, body: ItemIds) -> dict:
    return {"restored": store.restore_items(user["id"], body.ids)}


@app.post("/items/clear")
def clear_items(user: User, source_id: int | None = None) -> dict:
    """Delete every item of one source (?source_id=) or of all your sources. Sources and settings stay."""
    if source_id is not None:
        _own_source(source_id, user)
    return {"ids": store.clear_items(user["id"], source_id), "undo_seconds": store.DELETE_GRACE_SECONDS}


# ---------- Google Classroom ----------

def _google():
    if not config.google_enabled():
        raise HTTPException(400, "Google is not configured on the server (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET)")
    from . import google_api

    return google_api


@app.get("/google/accounts")
def google_accounts(user: User) -> list[dict]:
    with db.pool().connection() as conn:
        return conn.execute(
            """SELECT id, email, status, last_polled_at, created_at FROM google_accounts
                WHERE user_id = %s ORDER BY id""", (user["id"],)).fetchall()


@app.post("/google/connect")
def google_connect(user: User, body: GoogleConnectIn) -> dict:
    google_api = _google()
    try:
        return google_api.exchange_code(body.server_auth_code, user["id"])
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # show the real cause on the phone instead of a bare 500
        raise HTTPException(500, f"{type(exc).__name__}: {exc}") from exc


@app.delete("/google/accounts/{account_id}", status_code=204)
def google_disconnect(user: User, account_id: int) -> None:
    with db.pool().connection() as conn:
        conn.execute(
            """UPDATE sources SET enabled = FALSE
                WHERE kind = 'classroom' AND user_id = %s AND (config->>'account_id')::bigint = %s""",
            (user["id"], account_id),
        )
        conn.execute("DELETE FROM google_accounts WHERE id = %s AND user_id = %s", (account_id, user["id"]))
        conn.commit()


@app.get("/google/courses")
def google_courses(user: User) -> list[dict]:
    google_api = _google()
    try:
        return google_api.list_courses(user["id"])
    except google_api.GoogleAuthError as exc:
        raise HTTPException(401, str(exc)) from exc
    except Exception as exc:  # surface Google errors (e.g. blocked by the university admin) to the app
        raise HTTPException(502, f"Google Classroom error: {exc}") from exc


@app.post("/classroom/courses", status_code=201)
def add_course(user: User, course: CourseIn) -> dict:
    """Opt a Classroom course in: creates an enabled source and fetches it right away."""
    _google()
    with db.pool().connection() as conn:
        if not conn.execute("SELECT 1 FROM google_accounts WHERE id = %s AND user_id = %s",
                            (course.account_id, user["id"])).fetchone():
            raise HTTPException(404, "Google account not found")
        row = conn.execute(
            """INSERT INTO sources (user_id, kind, external_ref, name, enabled, interest_profile, config)
               VALUES (%s, 'classroom', %s, %s, TRUE, %s, %s)
               ON CONFLICT (user_id, kind, external_ref) DO UPDATE SET enabled = TRUE, name = EXCLUDED.name,
                    config = EXCLUDED.config
               RETURNING *""",
            (user["id"], course.course_id, course.name, course.interest_profile,
             Jsonb({"account_id": course.account_id})),
        ).fetchone()
        conn.commit()
    store.enqueue("sync_classroom", {"source_id": row["id"]}, unique=True)
    return row
