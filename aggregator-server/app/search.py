"""Keyword search in a source's items.

The query is split into words ("quoted phrases" stay together); an item matches when it contains
every word, case-insensitively, somewhere in its text. Matches the card doesn't show (the original
message behind a summary, the full text of an explored page) come back as short snippets.
"""

import re

MAX_TERMS = 8
SNIPPET_RADIUS = 70
MAX_SNIPPETS = 3


def terms(query: str | None) -> list[str]:
    if not query:
        return []
    found = [a or b for a, b in re.findall(r'"([^"]+)"|(\S+)', query)]
    unique: dict[str, str] = {}
    for t in (t.strip() for t in found):
        if t:
            unique.setdefault(t.casefold(), t)
    return list(unique.values())[:MAX_TERMS]


def like_patterns(words: list[str]) -> list[str]:
    """ILIKE patterns, one per word, with LIKE's wildcards escaped."""
    return ["%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for w in words]


def _find(text: str, words: list[str]) -> int:
    low = text.casefold()
    hits = [i for i in (low.find(w.casefold()) for w in words) if i >= 0]
    return min(hits) if hits else -1


def snippet(text: str, words: list[str]) -> str | None:
    """A short piece of text around the first matching word, or None if no word is in it."""
    if not text:
        return None
    flat = " ".join(text.split())
    at = _find(flat, words)
    if at < 0:
        return None
    start, end = max(0, at - SNIPPET_RADIUS), min(len(flat), at + SNIPPET_RADIUS * 2)
    if start > 0:  # don't start in the middle of a word
        space = flat.find(" ", start, at)
        start = space + 1 if space >= 0 else start
    if end < len(flat):
        space = flat.rfind(" ", at, end)
        end = space if space > at else end
    return ("…" if start > 0 else "") + flat[start:end] + ("…" if end < len(flat) else "")


def _shown_text(row: dict, summary_view: bool) -> str:
    if not summary_view:
        return " ".join(filter(None, [row.get("author"), row.get("body")]))
    e = row.get("extraction") or {}
    parts = [e.get("title"), e.get("summary"), e.get("posted_by"), e.get("deadline"), *(e.get("key_points") or [])]
    for link in row.get("links") or []:
        s = link.get("summary") or {}
        parts += [link.get("title"), s.get("summary"), *(s.get("key_points") or [])]
    return " ".join(p for p in parts if isinstance(p, str))


def add_snippets(row: dict, words: list[str], summary_view: bool) -> dict:
    """Adds row["snippets"] = [{"where": ..., "text": ...}] for matches that aren't on the card,
    and drops the full page texts that were only fetched for this."""
    contents = [(link, link.pop("content", None)) for link in row.get("links") or []]
    row["snippets"] = []
    if not words:
        return row
    shown = _shown_text(row, summary_view).casefold()
    hidden = [w for w in words if w.casefold() not in shown]
    if not hidden:
        return row
    places = [("Original message", row.get("body"))] if summary_view else []
    places += [(f"Linked page: {link.get('title') or link.get('url')}", text) for link, text in contents]
    for where, text in places:
        piece = snippet(text or "", hidden)
        if piece:
            row["snippets"].append({"where": where, "text": piece})
        if len(row["snippets"]) >= MAX_SNIPPETS:
            break
    return row
