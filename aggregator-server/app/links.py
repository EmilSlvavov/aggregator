"""Safe fetching of links found in collected items (GitHub repos and public web pages).

Safety rules:
- only http(s), only public internet addresses (never the server's own network, Docker
  containers, Tailscale peers or localhost), checked again on every redirect
- size, time and redirect limits; robots.txt respected for web pages
- login-walled or private sites are skipped instead of guessed at
"""

import ipaddress
import re
import socket
import urllib.robotparser
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from . import config

USER_AGENT = "PersonalAggregatorBot/0.2 (+personal use; respects robots.txt)"
MAX_BYTES = 2_000_000
MAX_TEXT_CHARS = 40_000
MAX_REDIRECTS = 4
TIMEOUT = 20

# Login walls / private content the agent can't read; recorded as skipped.
BLOCKED_DOMAINS = {
    "facebook.com", "messenger.com", "instagram.com", "m.me", "whatsapp.com", "wa.me",
    "accounts.google.com", "mail.google.com", "classroom.google.com",
}
NEEDS_DRIVE = {"drive.google.com", "docs.google.com"}

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


@dataclass
class Fetched:
    url: str
    kind: str          # 'github' | 'web' | 'skipped'
    status: str        # 'ok' | reason when skipped/failed
    title: str | None = None
    content: str = ""


class UnsafeUrl(ValueError):
    pass


def find_urls(text: str) -> list[str]:
    seen, out = set(), []
    for match in _URL_RE.findall(text or ""):
        url = match.rstrip(".,;:!?")
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _host_matches(host: str, domains: set[str] | list[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def check_public(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise UnsafeUrl("only http(s) links are followed")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise UnsafeUrl(f"host not found: {parsed.hostname}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified or ip in _TAILSCALE):
            raise UnsafeUrl(f"{parsed.hostname} points to a private address")


def classify(url: str, allowed_domains: list[str]) -> str | None:
    """Returns a skip reason, or None if the URL may be fetched."""
    host = (urlparse(url).hostname or "").lower()
    if _host_matches(host, BLOCKED_DOMAINS):
        return "login required (not followed)"
    if _host_matches(host, NEEDS_DRIVE):
        return "Google Drive/Docs file (needs Drive access, not followed)"
    if allowed_domains and not _host_matches(host, allowed_domains):
        return "domain not in your allowed list"
    return None


def _get(url: str, *, headers: dict | None = None) -> requests.Response:
    """GET with manual redirects so every hop is checked against private addresses."""
    for _ in range(MAX_REDIRECTS + 1):
        check_public(url)
        resp = requests.get(url, headers={"User-Agent": USER_AGENT, **(headers or {})},
                            timeout=TIMEOUT, allow_redirects=False, stream=True)
        if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location")
            resp.close()
            if not location:
                break
            url = urljoin(url, location)
            continue
        return resp
    raise UnsafeUrl("too many redirects")


def _read_limited(resp: requests.Response) -> bytes:
    chunks, total = [], 0
    for chunk in resp.iter_content(64 * 1024):
        total += len(chunk)
        if total > MAX_BYTES:
            break
        chunks.append(chunk)
    resp.close()
    return b"".join(chunks)


def _robots_allowed(url: str) -> bool:
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        resp = _get(robots_url)
        if resp.status_code >= 400:
            resp.close()
            return True
        parser = urllib.robotparser.RobotFileParser()
        parser.parse(_read_limited(resp).decode("utf-8", errors="replace").splitlines())
        return parser.can_fetch(USER_AGENT, url)
    except (requests.RequestException, UnsafeUrl):
        return True


_GITHUB_RE = re.compile(r"^https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?(?:/.*)?$", re.IGNORECASE)


def _github(url: str) -> Fetched | None:
    m = _GITHUB_RE.match(url)
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    api = f"https://api.github.com/repos/{owner}/{repo}"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
    if config.GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {config.GITHUB_TOKEN}"
    info = requests.get(api, headers=headers, timeout=TIMEOUT)
    if info.status_code == 404:
        return Fetched(url, "github", "repository not found or private")
    if info.status_code == 403:
        return Fetched(url, "github", "GitHub rate limit reached (add GITHUB_TOKEN)")
    info.raise_for_status()
    meta = info.json()
    parts = [f"Repository: {meta.get('full_name')}", f"Description: {meta.get('description') or '-'}",
             f"Default branch: {meta.get('default_branch')}", f"Last push: {meta.get('pushed_at')}"]

    readme = requests.get(f"{api}/readme", headers={**headers, "Accept": "application/vnd.github.raw"}, timeout=TIMEOUT)
    if readme.status_code == 200:
        parts.append("README:\n" + readme.text[:20_000])

    contents = requests.get(f"{api}/contents", headers=headers, timeout=TIMEOUT)
    if contents.status_code == 200 and isinstance(contents.json(), list):
        entries = contents.json()
        parts.append("Top-level files: " + ", ".join(
            f"{e['name']}{'/' if e['type'] == 'dir' else ''}" for e in entries[:80]))
        docs = [e for e in entries if e["type"] == "file"
                and re.search(r"\.(md|txt)$", e["name"], re.I) and not e["name"].lower().startswith("readme")][:3]
        for doc in docs:
            raw = requests.get(doc["download_url"], headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
            if raw.status_code == 200:
                parts.append(f"{doc['name']}:\n{raw.text[:6_000]}")
    return Fetched(url, "github", "ok", title=meta.get("full_name"), content="\n\n".join(parts)[:MAX_TEXT_CHARS])


def _web(url: str) -> Fetched:
    if not _robots_allowed(url):
        return Fetched(url, "web", "blocked by the site's robots.txt")
    resp = _get(url, headers={"Accept": "text/html,text/plain,text/markdown;q=0.9,*/*;q=0.1"})
    if resp.status_code in (401, 403):
        resp.close()
        return Fetched(url, "web", "login required or access denied")
    if resp.status_code >= 400:
        resp.close()
        return Fetched(url, "web", f"HTTP {resp.status_code}")
    ctype = resp.headers.get("Content-Type", "").lower()
    raw = _read_limited(resp)
    if "html" in ctype:
        soup = BeautifulSoup(raw, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "form"]):
            tag.decompose()
        title = soup.title.get_text(strip=True) if soup.title else None
        text = re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True))
        return Fetched(url, "web", "ok", title=title, content=text[:MAX_TEXT_CHARS])
    if ctype.startswith("text/") or "json" in ctype or "markdown" in ctype:
        return Fetched(url, "web", "ok", content=raw.decode("utf-8", errors="replace")[:MAX_TEXT_CHARS])
    return Fetched(url, "web", f"unsupported content type ({ctype or 'unknown'})")


def fetch(url: str, allowed_domains: list[str]) -> Fetched:
    reason = classify(url, allowed_domains)
    if reason:
        return Fetched(url, "skipped", reason)
    try:
        check_public(url)
        return _github(url) or _web(url)
    except UnsafeUrl as exc:
        return Fetched(url, "skipped", str(exc))
    except requests.RequestException as exc:
        return Fetched(url, "web", f"fetch failed: {type(exc).__name__}")
