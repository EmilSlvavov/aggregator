"""Shared database operations used by the API and the worker."""

import hashlib
from datetime import datetime

from psycopg.types.json import Jsonb

from . import db

DEFAULT_SETTINGS = {
    "notifications": True,          # push a notification for each new relevant item
    "link_exploration": True,       # follow links found in relevant items
    "max_link_depth": 1,            # 1 = links in the item; 2 = also links found on those pages
    "max_links_per_item": 3,
    "allowed_domains": [],          # empty = any public website (blocked list still applies)
    "matching": True,               # detect the same fact across sources
    "classroom_poll_minutes": 15,
    "classroom_backfill_days": 120,  # how far back to import when a course is added
    "gmail_poll_seconds": 120,
    "website_poll_hours": 3,
    "website_backfill_days": 120,
}


def content_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).lower().encode()).hexdigest()


def get_settings() -> dict:
    with db.pool().connection() as conn:
        rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    merged = dict(DEFAULT_SETTINGS)
    merged.update({r["key"]: r["value"] for r in rows if r["key"] in DEFAULT_SETTINGS})
    return merged


def update_settings(changes: dict) -> dict:
    with db.pool().connection() as conn:
        for key, value in changes.items():
            if key not in DEFAULT_SETTINGS:
                continue
            conn.execute(
                """INSERT INTO app_settings (key, value) VALUES (%s, %s)
                   ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
                (key, Jsonb(value)),
            )
        conn.commit()
    return get_settings()


def enqueue(kind: str, payload: dict, *, unique: bool = False, conn=None) -> bool:
    """Queue a job. With unique=True, skip if an identical job is already queued or running."""
    sql_unique = """INSERT INTO jobs (kind, payload)
                    SELECT %s, %s
                    WHERE NOT EXISTS (SELECT 1 FROM jobs
                                       WHERE kind = %s AND payload = %s AND status IN ('queued', 'running'))
                    RETURNING id"""
    params = (kind, Jsonb(payload), kind, Jsonb(payload))

    def run(c):
        if unique:
            return c.execute(sql_unique, params).fetchone() is not None
        c.execute("INSERT INTO jobs (kind, payload) VALUES (%s, %s)", (kind, Jsonb(payload)))
        return True

    if conn is not None:
        return run(conn)
    with db.pool().connection() as c:
        created = run(c)
        c.commit()
        return created


def store_item(
    source: dict,
    *,
    external_id: str,
    body: str,
    author: str | None = None,
    published_at: datetime | None = None,
    url: str | None = None,
    metadata: dict | None = None,
    analyze: bool = True,
) -> tuple[str, int | None]:
    """Store one raw item for an enabled source and queue its analysis.

    Returns (status, raw_item_id): 'queued', or 'duplicate' when already stored.
    """
    digest = content_hash(body)
    with db.pool().connection() as conn:
        # deleted by the user earlier: don't bring it back (same id, or for chats the same
        # message re-posted by a notification; for courses the same text)
        gone = conn.execute(
            """SELECT 1 FROM deleted_items
                WHERE source_id = %(s)s
                  AND (external_id = %(x)s
                       OR (content_hash = %(h)s
                           AND (%(classroom)s
                                OR (author IS NOT DISTINCT FROM %(a)s
                                    AND abs(extract(epoch FROM item_at - COALESCE(%(p)s::timestamptz, now()))) < 60))))
                LIMIT 1""",
            {"s": source["id"], "x": external_id, "h": digest, "classroom": source["kind"] == "classroom",
             "a": author, "p": published_at},
        ).fetchone()
        if gone:
            return "deleted", None
        if source["kind"] == "classroom":
            # an edited post gets a new external id; same text means nothing new to analyse
            dup = conn.execute(
                "SELECT id FROM raw_items WHERE source_id = %s AND content_hash = %s LIMIT 1",
                (source["id"], digest),
            ).fetchone()
        else:
            # chats: short replies ("yes", "room 204") repeat over time and are new messages;
            # only drop the same text from the same sender sent at (about) the same moment,
            # i.e. the same message re-posted by the notification
            dup = conn.execute(
                """SELECT id FROM raw_items
                    WHERE source_id = %s AND content_hash = %s AND author IS NOT DISTINCT FROM %s
                      AND abs(extract(epoch FROM COALESCE(published_at, collected_at)
                                              - COALESCE(%s::timestamptz, now()))) < 60
                    LIMIT 1""",
                (source["id"], digest, author, published_at),
            ).fetchone()
        if dup:
            return "duplicate", dup["id"]
        row = conn.execute(
            """INSERT INTO raw_items (source_id, external_id, author, published_at, body, url, metadata, content_hash)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (source_id, external_id) DO NOTHING
               RETURNING id""",
            (source["id"], external_id, author, published_at, body, url, Jsonb(metadata or {}), digest),
        ).fetchone()
        if row is None:
            return "duplicate", None
        if analyze:
            enqueue("analyze_item", {"raw_item_id": row["id"]}, conn=conn)
        conn.commit()
        return ("queued" if analyze else "stored"), row["id"]


def known_external_ids(source_id: int, external_ids: list[str]) -> set[str]:
    if not external_ids:
        return set()
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT external_id FROM raw_items WHERE source_id = %(s)s AND external_id = ANY(%(ids)s)
               UNION SELECT external_id FROM deleted_items WHERE source_id = %(s)s AND external_id = ANY(%(ids)s)""",
            {"s": source_id, "ids": external_ids},
        ).fetchall()
    return {r["external_id"] for r in rows}


# ---------- deleting items (with a short undo window) ----------

DELETE_GRACE_SECONDS = 60  # deleted items can be restored this long, then they are purged


def delete_items(ids: list[int]) -> list[int]:
    """Hide items now; purge_deleted() removes them for good after the grace period."""
    if not ids:
        return []
    with db.pool().connection() as conn:
        rows = conn.execute(
            "UPDATE raw_items SET deleted_at = now() WHERE id = ANY(%s) AND deleted_at IS NULL RETURNING id",
            (ids,),
        ).fetchall()
        conn.commit()
    return [r["id"] for r in rows]


def clear_items(source_id: int | None) -> list[int]:
    """Delete every item of one source, or of all sources (None)."""
    with db.pool().connection() as conn:
        rows = conn.execute(
            """UPDATE raw_items SET deleted_at = now()
                WHERE deleted_at IS NULL AND (%(s)s::bigint IS NULL OR source_id = %(s)s)
                RETURNING id""",
            {"s": source_id},
        ).fetchall()
        conn.commit()
    return [r["id"] for r in rows]


def restore_items(ids: list[int]) -> int:
    """Undo a delete that hasn't been purged yet. Items whose analysis was skipped meanwhile are re-queued."""
    if not ids:
        return 0
    with db.pool().connection() as conn:
        rows = conn.execute(
            """UPDATE raw_items r SET deleted_at = NULL
                WHERE id = ANY(%s) AND deleted_at IS NOT NULL
                RETURNING id, metadata,
                          EXISTS (SELECT 1 FROM analyses a WHERE a.raw_item_id = r.id) AS analysed""",
            (ids,),
        ).fetchall()
        for r in rows:
            if not r["analysed"] and not (r["metadata"] or {}).get("prefiltered"):
                enqueue("analyze_item", {"raw_item_id": r["id"]}, unique=True, conn=conn)
        conn.commit()
    return len(rows)


def purge_deleted(grace_seconds: int = DELETE_GRACE_SECONDS) -> int:
    """Remove deleted items for good (with their analyses, links, matches, embeddings) and keep a tombstone."""
    with db.pool().connection() as conn:
        rows = conn.execute(
            """WITH gone AS (
                 DELETE FROM raw_items WHERE deleted_at < now() - make_interval(secs => %s)
                 RETURNING source_id, external_id, content_hash, author, COALESCE(published_at, collected_at) AS item_at)
               INSERT INTO deleted_items (source_id, external_id, content_hash, author, item_at)
               SELECT source_id, external_id, content_hash, author, item_at FROM gone
               ON CONFLICT (source_id, external_id) DO UPDATE SET deleted_at = now()
               RETURNING 1""",
            (grace_seconds,),
        ).fetchall()
        conn.commit()
    return len(rows)


def prune_tombstones(keep_days: int = 365) -> None:
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM deleted_items WHERE deleted_at < now() - make_interval(days => %s)", (keep_days,))
        conn.commit()


def update_source_config(source_id: int, changes: dict) -> None:
    with db.pool().connection() as conn:
        conn.execute("UPDATE sources SET config = config || %s WHERE id = %s", (Jsonb(changes), source_id))
        conn.commit()


def get_source(source_id: int) -> dict | None:
    with db.pool().connection() as conn:
        return conn.execute("SELECT * FROM sources WHERE id = %s", (source_id,)).fetchone()


def set_source_status(source_id: int, status: str) -> None:
    with db.pool().connection() as conn:
        conn.execute("UPDATE sources SET last_run_at = now(), last_status = %s WHERE id = %s", (status, source_id))
        conn.commit()
