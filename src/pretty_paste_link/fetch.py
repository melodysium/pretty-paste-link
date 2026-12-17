"""Fetch a page's title (oEmbed for YouTube/Spotify, else og:title or <title>), cheaply, with hard limits.

Limits, because the URL comes from the clipboard and the page from anywhere: one total wall-clock deadline for the
whole request; at most max_bytes read; a linear-time parser that only looks at the start of the document; redirects
re-checked against skip_hosts and refused when they leave http(s) or reach a private address.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import unquote, quote, urlsplit

from .urls import clean_label

MAX_TITLE_CHARS = 200
_HEAD_BYTES = 65536

# Trailing " | Site", " · Site", " — Site", " – Site", " - Site". Every one is ambiguous ("Spider-Man - No Way Home",
# "Michelle Gurevich – There's No One Answer for Life"), so a suffix is only dropped when it is a known site or the URL's own brand.
_SUFFIX_RE = re.compile(r"\s+[|\u00b7\u2014\u2013-]\s+([^|\u00b7\u2014\u2013-]{1,40})$")
_KNOWN_SITES = {
    "youtube", "spotify", "wikipedia", "reddit", "github", "medium", "substack", "twitter", "x", "bluesky", "soundcloud",
    "bandcamp", "vimeo", "twitch", "stack overflow", "genius", "imgur", "tumblr", "pinterest", "linkedin", "facebook",
}


class _TitleParser(HTMLParser):
    """Collect og:title and <title>; stops caring after </head>. Linear in the input size."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.og: str | None = None
        self.title_parts: list[str] = []
        self._in_title = False
        self.done = False

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        if tag == "meta":
            a = {k.lower(): (v or "") for k, v in attrs}
            if a.get("property", "").lower() == "og:title" and a.get("content", "").strip() and self.og is None:
                self.og = a["content"]
        elif tag == "title":
            self._in_title = True
        elif tag == "body":
            self.done = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "head":
            self.done = True

    def handle_data(self, data):
        if self._in_title and not self.done:
            self.title_parts.append(data)


def extract_title(document: str) -> str | None:
    parser = _TitleParser()
    try:
        # feed in slices so a hostile document can't keep us parsing after the head is over
        for i in range(0, min(len(document), _HEAD_BYTES * 2), 4096):
            parser.feed(document[i:i + 4096])
            if parser.done:
                break
    except Exception:
        pass
    text = parser.og or " ".join("".join(parser.title_parts).split())
    text = " ".join(text.split())
    return clean_label(text, MAX_TITLE_CHARS) or None


def clean_title(title: str, brand: str | None = None) -> str:
    """Drop one trailing site-name decoration: 'Foo bar - YouTube' -> 'Foo bar'."""
    stripped = title.strip()
    m = _SUFFIX_RE.search(stripped)
    if m:
        site = m.group(1).strip().casefold()
        if site in _KNOWN_SITES or (brand and site == brand.casefold()):
            stripped = stripped[: m.start()].strip()
    return stripped or title


def _norm_host(host: str) -> str:
    """Lowercase, punycode, no trailing dot: so 'Wiki.Corp.com.' and 'wiki.corp.com' compare equal.

    IDNA runs first because it turns the alternate full stops (U+3002, U+FF0E, U+FF61) into ASCII dots, which
    must then be stripped like any other trailing dot ('localhost\u3002' connects to localhost).
    """
    host = host.strip().lower()
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        pass
    return host.rstrip(".")


def _url_host(url: str) -> str:
    """The host the way urllib will connect to it: urlsplit leaves '%31%32%37.0.0.1' encoded, urllib decodes it first.
    Every check below goes through this one parse, so they cannot disagree with the connection."""
    return unquote(urlsplit(url).hostname or "")


def host_skipped(url: str, patterns: list[str]) -> bool:
    """fnmatch against the normalized hostname; '*.corp.com' also covers 'corp.com' itself."""
    host = _norm_host(_url_host(url))
    for p in patterns:
        p = _norm_host(p)
        if fnmatch.fnmatch(host, p) or (p.startswith("*.") and host == p[2:]):
            return True
    return False


def is_private_host(host: str) -> bool:
    """Anything that isn't a public global address by its spelling: local names, and every way to write a private,
    loopback, link-local, CGNAT or reserved IPv4/IPv6 address, including the short, decimal, hex and octal forms that
    browsers and sockets accept ('127.1', '2130706433', '0x7f.0.0.1', '0177.0.0.1'). No DNS lookups are made."""
    host = _norm_host(host.strip("[]"))
    if host == "" or host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
        return True
    ip = None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(host))   # accepts the legacy numeric spellings
        except OSError:
            return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not ip.is_global or ip.is_multicast


def _allowed(url: str, skip: list[str]) -> bool:
    try:
        parts = urlsplit(url)
        _ = parts.hostname
    except ValueError:   # e.g. an unterminated IPv6 bracket in a redirect target: refuse quietly
        return False
    if "%" in parts.netloc:   # no real host needs percent-escapes, and they are how parsers get fooled
        return False
    return parts.scheme in ("http", "https") and not host_skipped(url, skip) and not is_private_host(_url_host(url))


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 3

    def __init__(self, skip: list[str]):
        self.skip = skip

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed(newurl, self.skip):
            raise urllib.error.URLError(f"redirect to a disallowed target refused: {urlsplit(newurl).hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass(frozen=True)
class Page:
    title: str
    author: str | None = None   # channel / uploader when the site says (oEmbed)
    via: str = "html"           # "oembed" | "html"


# Sites whose HTML is useless to a plain GET (JS-rendered or consent walls) but which publish oEmbed.
_OEMBED = (
    (lambda h: h == "youtu.be" or h.endswith(".youtube.com") or h == "youtube.com", "https://www.youtube.com/oembed?format=json&url={}"),
    (lambda h: h == "spotify.com" or h.endswith(".spotify.com"), "https://open.spotify.com/oembed?url={}"),
)


def _get(url: str, cfg: dict, accept: str, deadline: float) -> tuple[str, bytes] | None:
    fc = cfg["fetch"]
    skip = fc["skip_hosts"]
    if not _allowed(url, skip):
        return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _CheckedRedirects(skip))   # no proxies: the checks above must describe where we connect
    req = urllib.request.Request(url, headers={"User-Agent": fc["user_agent"], "Accept": accept, "Accept-Language": "en"})
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        with opener.open(req, timeout=remaining) as resp:
            ctype = resp.headers.get("Content-Type", "")
            chunks, total = [], 0
            while total < fc["max_bytes"] and time.monotonic() < deadline:
                chunk = resp.read(min(16384, fc["max_bytes"] - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if b"</head>" in chunk.lower():   # everything we want is in the head
                    break
            return ctype, b"".join(chunks)
    except Exception:
        return None


def fetch_page(url: str, cfg: dict) -> Page | None:
    """Title (and author, via oEmbed) for a public URL; None when unreachable, disallowed or opaque to a plain GET."""
    fc = cfg["fetch"]
    if not _allowed(url, fc["skip_hosts"]):
        return None
    deadline = time.monotonic() + fc["timeout_seconds"]   # one budget for the oEmbed attempt and the HTML fallback together
    host = (urlsplit(url).hostname or "").lower()
    for matches, template in _OEMBED:
        if matches(host):
            got = _get(template.format(quote(url, safe="")), cfg, "application/json", deadline)
            if got:
                try:
                    data = json.loads(got[1])
                    if isinstance(data, dict) and isinstance(data.get("title"), str) and data["title"].strip():
                        author = data.get("author_name") if isinstance(data.get("author_name"), str) else None
                        return Page(clean_label(data["title"], MAX_TITLE_CHARS), clean_label(author, 80) if author else None, "oembed")
                except ValueError:
                    pass
    got = _get(url, cfg, "text/html,*/*;q=0.5", deadline)
    if not got or not ("html" in got[0] or "xml" in got[0]):
        return None
    title = extract_title(got[1].decode("utf-8", errors="replace"))
    return Page(title, via="html") if title else None


def fetch_title(url: str, cfg: dict) -> str | None:
    page = fetch_page(url, cfg)
    return page.title if page else None
