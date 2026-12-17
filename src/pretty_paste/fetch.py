"""Fetch a page's title (og:title, falling back to <title>), cheaply and with a hard timeout."""

from __future__ import annotations

import fnmatch
import html
import json
import re
import urllib.request
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

_OG_RE = re.compile(r"""<meta[^>]+property\s*=\s*["']og:title["'][^>]*>""", re.IGNORECASE)
_CONTENT_RE = re.compile(r"""content\s*=\s*(["'])(.*?)\1""", re.IGNORECASE | re.DOTALL)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
# Trailing " - Site", " | Site", " · Site", " — Site" decoration.
_SITE_SUFFIX_RE = re.compile(r"\s+[\|·—–-]\s+[^|·—–-]{1,40}$")


def extract_title(document: str) -> str | None:
    m = _OG_RE.search(document)
    if m:
        c = _CONTENT_RE.search(m.group(0))
        if c and c.group(2).strip():
            return " ".join(html.unescape(c.group(2)).split())
    m = _TITLE_RE.search(document)
    if m and m.group(1).strip():
        return " ".join(html.unescape(m.group(1)).split())
    return None


def clean_title(title: str) -> str:
    """Drop one trailing site-name decoration: 'Foo bar - Example' -> 'Foo bar'."""
    stripped = _SITE_SUFFIX_RE.sub("", title).strip()
    return stripped or title


def host_skipped(url: str, patterns: list[str]) -> bool:
    host = urlsplit(url).hostname or ""
    return any(fnmatch.fnmatch(host, p) for p in patterns)


@dataclass(frozen=True)
class Page:
    title: str
    author: str | None = None   # channel / uploader when the site says (oEmbed)
    via: str = "html"           # "oembed" | "html"


# Sites whose HTML is useless to a plain GET (JS-rendered or consent walls) but which publish oEmbed.
_OEMBED = (
    (lambda h: h == "youtu.be" or h.endswith("youtube.com"), "https://www.youtube.com/oembed?format=json&url={}"),
    (lambda h: h.endswith("spotify.com"), "https://open.spotify.com/oembed?url={}"),
)


def _get(url: str, cfg: dict, accept: str) -> tuple[str, bytes] | None:
    fc = cfg["fetch"]
    req = urllib.request.Request(url, headers={"User-Agent": fc["user_agent"], "Accept": accept, "Accept-Language": "en"})
    try:
        with urllib.request.urlopen(req, timeout=fc["timeout_seconds"]) as resp:
            return resp.headers.get("Content-Type", ""), resp.read(fc["max_bytes"])
    except Exception:
        return None


def fetch_page(url: str, cfg: dict) -> Page | None:
    """Title (and author, via oEmbed) for a public URL; None when unreachable or opaque to a plain GET."""
    if host_skipped(url, cfg["fetch"]["skip_hosts"]):
        return None
    host = (urlsplit(url).hostname or "").lower()
    for matches, template in _OEMBED:
        if matches(host):
            got = _get(template.format(quote(url, safe="")), cfg, "application/json")
            if got:
                try:
                    data = json.loads(got[1])
                    if data.get("title"):
                        return Page(" ".join(str(data["title"]).split()), data.get("author_name"), "oembed")
                except ValueError:
                    pass
    got = _get(url, cfg, "text/html,*/*;q=0.5")
    if not got or not ("html" in got[0] or "xml" in got[0]):
        return None
    title = extract_title(got[1].decode("utf-8", errors="replace"))
    return Page(title, via="html") if title else None


def fetch_title(url: str, cfg: dict) -> str | None:
    page = fetch_page(url, cfg)
    return page.title if page else None
