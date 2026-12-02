#!/usr/bin/env python3
"""Look at what the aggregator collected, from the server's terminal.

    python3 view.py sources            list sources (id, enabled, last run)
    python3 view.py enable <id>        opt a source in   (disable <id> to opt out)
    python3 view.py summary <id>       AI summary view: relevant items only, structured
    python3 view.py raw <id>           raw view: every stored message + the AI's verdict
    python3 view.py test <id>          send 4 sample messages into a source to test filtering
    python3 view.py queue              AI job queue status

Uses only the Python standard library; reads APP_API_TOKEN from .env next to this file.
"""

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8000"


def token() -> str:
    for line in (Path(__file__).parent / ".env").read_text().splitlines():
        if line.startswith("APP_API_TOKEN="):
            return line.split("=", 1)[1].strip()
    sys.exit("APP_API_TOKEN not found in .env")


def call(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        BASE + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-API-Key": token(), "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read().decode(errors='replace')}")
    except urllib.error.URLError as e:
        sys.exit(f"API not reachable at {BASE} ({e.reason}). Is it running? docker compose ps")


def when(value: str | None) -> str:
    return (value or "")[:16].replace("T", " ")


def cmd_sources(_args):
    rows = call("GET", "/sources")
    if not rows:
        print("No sources yet. They appear when the phone uploads the first message from a chat.")
        return
    print(f"{'ID':>3}  {'ON':3} {'KIND':10} {'NAME':40} LAST RUN")
    for s in rows:
        print(f"{s['id']:>3}  {'yes' if s['enabled'] else 'no':3} {s['kind']:10} {s['name'][:40]:40} "
              f"{when(s['last_run_at'])} {s['last_status'] or ''}")


def cmd_enable(args, enabled=True):
    s = call("PATCH", f"/sources/{int(args[0])}", {"enabled": enabled})
    print(f"{'Enabled' if enabled else 'Disabled'}: {s['name']}")


def cmd_summary(args):
    items = call("GET", f"/sources/{int(args[0])}/items?relevant_only=true&limit=100")
    shown = 0
    for it in items:
        e = it.get("extraction")
        if not e:
            continue
        shown += 1
        print(f"\n■ {e['title']}   [{e['category']}]{'  ⚠ action required' if e['action_required'] else ''}")
        print(f"  Posted by:  {e['posted_by'] or it['author'] or 'unknown'}")
        if e["deadline"]:
            print(f"  Deadline:   {e['deadline']}")
        print(f"  Summary:    {e['summary']}")
        for point in e["key_points"]:
            print(f"   • {point}")
        for link in e["links"]:
            print(f"   🔗 {link['url']}  ({link['description']})")
        print(f"  Source:     raw item #{it['id']}, published {when(it['published_at'])}, collected {when(it['collected_at'])}")
    if not shown:
        print("No relevant items with summaries yet (check `raw` to see what was filtered out).")


def cmd_raw(args):
    items = call("GET", f"/sources/{int(args[0])}/items?limit=100")
    if not items:
        print("No stored messages for this source yet.")
    for it in reversed(items):
        t = it.get("triage")
        verdict = (f"{'RELEVANT' if t['relevant'] else 'ignored '} {t['confidence']:.2f} {t['category']}: {t['reason']}"
                   if t else "… waiting for AI")
        print(f"\n#{it['id']}  {when(it['published_at'] or it['collected_at'])}  {it['author'] or '?'}")
        print(f"  {it['body']}")
        print(f"  → {verdict}")


SAMPLES = [
    ("Maria", "Prof. Ivanov moved the Databases midterm from Dec 10 to Dec 17, same room 204."),
    ("Georgi", "haha did anyone watch the match last night? 😂"),
    ("Prof. Petrova", "New homework: implement a REST API in Python, due Friday 23:59. "
                      "Starter code: https://github.com/example/rest-hw"),
    ("Ivan", "who's up for pizza after the lecture?"),
]


def cmd_test(args):
    source_id = int(args[0])
    src = next((s for s in call("GET", "/sources") if s["id"] == source_id), None)
    if src is None:
        sys.exit("No source with that id (see: python3 view.py sources)")
    if not src["enabled"]:
        sys.exit(f"Source {source_id} is disabled; enable it first: python3 view.py enable {source_id}")
    stamp = int(time.time())
    for i, (author, body) in enumerate(SAMPLES):
        r = call("POST", "/ingest", {
            "source_kind": src["kind"], "source_ref": src["external_ref"],
            "external_id": f"test-{stamp}-{i}", "author": author,
            "body": f"{body} [test {stamp}]",
            "metadata": {"test": True},
        })
        print(f"{author:14} → {r['status']}")
    print("\nThe worker handles them one at a time (about 10-30 s each).")
    print(f"Watch:  docker compose logs -f worker      then:  python3 view.py raw {source_id}")


def cmd_queue(_args):
    rows = call("GET", "/jobs/stats")
    print(", ".join(f"{r['status']}: {r['n']}" for r in rows) or "queue empty")


COMMANDS = {
    "sources": cmd_sources,
    "enable": cmd_enable,
    "disable": lambda a: cmd_enable(a, enabled=False),
    "summary": cmd_summary,
    "raw": cmd_raw,
    "test": cmd_test,
    "queue": cmd_queue,
}

if __name__ == "__main__":
    if (sys.stdout.encoding or "").lower().replace("-", "") != "utf8":
        sys.stdout.reconfigure(errors="replace")  # non-UTF-8 terminal: show ? instead of crashing
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    needs_id = sys.argv[1] in {"enable", "disable", "summary", "raw", "test"}
    if needs_id and len(sys.argv) < 3:
        sys.exit(f"usage: python3 view.py {sys.argv[1]} <source id>")
    COMMANDS[sys.argv[1]](sys.argv[2:])
