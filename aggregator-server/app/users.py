"""People who use this server. Each has their own token, sources, Google accounts, phones,
settings and AI usage; nobody sees anyone else's data.

The owner (admin) is the token in APP_API_TOKEN (.env). Others are invited from the owner's app
(Settings → People → Invite), or added on the server:

    docker compose exec api python -m app.users add ana            # prints ana's token
    docker compose exec api python -m app.users list
    docker compose exec api python -m app.users cap ana 10         # % of the weekly Claude limit, or "off"
    docker compose exec api python -m app.users token ana          # new token (the old one stops working)
    docker compose exec api python -m app.users remove ana --yes   # deletes ana and all of ana's data
"""

import argparse
import hashlib
import os
import secrets
import sys

from . import db

OWNER_NAME = "owner"
DEFAULT_CAP_PERCENT = 10  # new (non-admin) users: share of the estimated weekly Claude limit


def hash_token(token: str) -> str:
    # tokens are 256-bit random values, so a plain hash is enough (no password stretching needed)
    return hashlib.sha256(token.encode()).hexdigest()


def authenticate(token: str) -> dict | None:
    if not token:
        return None
    with db.pool().connection() as conn:
        return conn.execute("SELECT * FROM users WHERE token_hash = %s", (hash_token(token),)).fetchone()


def get(name: str) -> dict | None:
    with db.pool().connection() as conn:
        return conn.execute("SELECT * FROM users WHERE name = %s", (name,)).fetchone()


def get_by_id(user_id: int) -> dict | None:
    with db.pool().connection() as conn:
        return conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()


def is_owner(user: dict) -> bool:
    """The APP_API_TOKEN holder: can't be removed and keeps the token from .env."""
    return user["token_hash"] == hash_token(os.environ.get("APP_API_TOKEN", ""))


class UserError(ValueError):
    """A request that can't be done (name taken, owner can't be removed, ...)."""


def create(name: str, cap_percent: float | None = DEFAULT_CAP_PERCENT, admin: bool = False) -> tuple[dict, str]:
    """Adds a person; returns (user, token). The token is shown only now."""
    name = " ".join(name.split())
    if not 1 <= len(name) <= 40:
        raise UserError("name must be 1-40 characters")
    if cap_percent is not None and not 0 <= cap_percent <= 100:
        raise UserError("weekly share must be between 0 and 100 percent")
    if get(name):
        raise UserError(f"{name} already exists")
    token = secrets.token_hex(32)
    with db.pool().connection() as conn:
        user = conn.execute(
            """INSERT INTO users (name, token_hash, is_admin, weekly_cap_percent) VALUES (%s, %s, %s, %s)
               ON CONFLICT (name) DO NOTHING RETURNING *""",
            (name, hash_token(token), admin, cap_percent)).fetchone()
        conn.commit()
    if user is None:
        raise UserError(f"{name} already exists")
    return user, token


def new_token(user: dict) -> str:
    """Gives the person a new token; the old one stops working at once."""
    if is_owner(user):
        raise UserError("The owner's token is APP_API_TOKEN in .env: change it there and run ./update.sh")
    token = secrets.token_hex(32)
    with db.pool().connection() as conn:
        conn.execute("UPDATE users SET token_hash = %s WHERE id = %s", (hash_token(token), user["id"]))
        conn.commit()
    return token


def set_cap(user: dict, cap_percent: float | None) -> None:
    if cap_percent is not None and not 0 <= cap_percent <= 100:
        raise UserError("weekly share must be between 0 and 100 percent")
    with db.pool().connection() as conn:
        conn.execute("UPDATE users SET weekly_cap_percent = %s, cap_alert_week = NULL WHERE id = %s",
                     (cap_percent, user["id"]))
        conn.commit()
    from . import usage
    usage._blocked_cache["at"] = 0.0  # takes effect for the next AI job


def remove(user: dict) -> None:
    """Deletes the person and all of their sources, items, Google accounts and phones."""
    if is_owner(user):
        raise UserError("The owner can't be removed.")
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM users WHERE id = %s", (user["id"],))
        conn.commit()


def people() -> list[dict]:
    """Everyone, with their sources, phones and this week's AI use (for the owner's app)."""
    from . import usage

    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT u.*, (SELECT count(*) FROM sources s WHERE s.user_id = u.id AND s.enabled) AS sources,
                      (SELECT count(*) FROM devices d WHERE d.user_id = u.id) AS phones
                 FROM users u ORDER BY u.id""").fetchall()
    return [{"id": u["id"], "name": u["name"], "is_admin": u["is_admin"], "is_owner": is_owner(u),
             "sources": u["sources"], "phones": u["phones"], "created_at": u["created_at"],
             "week": usage.user_week(u)} for u in rows]


def bootstrap(conn) -> None:
    """Called during schema setup: the APP_API_TOKEN holder is the owner. On the first start of
    this version, everything collected so far is given to the owner."""
    token = os.environ.get("APP_API_TOKEN", "")
    if not token:
        return
    digest = hash_token(token)
    owner = conn.execute("SELECT id, token_hash FROM users WHERE is_admin ORDER BY id LIMIT 1").fetchone()
    if owner is None:
        owner = conn.execute(
            """INSERT INTO users (name, token_hash, is_admin) VALUES (%s, %s, TRUE)
               ON CONFLICT (token_hash) DO UPDATE SET is_admin = TRUE RETURNING id, token_hash""",
            (OWNER_NAME, digest),
        ).fetchone()
        conn.execute(  # settings from the single-user version become the owner's
            """INSERT INTO user_settings (user_id, key, value) SELECT %s, key, value FROM app_settings
               ON CONFLICT DO NOTHING""", (owner["id"],))
    elif owner["token_hash"] != digest:  # APP_API_TOKEN was changed in .env
        if not conn.execute("SELECT 1 FROM users WHERE token_hash = %s", (digest,)).fetchone():
            conn.execute("UPDATE users SET token_hash = %s WHERE id = %s", (digest, owner["id"]))
    o = owner["id"]
    for table in ("sources", "devices", "google_accounts"):
        conn.execute(f"UPDATE {table} SET user_id = %s WHERE user_id IS NULL", (o,))
        nullable = conn.execute(
            """SELECT is_nullable = 'YES' AS n FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = %s AND column_name = 'user_id'""",
            (table,)).fetchone()
        if nullable and nullable["n"]:  # once; avoids taking a table lock on every start
            conn.execute(f"ALTER TABLE {table} ALTER COLUMN user_id SET NOT NULL")
    conn.execute(
        """UPDATE ai_usage u SET user_id = COALESCE((SELECT user_id FROM sources s WHERE s.id = u.source_id), %s)
            WHERE user_id IS NULL""", (o,))
    conn.execute("UPDATE jobs SET user_id = %s WHERE user_id IS NULL AND status IN ('queued', 'running')", (o,))


# ---------- command line (run on the server) ----------

def _week_line(user: dict) -> str:
    from . import usage

    w = user.get("week") or usage.user_week(user)
    cap = (f"cap {w['cap_percent']:g}% ≈ ${w['cap_usd']:.2f}" if w["cap_usd"] is not None else "no cap")
    paused = "  ** AI paused until " + w["resets_label"] + " **" if w["paused"] else ""
    return f"this week ${w['spent_usd']:.2f} · {cap}{paused}"


def _print_token(name: str, token: str) -> None:
    print(f"\nToken for {name} (shown once; send it privately):\n\n  {token}\n")
    print("On the phone: Settings → Server → API token, then Save & test.")


def _parse_cap(value: str) -> float | None:
    if value.lower() in ("off", "none", "no"):
        return None
    cap = float(value.rstrip("%"))
    if not 0 <= cap <= 100:
        raise SystemExit("cap must be between 0 and 100 (percent), or 'off'")
    return cap


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.users", description="Manage the people using this server.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show users and this week's AI use")
    p = sub.add_parser("add", help="add a user and print their token")
    p.add_argument("name")
    p.add_argument("--cap", default=None, help=f"weekly AI share in %% (default {DEFAULT_CAP_PERCENT}; 'off' = none)")
    p.add_argument("--admin", action="store_true", help="can see everyone's AI usage")
    p = sub.add_parser("cap", help="set a user's weekly AI share (percent of the estimated weekly limit)")
    p.add_argument("name")
    p.add_argument("percent", help="e.g. 10, or 'off'")
    p = sub.add_parser("token", help="give a user a new token (the old one stops working)")
    p.add_argument("name")
    p = sub.add_parser("remove", help="delete a user and ALL their data")
    p.add_argument("name")
    p.add_argument("--yes", action="store_true", help="really delete")
    args = parser.parse_args(argv)

    db.init_schema()
    try:
        _run(args)
    except UserError as exc:
        raise SystemExit(str(exc)) from exc


def _run(args) -> None:
    if args.cmd == "list":
        for u in people():
            role = " (admin)" if u["is_admin"] else ""
            print(f"{u['name']}{role}: {u['sources']} source(s) on, {u['phones']} phone(s) · {_week_line(u)}")
        return

    if args.cmd == "add":
        if get(args.name):
            raise SystemExit(f"{args.name} already exists (use 'token {args.name}' for a new token)")
        cap = None if args.admin and args.cap is None else _parse_cap(args.cap or str(DEFAULT_CAP_PERCENT))
        _, token = create(args.name, cap, args.admin)
        print(f"Added {args.name}" + (f" with a weekly AI share of {cap:g}%." if cap is not None else " (no AI cap)."))
        _print_token(args.name, token)
        return

    user = get(args.name)
    if user is None:
        raise SystemExit(f"no user called {args.name}")

    if args.cmd == "cap":
        set_cap(user, _parse_cap(args.percent))
        print(f"{args.name}: {_week_line(get(args.name))}")
    elif args.cmd == "token":
        _print_token(args.name, new_token(user))
    elif args.cmd == "remove":
        if is_owner(user):
            raise SystemExit("The owner can't be removed.")
        if not args.yes:
            raise SystemExit(f"This deletes {args.name} and all of their sources, items and Google accounts. "
                             f"Run again with --yes to do it.")
        remove(user)
        print(f"Removed {args.name} and all of their data.")


if __name__ == "__main__":
    main(sys.argv[1:])
