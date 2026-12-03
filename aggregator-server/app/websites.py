"""Website sources: watch a site's news for new posts, read each post and the PDFs it links to.

Two ways to collect:
- "server": the server checks the site itself (RSS feed, news list). Used when the site allows it.
- "phone":  the site blocks automated visitors (e.g. a Cloudflare bot check). You tap "Check" in the
            app, the page opens in the app's browser in front of you, and the app sends the pages you
            are looking at to the server. Nothing tries to get around the site's protection.

Site adapters know where a site keeps its news and which part of a page is the article.
Unknown sites get a generic adapter (RSS if the page advertises one, else headline links).
"""

from __future__ import annotations

import io
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from . import links

log = logging.getLogger("websites")

LIST_MAX_BYTES = 8_000_000      # news archives can be one big page
PAGE_MAX_BYTES = 3_000_000
PDF_MAX_BYTES = 10_000_000
PDF_MAX_PAGES = 12
PDF_MAX_CHARS = 8_000
MAX_ATTACHMENTS = 3
MAX_BODY_CHARS = 30_000
POLITE_DELAY = 1.0              # seconds between page requests to the same site
CHALLENGE_MARKERS = ("just a moment", "performing security verification", "checking your browser",
                     "enable javascript and cookies", "cf-chl", "attention required")


class SiteBlocked(RuntimeError):
    """The site refuses automated visitors (bot check / 403)."""


@dataclass
class Post:
    external_id: str
    url: str
    title: str
    published_at: datetime | None = None

    def as_dict(self) -> dict:
        return {"external_id": self.external_id, "url": self.url, "title": self.title,
                "published_at": self.published_at.isoformat() if self.published_at else None}


@dataclass
class Article:
    title: str
    text: str
    attachments: list[tuple[str, str]] = field(default_factory=list)   # (name, url)
    links: list[str] = field(default_factory=list)


# ---------- fetching ----------

def _download(url: str, limit: int, accept: str = "text/html,application/xhtml+xml,*/*;q=0.5") -> requests.Response:
    resp = links._get(url, headers={"Accept": accept})
    resp._limited_body = b""  # type: ignore[attr-defined]
    chunks, total = [], 0
    for chunk in resp.iter_content(64 * 1024):
        total += len(chunk)
        if total > limit:
            break
        chunks.append(chunk)
    resp.close()
    resp._limited_body = b"".join(chunks)  # type: ignore[attr-defined]
    return resp


def looks_like_challenge(status: int, html: bytes | str) -> bool:
    head = (html[:20000].decode("utf-8", "replace") if isinstance(html, bytes) else html[:20000]).lower()
    return status in (403, 429, 503) and any(m in head for m in CHALLENGE_MARKERS) or (
        "<title>just a moment" in head)


def get_html(url: str, limit: int = PAGE_MAX_BYTES) -> str:
    if not links._robots_allowed(url):
        raise SiteBlocked("the site's robots.txt does not allow this page")
    resp = _download(url, limit)
    body = resp._limited_body  # type: ignore[attr-defined]
    if looks_like_challenge(resp.status_code, body):
        raise SiteBlocked("the site shows a bot check to automated visitors")
    if resp.status_code in (401, 403):
        raise SiteBlocked(f"the site refused access (HTTP {resp.status_code})")
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} for {url}")
    resp.encoding = resp.encoding or "utf-8"
    return body.decode(resp.encoding if resp.encoding.lower() != "iso-8859-1" else "utf-8", errors="replace")


def pdf_text(url: str) -> str | None:
    """Text of a PDF (first pages, capped). None if it can't be read."""
    from pypdf import PdfReader

    try:
        resp = _download(url, PDF_MAX_BYTES, accept="application/pdf,*/*;q=0.5")
        data = resp._limited_body  # type: ignore[attr-defined]
        if resp.status_code >= 400 or not data.startswith(b"%PDF"):
            return None
        reader = PdfReader(io.BytesIO(data))
        parts, total = [], 0
        for page in reader.pages[:PDF_MAX_PAGES]:
            t = page.extract_text() or ""
            parts.append(t)
            total += len(t)
            if total > PDF_MAX_CHARS:
                break
        text = re.sub(r"[ \t]+", " ", "\n".join(parts))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if len(reader.pages) > PDF_MAX_PAGES or len(text) > PDF_MAX_CHARS:
            text = text[:PDF_MAX_CHARS] + f"\n[... document continues, {len(reader.pages)} pages in total]"
        return text or None
    except Exception as exc:  # noqa: BLE001 - a broken PDF must not stop the sync
        log.info("could not read PDF %s: %s", url, exc)
        return None


# ---------- article extraction ----------

_BLOCK_TAGS = ["p", "li", "pre", "blockquote", "h2", "h3", "h4", "h5", "tr"]
_DOC_RE = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|odt)(\?|#|$)", re.I)


_BREAK_AFTER = ["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol", "blockquote", "pre"]


def _block_text(root) -> str:
    """Text with line breaks only between blocks, so inline links stay inside their sentence."""
    for br in root.find_all("br"):
        br.replace_with("\n")
    for el in root.find_all(_BREAK_AFTER):
        el.append("\n")
    for cell in root.find_all(["td", "th"]):
        cell.append(" ")
    return _clean_lines(root.get_text(""))


def _clean_lines(text: str) -> str:
    lines = [re.sub(r"[ \t\xa0]+", " ", ln).strip() for ln in text.splitlines()]
    out = "\n".join(ln for ln in lines if ln)
    return re.sub(r"\n{3,}", "\n\n", out)


def main_content(soup: BeautifulSoup):
    """Readability-style: the element that directly holds the most paragraph text with few links."""
    for t in soup(["script", "style", "noscript", "nav", "header", "footer", "form", "iframe", "svg"]):
        t.decompose()
    scores: dict[int, float] = {}
    elems: dict[int, object] = {}

    def credit(el, amount):
        if el is None or getattr(el, "name", None) in (None, "[document]", "html"):
            return
        scores[id(el)] = scores.get(id(el), 0) + amount
        elems[id(el)] = el

    for block in soup.find_all(_BLOCK_TAGS):
        n = len(block.get_text(" ", strip=True))
        if n < 25:
            continue
        credit(block.parent, n)
        if block.parent is not None:
            credit(block.parent.parent, n / 2)
    for el in soup.find_all(["div", "td", "section", "article", "main"]):   # text directly inside
        direct = " ".join(s.strip() for s in el.find_all(string=True, recursive=False) if s.strip())
        if len(direct) >= 40:
            credit(el, len(direct))
    best, best_score = None, 0.0
    for key, score in scores.items():
        el = elems[key]
        text_len = len(el.get_text(" ", strip=True)) or 1
        link_len = sum(len(a.get_text(" ", strip=True)) for a in el.find_all("a"))
        score *= (1 - min(link_len / text_len, 1)) ** 2
        if score > best_score:
            best, best_score = el, score
    return best or soup.body or soup


def extract_article(html: str, url: str, selector: str | None = None, remove: list[str] | None = None,
                    title: str | None = None) -> Article:
    soup = BeautifulSoup(html, "html.parser")
    page_title = soup.title.get_text(" ", strip=True) if soup.title else ""
    root = soup.select_one(selector) if selector else None
    if root is not None:
        for sel in remove or []:
            for x in root.select(sel):
                x.decompose()
        for t in root(["script", "style", "noscript", "form", "iframe"]):
            t.decompose()
    else:
        root = main_content(soup)
    attachments, seen, found_links = [], set(), []
    for a in root.find_all("a", href=True):
        href = urljoin(url, a["href"].strip())
        if not href.startswith(("http://", "https://")) or href in seen:
            continue
        seen.add(href)
        if _DOC_RE.search(href):
            attachments.append((a.get_text(" ", strip=True) or href.rsplit("/", 1)[-1], href))
        else:
            found_links.append(href)
    text = _block_text(root)
    heading = root.find(["h1", "h2"])
    final_title = title or (heading.get_text(" ", strip=True) if heading else "") or page_title.split("|")[0].strip()
    return Article(title=final_title, text=text, attachments=attachments, links=found_links)


def compose_body(post: Post, article: Article, site_name: str, read_pdfs: bool = True) -> tuple[str, list[str]]:
    """Item text for the AI: title, article, and the text of up to 3 attached documents."""
    parts = [f"{article.title or post.title}", f"Website: {site_name}", "", article.text]
    notes = []
    for name, href in article.attachments[:MAX_ATTACHMENTS]:
        if not read_pdfs or not href.lower().split("?")[0].endswith(".pdf"):
            parts.append(f"\nAttached document: {name} ({href}) - not read")
            continue
        try:
            text = pdf_text(href)
        except links.UnsafeUrl:
            text = None
        if text:
            parts.append(f"\n--- Attached document: {name} ({href}) ---\n{text}")
        else:
            parts.append(f"\nAttached document: {name} ({href}) - no readable text (probably a scan)")
            notes.append(href)
        time.sleep(POLITE_DELAY)
    for name, href in article.attachments[MAX_ATTACHMENTS:]:
        parts.append(f"Attached document: {name} ({href})")
    return "\n".join(parts)[:MAX_BODY_CHARS], notes


# ---------- adapters ----------

def _id_from(url: str, pattern: str) -> str | None:
    m = re.search(pattern, url)
    return m.group(1) if m else None


def _parse_rss(xml_bytes: bytes, base: str) -> list[Post]:
    posts = []
    root = ET.fromstring(xml_bytes)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for it in root.findall(".//item"):
        link = (it.findtext("link") or "").strip()
        title = (it.findtext("title") or "").strip()
        when = None
        if it.findtext("pubDate"):
            try:
                when = parsedate_to_datetime(it.findtext("pubDate"))
            except (TypeError, ValueError):
                pass
        if link:
            posts.append(Post(it.findtext("guid") or link, urljoin(base, link), title, when))
    for e in root.findall(".//a:entry", ns):
        link_el = e.find("a:link", ns)
        link = link_el.get("href") if link_el is not None else ""
        when = None
        for tag in ("a:published", "a:updated"):
            if e.findtext(tag, namespaces=ns):
                try:
                    when = datetime.fromisoformat(e.findtext(tag, namespaces=ns).replace("Z", "+00:00"))
                except ValueError:
                    pass
                break
        if link:
            posts.append(Post(e.findtext("a:id", namespaces=ns) or link, urljoin(base, link),
                              (e.findtext("a:title", namespaces=ns) or "").strip(), when))
    return posts


class Adapter:
    name = "website"
    mode = "server"
    content_selector: str | None = None
    remove: list[str] = []

    def __init__(self, start_url: str):
        self.start_url = start_url
        self.host = urlparse(start_url).netloc.lower().removeprefix("www.")

    # where the phone should open the site (phone mode)
    @property
    def capture_url(self) -> str:
        return self.start_url

    def display_name(self) -> str:
        return self.host

    def list_posts(self, backfill: bool) -> list[Post]:
        html = get_html(self.start_url, LIST_MAX_BYTES)
        return self.parse_list(html, self.start_url, try_feed=True)

    def parse_list(self, html: str, base_url: str, try_feed: bool = False) -> list[Post]:
        soup = BeautifulSoup(html, "html.parser")
        if try_feed:
            feed = soup.find("link", attrs={"type": re.compile(r"(rss|atom)\+xml")})
            if feed and feed.get("href"):
                try:
                    resp = _download(urljoin(base_url, feed["href"]), LIST_MAX_BYTES,
                                     accept="application/rss+xml,application/atom+xml,text/xml")
                    posts = _parse_rss(resp._limited_body, base_url)  # type: ignore[attr-defined]
                    if posts:
                        return posts
                except (ET.ParseError, requests.RequestException, links.UnsafeUrl):
                    pass
        root = main_content(BeautifulSoup(html, "html.parser"))
        posts, seen = [], set()
        for a in (root.find_all("a", href=True) if root else []) or soup.find_all("a", href=True):
            href = urljoin(base_url, a["href"]).split("#")[0]
            text = a.get_text(" ", strip=True)
            if (len(text) >= 20 and href not in seen and href.startswith("http")
                    and urlparse(href).netloc.lower().removeprefix("www.") == self.host):
                seen.add(href)
                posts.append(Post(href, href, text))
        return posts

    def extract(self, html: str, url: str, title: str | None = None) -> Article:
        return extract_article(html, url, self.content_selector, self.remove, title)


class UniPlovdiv(Adapter):
    """uni-plovdiv.bg: RSS of the latest news; the full archive is one long list for the first import.
    The Bulgarian news is used even when the English page is given (it has far more)."""
    name = "uni-plovdiv"
    content_selector = "div.pagesContainer div.page"
    remove = [".pathApplet"]
    _ID = r"/news/news/(\d+)"

    def display_name(self) -> str:
        return "Plovdiv University news (uni-plovdiv.bg)"

    def _norm(self, url: str) -> str:
        nid = _id_from(url, self._ID)
        return f"https://uni-plovdiv.bg/news/news/{nid}/" if nid else url

    def list_posts(self, backfill: bool) -> list[Post]:
        posts: dict[str, Post] = {}
        resp = _download("https://uni-plovdiv.bg/rss/", LIST_MAX_BYTES, accept="application/rss+xml,text/xml")
        if resp.status_code < 400:
            for p in _parse_rss(resp._limited_body, "https://uni-plovdiv.bg/"):  # type: ignore[attr-defined]
                nid = _id_from(p.url, self._ID)
                if nid:
                    posts[nid] = Post(f"news:{nid}", self._norm(p.url), p.title, p.published_at)
        if backfill or not posts:
            time.sleep(POLITE_DELAY)
            html = get_html("https://uni-plovdiv.bg/news/all/", LIST_MAX_BYTES)
            for p in self.parse_list(html, "https://uni-plovdiv.bg/news/all/"):
                posts.setdefault(p.external_id.split(":", 1)[1], p)
        return sorted(posts.values(), key=lambda p: p.published_at or datetime.min.replace(tzinfo=timezone.utc),
                      reverse=True)

    def parse_list(self, html: str, base_url: str, try_feed: bool = False) -> list[Post]:
        soup = BeautifulSoup(html, "html.parser")
        out, seen = [], set()
        for a in soup.find_all("a", href=True):
            nid = _id_from(a["href"], self._ID)
            text = a.get_text(" ", strip=True)
            if not nid or nid in seen or not text:
                continue
            seen.add(nid)
            when = None
            m = re.match(r"(\d{4}-\d{2}-\d{2})\s+(.*)", text)
            if m:
                when = datetime.fromisoformat(m.group(1)).replace(tzinfo=timezone.utc)
                text = m.group(2)
            out.append(Post(f"news:{nid}", self._norm(urljoin(base_url, a["href"])), text, when))
        return out


class FmiPlovdiv(Adapter):
    """fmi-plovdiv.org: shows a bot check to automated visitors, so pages come from the phone."""
    name = "fmi-plovdiv"
    mode = "phone"
    _ID = r"newsId=(\d+)"

    @property
    def capture_url(self) -> str:
        return "https://fmi-plovdiv.org/news.jsp?ln=1&id=2"

    def display_name(self) -> str:
        return "FMI news (fmi-plovdiv.org)"

    def list_posts(self, backfill: bool) -> list[Post]:
        raise SiteBlocked("this site shows a bot check to automated visitors; use Check on the phone")

    def parse_list(self, html: str, base_url: str, try_feed: bool = False) -> list[Post]:
        soup = BeautifulSoup(html, "html.parser")
        out, seen = [], set()
        for a in soup.find_all("a", href=True):
            nid = _id_from(a["href"], self._ID)
            text = a.get_text(" ", strip=True)
            if nid and len(text) >= 12 and nid not in seen and not _NAV_WORDS.match(text):
                seen.add(nid)
                out.append(Post(f"news:{nid}", f"https://fmi-plovdiv.org/news.jsp?ln=1&newsId={nid}", text))
        return out


_NAV_WORDS = re.compile(r"^\W*(предишна|следваща|назад|напред|previous|next|back|more|още|виж още)\W*$", re.I)

ADAPTERS = {"uni-plovdiv.bg": UniPlovdiv, "fmi-plovdiv.org": FmiPlovdiv}


def normalize_url(url: str) -> str:
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    p = urlparse(url)
    if not p.netloc or "." not in p.netloc:
        raise ValueError("that doesn't look like a website address")
    return url


def adapter_for(url: str) -> Adapter:
    host = urlparse(url).netloc.lower().removeprefix("www.")
    for domain, cls in ADAPTERS.items():
        if host == domain or host.endswith("." + domain):
            return cls(url)
    return Adapter(url)


def adapter_for_source(source: dict) -> Adapter:
    adapter = adapter_for(source["config"].get("start_url") or source["external_ref"])
    if source["config"].get("mode") == "phone":
        adapter.mode = "phone"
    return adapter


def probe(url: str) -> tuple[Adapter, str, str | None]:
    """Pick the adapter and mode for a new site. Returns (adapter, mode, note)."""
    adapter = adapter_for(url)
    if adapter.mode == "phone":
        return adapter, "phone", "this site blocks automated visitors"
    try:
        links.check_public(url)
        get_html(adapter.start_url, PAGE_MAX_BYTES)
        return adapter, "server", None
    except SiteBlocked as exc:
        return adapter, "phone", str(exc)
