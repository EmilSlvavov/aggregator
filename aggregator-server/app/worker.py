"""Background worker with two lanes.

AI lane (AI_PARALLEL Claude calls at once, default 2, via your Pro subscription): analyse
items, explore links, match facts across sources, send push notifications. Messages from the same
chat are still analysed one after another, so a reply is judged with the earlier verdicts.
I/O lane (fast, no AI): Classroom syncs, Gmail trigger checks, and the scheduler that queues them.

When the subscription's usage limit is hit, all AI work pauses and resumes after the window resets.
Several people can share the server: free AI slots go to them in turn, and a person whose
weekly AI share (users.weekly_cap_percent) is used up waits until the week resets.
"""

import itertools
import logging
import os
import signal
import threading
import time
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from . import analysis, config, db, links, store, usage
from .claude_runner import ClaudeRateLimited

log = logging.getLogger("worker")

TRIAGE_MODEL = os.environ.get("TRIAGE_MODEL", "haiku")
EXTRACT_MODEL = os.environ.get("EXTRACT_MODEL", "sonnet")
RELEVANCE_THRESHOLD = float(os.environ.get("RELEVANCE_THRESHOLD", "0.5"))
MATCH_MIN_SIMILARITY = float(os.environ.get("MATCH_MIN_SIMILARITY", "0.6"))
RATE_LIMIT_PAUSE_MIN = int(os.environ.get("RATE_LIMIT_PAUSE_MINUTES", "30"))
AI_PARALLEL = max(1, min(8, int(os.environ.get("AI_PARALLEL", "2"))))  # Claude calls running at once
MAX_ATTEMPTS = 5
IDLE_SLEEP_SECONDS = 3
SCHEDULER_INTERVAL = 30
MAX_RESOURCES_PER_ITEM_FACTOR = 3  # at most 3 x "links per item" pages/files explored per item

AI_KINDS = ["analyze_item", "explore_link"]
IO_KINDS = ["sync_classroom", "poll_gmail", "sync_website"]

TITLE_FILTER_MIN = 12          # pre-filter older posts by headline when there are more than this
MAX_BACKFILL_READ = 25         # older posts read in full on a site's first import
MAX_NEW_PER_SYNC = 20
BACKLOG_AGE_DAYS = 3           # items older than this are "backlog": grouped into one summary push
FRESH_QUIET_SECONDS = 60       # send fresh pushes once nothing new arrived for a minute ...
FRESH_MAX_WAIT_SECONDS = 600   # ... or at the latest after 10 minutes
BACKLOG_QUIET_SECONDS = 600    # imports: one summary once the import has been quiet for 10 minutes
BACKLOG_MAX_WAIT_SECONDS = 7200
MAX_SINGLE_PUSHES = 3          # more fresh items than this at once -> one summary push

_stop = threading.Event()


class PermanentError(RuntimeError):
    """Retrying won't help (e.g. Google access revoked)."""


# ---------- queue ----------

_last_served: dict[int, int] = {}  # AI lane: user -> sequence number of their last job taken
_serve_seq = itertools.count()
_ai_claim_lock = threading.Lock()   # AI slots pick their next job one at a time (turns, same-chat rule)
_ai_paused_until = 0.0              # time.time() until which no AI job starts (subscription limit hit)

# A message isn't analysed while another message from the same source is being analysed.
_SAME_SOURCE_BUSY = """
    AND NOT (j.kind = 'analyze_item' AND EXISTS (
        SELECT 1 FROM jobs r JOIN raw_items ri ON ri.id = (r.payload->>'raw_item_id')::bigint
         WHERE r.status = 'running' AND r.kind = 'analyze_item'
           AND ri.source_id = (SELECT source_id FROM raw_items WHERE id = (j.payload->>'raw_item_id')::bigint)))"""


def claim_job(kinds: list[str]) -> dict | None:
    """Next ready job. For AI work: users take turns (the one served longest ago goes first),
    users whose weekly AI share is used up are skipped until the week resets, and messages
    from one chat are analysed in order, one at a time."""
    ai = bool(set(kinds) & set(AI_KINDS))
    if not ai:
        return _claim(kinds, [], [], "")
    if time.time() < _ai_paused_until:
        return None
    with _ai_claim_lock:
        turn = sorted(_last_served, key=_last_served.get)
        job = _claim(kinds, usage.blocked_users(), turn, _SAME_SOURCE_BUSY)
        if job is not None and job["user_id"] is not None:
            _last_served[job["user_id"]] = next(_serve_seq)
    return job


def _claim(kinds: list[str], skip: list[int], turn: list[int], extra: str) -> dict | None:
    with db.pool().connection() as conn:
        job = conn.execute(
            """UPDATE jobs SET status = 'running', updated_at = now()
                WHERE id = (SELECT j.id FROM jobs j
                             WHERE j.status = 'queued' AND j.run_after <= now() AND j.kind = ANY(%(kinds)s)
                               AND (j.user_id IS NULL OR NOT j.user_id = ANY(%(skip)s::bigint[]))""" + extra + """
                             ORDER BY array_position(%(turn)s::bigint[], j.user_id) NULLS FIRST, j.id
                             FOR UPDATE SKIP LOCKED
                             LIMIT 1)
            RETURNING *""",
            {"kinds": kinds, "skip": skip, "turn": turn},
        ).fetchone()
        conn.commit()
    return job


def finish(job_id: int, status: str, error: str | None = None, *, delay_min: int = 0, attempt: bool = False) -> None:
    with db.pool().connection() as conn:
        conn.execute(
            """UPDATE jobs SET status = %s, last_error = %s, updated_at = now(),
                              attempts = attempts + %s,
                              run_after = now() + make_interval(mins => %s)
                WHERE id = %s""",
            (status, error, 1 if attempt else 0, delay_min, job_id),
        )
        conn.commit()


def store_analysis(item_id: int, stage: str, model: str, result: dict) -> None:
    with db.pool().connection() as conn:
        conn.execute(
            "INSERT INTO analyses (raw_item_id, stage, model, prompt_version, result) VALUES (%s, %s, %s, %s, %s)",
            (item_id, stage, model, analysis.PROMPT_VERSION, Jsonb(result)),
        )
        conn.commit()


def latest_facts(item_id: int) -> dict | None:
    with db.pool().connection() as conn:
        row = conn.execute(
            "SELECT result FROM analyses WHERE raw_item_id = %s AND stage = 'extract' ORDER BY created_at DESC LIMIT 1",
            (item_id,),
        ).fetchone()
    return row["result"] if row else None


def load_item(item_id: int) -> tuple[dict | None, dict | None]:
    with db.pool().connection() as conn:
        item = conn.execute("SELECT * FROM raw_items WHERE id = %s AND deleted_at IS NULL", (item_id,)).fetchone()
        source = conn.execute("SELECT * FROM sources WHERE id = %s", (item["source_id"],)).fetchone() if item else None
    return item, source


# ---------- AI lane ----------

CONTEXT_MESSAGES = int(os.environ.get("CHAT_CONTEXT_MESSAGES", "12"))
CONTEXT_HOURS = int(os.environ.get("CHAT_CONTEXT_HOURS", "12"))


def conversation_context(item: dict, source: dict) -> list[dict]:
    """The chat messages just before this one (oldest first), with their latest verdicts, so a
    short reply can be judged as the answer to an earlier question."""
    if source["kind"] == "classroom":
        return []
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT r.author, COALESCE(r.published_at, r.collected_at) AS at, left(r.body, 600) AS body,
                      (t.result->>'relevant')::boolean AS relevant, e.result->>'title' AS title
                 FROM raw_items r
                 LEFT JOIN LATERAL (SELECT result, created_at FROM analyses
                                     WHERE raw_item_id = r.id AND stage = 'triage'
                                     ORDER BY created_at DESC LIMIT 1) t ON TRUE
                 LEFT JOIN LATERAL (SELECT result FROM analyses
                                     WHERE raw_item_id = r.id AND stage = 'extract' AND created_at >= t.created_at
                                     ORDER BY created_at DESC LIMIT 1) e ON TRUE
                WHERE r.source_id = %(source)s AND r.id <> %(id)s AND r.deleted_at IS NULL
                  AND (COALESCE(r.published_at, r.collected_at), r.id) < (%(at)s, %(id)s)
                  AND COALESCE(r.published_at, r.collected_at) > %(at)s - make_interval(hours => %(hours)s)
                ORDER BY COALESCE(r.published_at, r.collected_at) DESC, r.id DESC
                LIMIT %(n)s""",
            {"source": source["id"], "id": item["id"], "at": item["published_at"] or item["collected_at"],
             "hours": CONTEXT_HOURS, "n": CONTEXT_MESSAGES},
        ).fetchall()
    return list(reversed(rows))


def analyze_item(raw_item_id: int) -> None:
    item, source = load_item(raw_item_id)
    if item is None or source is None or not source["enabled"]:
        return
    usage.set_context(user_id=source["user_id"], source_id=source["id"], raw_item_id=item["id"])
    settings = store.get_settings(source["user_id"])
    if (item.get("metadata") or {}).get("classroom_type") == "grade":
        analyze_grade(item, source, settings)
        return
    context = conversation_context(item, source)

    verdict = analysis.triage(source, item, TRIAGE_MODEL, context)
    store_analysis(raw_item_id, "triage", TRIAGE_MODEL, verdict)
    log.info("item %s triage: relevant=%s (%s) %s", raw_item_id, verdict["relevant"],
             verdict["confidence"], verdict["category"])

    if verdict["relevant"] and verdict["confidence"] >= RELEVANCE_THRESHOLD:
        facts = analysis.extract(source, item, EXTRACT_MODEL, context)
        store_analysis(raw_item_id, "extract", EXTRACT_MODEL, facts)
        log.info("item %s extracted: %s", raw_item_id, facts["title"])

        relations = []
        if settings["matching"]:
            try:
                relations = match_item(item, source, facts)
            except ClaudeRateLimited:
                raise
            except Exception:  # matching is a bonus; never lose the item over it
                log.exception("matching failed for item %s", raw_item_id)

        if settings["notifications"] and item["notified_at"] is None:  # a re-check never pushes twice
            try:
                notify(item, source, facts, relations)
            except Exception:
                log.exception("push notification failed for item %s", raw_item_id)

        if settings["link_exploration"] and settings["max_link_depth"] >= 1:
            queue_links(item, facts, settings)

    if source["kind"] not in ("classroom", "website"):  # those keep their sync summary as status
        store.set_source_status(source["id"], "ok")


def analyze_grade(item: dict, source: dict, settings: dict) -> None:
    """Grades are structured already: no AI call, always relevant, always worth a push."""
    from . import google_api

    store_analysis(item["id"], "triage", "rule", {"relevant": True, "category": "assignment", "confidence": 1.0,
                                                   "reason": "Your work was graded or returned."})
    facts = google_api.grade_facts(source, item)
    store_analysis(item["id"], "extract", "rule", facts)
    if settings["notifications"] and item["notified_at"] is None:
        try:
            notify(item, source, facts, [])
        except Exception:
            log.exception("push notification failed for item %s", item["id"])


def queue_links(item: dict, facts: dict, settings: dict) -> None:
    urls = [link["url"] for link in facts.get("links", [])]
    urls += (item.get("metadata") or {}).get("links", [])
    urls += links.find_urls(item["body"])
    unique = list(dict.fromkeys(u.strip() for u in urls if u and u.startswith(("http://", "https://"))))
    with db.pool().connection() as conn:
        for url in unique[: int(settings["max_links_per_item"])]:
            row = conn.execute(
                """INSERT INTO linked_resources (raw_item_id, url, depth) VALUES (%s, %s, 1)
                   ON CONFLICT (raw_item_id, url) DO NOTHING RETURNING id""",
                (item["id"], url),
            ).fetchone()
            if row:
                store.enqueue("explore_link", {"resource_id": row["id"]}, conn=conn)
        conn.commit()


def explore_link(resource_id: int) -> None:
    with db.pool().connection() as conn:
        res = conn.execute("SELECT * FROM linked_resources WHERE id = %s", (resource_id,)).fetchone()
    if res is None:
        return
    item, source = load_item(res["raw_item_id"])
    if item is None or source is None or not source["enabled"]:
        return
    usage.set_context(user_id=source["user_id"], source_id=source["id"], raw_item_id=item["id"])
    settings = store.get_settings(source["user_id"])
    fetched = links.fetch(res["url"], settings["allowed_domains"])
    if fetched.status != "ok" or not fetched.content.strip():
        with db.pool().connection() as conn:
            conn.execute(
                "UPDATE linked_resources SET kind = %s, status = %s, title = %s, fetched_at = now() WHERE id = %s",
                (fetched.kind, fetched.status if fetched.status != "ok" else "empty page", fetched.title, resource_id),
            )
            conn.commit()
        log.info("link %s not explored: %s", res["url"], fetched.status)
        return

    summary = analysis.explore_link(source, item, latest_facts(item["id"]), res["url"], fetched.title,
                                    fetched.content, EXTRACT_MODEL)
    with db.pool().connection() as conn:
        conn.execute(
            """UPDATE linked_resources SET kind = %s, status = 'ok', title = %s, content = %s,
                      summary = %s, fetched_at = now() WHERE id = %s""",
            (fetched.kind, summary.get("title") or fetched.title, fetched.content, Jsonb(summary), resource_id),
        )
        if summary["relevant"]:
            max_depth = int(settings["max_link_depth"])
            per_item_cap = MAX_RESOURCES_PER_ITEM_FACTOR * int(settings["max_links_per_item"])
            existing = conn.execute(
                "SELECT count(*) AS n FROM linked_resources WHERE raw_item_id = %s", (item["id"],)
            ).fetchone()["n"]
            for follow in summary.get("follow_links", [])[: int(settings["max_links_per_item"])]:
                url = follow.get("url", "").strip()
                if not url.startswith(("http://", "https://")) or existing >= per_item_cap:
                    continue
                # Opening a file or folder of the same GitHub repo stays at the same depth:
                # it's the same resource, not a new hop away from the original post.
                depth = res["depth"] if links.same_repo(url, res["url"]) else res["depth"] + 1
                if depth > max_depth:
                    continue
                row = conn.execute(
                    """INSERT INTO linked_resources (raw_item_id, parent_id, url, depth) VALUES (%s, %s, %s, %s)
                       ON CONFLICT (raw_item_id, url) DO NOTHING RETURNING id""",
                    (item["id"], resource_id, url, depth),
                ).fetchone()
                if row:
                    existing += 1
                    store.enqueue("explore_link", {"resource_id": row["id"]}, conn=conn)
        conn.commit()
    log.info("link %s explored (relevant=%s)", res["url"], summary["relevant"])


def match_item(item: dict, source: dict, facts: dict) -> list[dict]:
    """Embed the new fact, find similar recent facts in the same person's sources, confirm with the AI."""
    from . import embeddings

    text = " ".join(filter(None, [facts.get("title"), facts.get("summary"), facts.get("deadline"),
                                  " ".join(facts.get("key_points", []))]))
    vector = embeddings.to_pgvector(embeddings.embed(text))
    with db.pool().connection() as conn:
        conn.execute(
            """INSERT INTO item_embeddings (raw_item_id, embedding) VALUES (%s, %s::vector)
               ON CONFLICT (raw_item_id) DO UPDATE SET embedding = EXCLUDED.embedding""",
            (item["id"], vector),
        )
        conn.commit()  # visible to items analysed at the same time, so one of a pair finds the other
        candidates = conn.execute(
            """SELECT e.raw_item_id, 1 - (e.embedding <=> %s::vector) AS similarity, s.name AS source_name
                 FROM item_embeddings e
                 JOIN raw_items r ON r.id = e.raw_item_id
                 JOIN sources s ON s.id = r.source_id
                WHERE e.raw_item_id <> %s AND r.deleted_at IS NULL AND r.collected_at > now() - interval '60 days'
                  AND s.user_id = %s
                ORDER BY e.embedding <=> %s::vector
                LIMIT 3""",
            (vector, item["id"], source["user_id"], vector),
        ).fetchall()
        conn.commit()

    relations = []
    for cand in candidates:
        if cand["similarity"] < MATCH_MIN_SIMILARITY:
            continue
        old_facts = latest_facts(cand["raw_item_id"])
        if not old_facts:
            continue
        verdict = analysis.compare(facts, source["name"], old_facts, cand["source_name"], TRIAGE_MODEL)
        if verdict["relation"] == "different":
            continue
        with db.pool().connection() as conn:
            conn.execute(
                """INSERT INTO item_links (item_id, other_item_id, relation, explanation) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (item_id, other_item_id) DO UPDATE
                   SET relation = EXCLUDED.relation, explanation = EXCLUDED.explanation""",
                (item["id"], cand["raw_item_id"], verdict["relation"], verdict["explanation"]),
            )
            conn.commit()
        relations.append({"other_item_id": cand["raw_item_id"], **verdict})
        log.info("item %s %s item %s: %s", item["id"], verdict["relation"], cand["raw_item_id"], verdict["explanation"])
    return relations


def notify(item: dict, source: dict, facts: dict, relations: list[dict]) -> None:
    """Queue a push. flush_notifications() sends them in groups, so an import is one summary."""
    if not config.fcm_enabled():
        return
    same_ids = [r["other_item_id"] for r in relations if r["relation"] == "same"]
    if same_ids:
        with db.pool().connection() as conn:
            already = conn.execute(
                "SELECT 1 FROM raw_items WHERE id = ANY(%s) AND notified_at IS NOT NULL LIMIT 1", (same_ids,),
            ).fetchone()
        if already:
            log.info("item %s: same fact already notified, no push", item["id"])
            return
    is_update = any(r["relation"] == "update" for r in relations)
    prefix = "" if facts["title"].startswith(("Graded:", "Returned:")) else ("Update: " if is_update else "New: ")
    title = prefix + facts["title"]
    parts = [source["name"], facts["category"].replace("_", " ")]
    if facts.get("deadline"):
        parts.append(f"due {facts['deadline']}")
    body = " · ".join(p for p in parts if p)
    when = item["published_at"] or item["collected_at"]
    backlog = bool((item.get("metadata") or {}).get("backfill")) or (
        when is not None and when < datetime.now(timezone.utc) - timedelta(days=BACKLOG_AGE_DAYS))
    with db.pool().connection() as conn:
        conn.execute(
            "INSERT INTO notifications (raw_item_id, source_id, title, body, backlog) VALUES (%s, %s, %s, %s, %s)",
            (item["id"], source["id"], title, body, backlog),
        )
        conn.execute("UPDATE raw_items SET notified_at = now() WHERE id = %s", (item["id"],))
        conn.commit()
    log.info("item %s: push queued (%s)", item["id"], "backlog" if backlog else "fresh")


def flush_notifications() -> None:
    """Send queued pushes: a few fresh items one by one, many items (or an import) as one summary."""
    if not config.fcm_enabled():
        return
    from . import fcm

    for backlog, quiet, max_wait in ((False, FRESH_QUIET_SECONDS, FRESH_MAX_WAIT_SECONDS),
                                     (True, BACKLOG_QUIET_SECONDS, BACKLOG_MAX_WAIT_SECONDS)):
        with db.pool().connection() as conn:
            pending = conn.execute(
                """SELECT n.*, s.name AS source_name, s.user_id,
                          extract(epoch FROM now() - n.created_at) AS age
                     FROM notifications n JOIN sources s ON s.id = n.source_id
                     LEFT JOIN raw_items r ON r.id = n.raw_item_id
                    WHERE n.sent_at IS NULL AND n.backlog = %s
                      AND r.deleted_at IS NULL  -- deleted (maybe undone shortly): don't push
                    ORDER BY n.id""",
                (backlog,),
            ).fetchall()
        by_user: dict[int, list[dict]] = {}
        for r in pending:
            by_user.setdefault(r["user_id"], []).append(r)
        for user_id, rows in by_user.items():  # each person gets only their own, grouped on their own
            newest_age, oldest_age = rows[-1]["age"], rows[0]["age"]
            if newest_age < quiet and oldest_age < max_wait:
                continue  # still arriving; wait so they go out together
            if len(rows) == 1 or (not backlog and len(rows) <= MAX_SINGLE_PUSHES):
                for r in rows:
                    fcm.send_to_user(user_id, r["title"], r["body"],
                                     {"source_id": str(r["source_id"]), "item_id": str(r["raw_item_id"])})
            else:
                title, body, data = digest(rows, backlog)
                fcm.send_to_user(user_id, title, body, data)
            with db.pool().connection() as conn:
                conn.execute("UPDATE notifications SET sent_at = now() WHERE id = ANY(%s)", ([r["id"] for r in rows],))
                conn.commit()
            log.info("sent %s %s notification(s) to user %s%s", len(rows), "backlog" if backlog else "fresh", user_id,
                     " as one summary" if len(rows) > 1 and (backlog or len(rows) > MAX_SINGLE_PUSHES) else "")


def digest(rows: list[dict], backlog: bool) -> tuple[str, str, dict]:
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["source_name"] or "?"] = counts.get(r["source_name"] or "?", 0) + 1
    title = (f"Imported {len(rows)} older items" if backlog else f"{len(rows)} new items")
    per_source = " · ".join(f"{name} {n}" for name, n in sorted(counts.items(), key=lambda kv: -kv[1]))
    titles = [r["title"].split(": ", 1)[-1] for r in rows[-3:]][::-1]
    body = per_source + "\n" + "\n".join(f"• {t}" for t in titles)
    if len(rows) > 3:
        body += f"\n…and {len(rows) - 3} more"
    sources = {r["source_id"] for r in rows}
    data = {"digest": "1"}
    if len(sources) == 1:
        data["source_id"] = str(next(iter(sources)))
    return title, body, data


# ---------- I/O lane ----------

def sync_classroom(source_id: int, full: bool = False) -> None:
    from . import google_api

    try:
        stored = google_api.sync_course(source_id, full=full)
    except google_api.GoogleAuthError as exc:
        raise PermanentError(str(exc)) from exc
    log.info("classroom source %s synced: %s new", source_id, stored)


def poll_gmail(account_id: int) -> None:
    from . import google_api

    try:
        triggered = google_api.poll_gmail(account_id)
    except google_api.GoogleAuthError as exc:
        raise PermanentError(str(exc)) from exc
    if triggered:
        for source_id in google_api.classroom_sources_for(account_id):
            store.enqueue("sync_classroom", {"source_id": source_id}, unique=True)
        log.info("Classroom email for account %s: syncing its courses now", account_id)


def select_posts(source: dict, posts: list, backfill: bool, *, allow_ai: bool = True) -> tuple[list, int]:
    """Which listed posts to read in full. Older posts on a first import are pre-filtered by headline;
    the ones skipped are stored (title only) so they count as seen. Returns (to_read, skipped)."""
    from . import websites  # noqa: F401  (Post type)

    usage.set_context(user_id=source["user_id"], source_id=source["id"])
    if usage.is_blocked(source["user_id"]):
        allow_ai = False  # weekly AI share used up: read the newest posts without the headline filter
    known = store.known_external_ids(source["id"], [p.external_id for p in posts])
    new = [p for p in posts if p.external_id not in known]
    if not backfill:
        return new[:MAX_NEW_PER_SYNC], 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=int(store.get_settings(source["user_id"])["website_backfill_days"]))
    new = [p for p in new if p.published_at is None or p.published_at >= cutoff]
    if len(new) <= TITLE_FILTER_MIN:
        return new, 0
    keep_idx = None
    if allow_ai:
        try:
            keep_idx = analysis.title_triage(source, [p.title for p in new], EXTRACT_MODEL, MAX_BACKFILL_READ)
        except ClaudeRateLimited:
            raise
        except Exception:
            log.exception("title pre-filter failed for source %s; reading the newest posts", source["id"])
    if keep_idx is None:
        keep_idx = list(range(min(len(new), MAX_BACKFILL_READ)))
    keep = [new[i] for i in keep_idx]
    keep_ids = {p.external_id for p in keep}
    skipped = [p for p in new if p.external_id not in keep_ids]
    for p in skipped:
        status, raw_id = store.store_item(
            source, external_id=p.external_id, body=f"{p.title}\n(older post, not read: skipped by the headline filter)",
            published_at=p.published_at, url=p.url, metadata={"title": p.title, "backfill": True, "prefiltered": True},
            analyze=False)
        if status == "stored" and raw_id:
            store_analysis(raw_id, "triage", "headline-filter", {
                "relevant": False, "category": "other", "confidence": 0.6,
                "reason": "Older post skipped by the headline pre-filter (not read in full)."})
    return keep, len(skipped)


def store_post(source: dict, adapter, post, html: str, backfill: bool) -> str:
    from . import websites

    article = adapter.extract(html, post.url, post.title)
    if len(article.text) < 40 and not article.attachments:
        return "empty"
    body, _ = websites.compose_body(post, article, source["name"])
    status, _ = store.store_item(
        source, external_id=post.external_id, body=body, author=source["name"], published_at=post.published_at,
        url=post.url, metadata={"title": post.title, "links": article.links[:20], "backfill": backfill,
                                "attachments": [u for _, u in article.attachments]})
    return status


def sync_website(source_id: int, full: bool = False) -> None:
    from . import websites

    source = store.get_source(source_id)
    if source is None or not source["enabled"]:
        return
    adapter = websites.adapter_for_source(source)
    if adapter.mode == "phone":
        store.set_source_status(source_id, "waiting for you: tap Check in the app (this site blocks automated visitors)")
        return
    backfill = full or not source["config"].get("synced_once")
    try:
        posts = adapter.list_posts(backfill)
    except websites.SiteBlocked as exc:
        store.update_source_config(source_id, {"mode": "phone"})
        store.set_source_status(source_id, f"switched to Check on the phone: {exc}")
        return
    to_read, skipped = select_posts(source, posts, backfill)
    stored = failed = 0
    for post in to_read:
        try:
            if store_post(source, adapter, post, websites.get_html(post.url), backfill) == "queued":
                stored += 1
        except Exception as exc:  # noqa: BLE001 - one broken page must not stop the rest
            failed += 1
            log.warning("website %s: could not read %s: %s", source_id, post.url, exc)
        time.sleep(websites.POLITE_DELAY)
    store.update_source_config(source_id, {"synced_once": True})
    summary = f"checked: {len(posts)} posts listed, {stored} new read"
    if skipped:
        summary += f", {skipped} older skipped by headline"
    if failed:
        summary += f", {failed} could not be read"
    store.set_source_status(source_id, summary)
    log.info("website source %s: %s", source_id, summary)


_last_sync: dict[int, float] = {}


def scheduler_tick() -> None:
    now = time.time()
    settings_of: dict[int, dict] = {}

    def setting(user_id: int, key: str) -> int:
        if user_id not in settings_of:
            settings_of[user_id] = store.get_settings(user_id)
        return int(settings_of[user_id][key])

    with db.pool().connection() as conn:
        courses = conn.execute("SELECT id, user_id FROM sources WHERE kind = 'classroom' AND enabled").fetchall()
        accounts = conn.execute(
            """SELECT id, user_id, extract(epoch FROM now() - last_polled_at) AS since FROM google_accounts
                WHERE status = 'ok'""").fetchall() if config.google_enabled() else []
        sites = conn.execute(
            """SELECT id, user_id, extract(epoch FROM now() - last_run_at) AS since FROM sources
                WHERE kind = 'website' AND enabled AND COALESCE(config->>'mode', 'server') = 'server'""").fetchall()
    for c in courses:
        if now - _last_sync.get(c["id"], 0) >= setting(c["user_id"], "classroom_poll_minutes") * 60:
            _last_sync[c["id"]] = now
            store.enqueue("sync_classroom", {"source_id": c["id"]}, unique=True)
    for a in accounts:
        if a["since"] is None or a["since"] >= setting(a["user_id"], "gmail_poll_seconds"):
            store.enqueue("poll_gmail", {"account_id": a["id"]}, unique=True)
    for site in sites:
        if site["since"] is None or site["since"] >= setting(site["user_id"], "website_poll_hours") * 3600:
            store.enqueue("sync_website", {"source_id": site["id"]}, unique=True)
    flush_notifications()
    usage.send_cap_alerts()
    purged = store.purge_deleted()
    if purged:
        log.info("purged %s deleted item(s)", purged)
    if int(now) % 3600 < SCHEDULER_INTERVAL:  # about once an hour
        usage.prune()
        store.prune_tombstones()


HANDLERS = {
    "analyze_item": lambda p: analyze_item(p["raw_item_id"]),
    "explore_link": lambda p: explore_link(p["resource_id"]),
    "sync_classroom": lambda p: sync_classroom(p["source_id"], bool(p.get("full"))),
    "poll_gmail": lambda p: poll_gmail(p["account_id"]),
    "sync_website": lambda p: sync_website(p["source_id"], bool(p.get("full"))),
}


def run_job(job: dict) -> None:
    global _ai_paused_until
    usage.clear()
    handler = HANDLERS.get(job["kind"])
    if handler is None:
        finish(job["id"], "failed", f"unknown job kind {job['kind']}")
        return
    try:
        handler(job["payload"])
    except ClaudeRateLimited as exc:
        log.warning("usage limit reached; pausing AI work for %s min (job %s)", RATE_LIMIT_PAUSE_MIN, job["id"])
        _ai_paused_until = max(_ai_paused_until, time.time() + RATE_LIMIT_PAUSE_MIN * 60)
        finish(job["id"], "queued", str(exc), delay_min=RATE_LIMIT_PAUSE_MIN)
        return
    except PermanentError as exc:
        log.warning("job %s failed permanently: %s", job["id"], exc)
        finish(job["id"], "failed", str(exc)[:2000], attempt=True)
        return
    except Exception as exc:  # noqa: BLE001 - any other failure is retried with backoff
        attempts = job["attempts"] + 1
        log.exception("job %s (%s) failed (attempt %s)", job["id"], job["kind"], attempts)
        if attempts >= MAX_ATTEMPTS:
            finish(job["id"], "failed", str(exc)[:2000], attempt=True)
        else:
            finish(job["id"], "queued", str(exc)[:2000], delay_min=2 ** attempts, attempt=True)
        return
    finish(job["id"], "done")


def lane(name: str, kinds: list[str], with_scheduler: bool) -> None:
    log.info("%s lane started", name)
    next_tick = 0.0
    while not _stop.is_set():
        try:
            if with_scheduler and time.time() >= next_tick:
                next_tick = time.time() + SCHEDULER_INTERVAL
                scheduler_tick()
            job = claim_job(kinds)
            if job is None:
                _stop.wait(IDLE_SLEEP_SECONDS)
                continue
            run_job(job)
        except Exception:  # keep the lane alive through database hiccups
            log.exception("%s lane error", name)
            _stop.wait(10)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    signal.signal(signal.SIGTERM, lambda *_: _stop.set())
    signal.signal(signal.SIGINT, lambda *_: _stop.set())
    db.init_schema()
    with db.pool().connection() as conn:  # jobs left 'running' by a restart go back to the queue
        conn.execute("UPDATE jobs SET status = 'queued' WHERE status = 'running'")
        conn.commit()
    log.info("worker started (triage=%s, extract=%s, AI calls at once=%s, google=%s, push=%s)",
             TRIAGE_MODEL, EXTRACT_MODEL, AI_PARALLEL, config.google_enabled(), config.fcm_enabled())
    threads = [threading.Thread(target=lane, args=(f"ai-{n}", AI_KINDS, False), daemon=True)
               for n in range(1, AI_PARALLEL + 1)]
    threads.append(threading.Thread(target=lane, args=("io", IO_KINDS, True), daemon=True))
    for t in threads:
        t.start()
    while not _stop.is_set():
        _stop.wait(1)
    log.info("stopping; waiting for current jobs")
    for t in threads:
        t.join(timeout=60)


if __name__ == "__main__":
    main()
