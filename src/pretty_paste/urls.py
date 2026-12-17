"""URL handling: recognise a clipboard URL, guess a display label from it, build the Markdown link.

Everything here is pure (no I/O) so it is instant and unit-testable.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

# --------------------------------------------------------------------------- recognising URLs

_URL_RE = re.compile(r"^https?://[^\s<>]+$", re.IGNORECASE)


def parse_clipboard_url(text: str) -> str | None:
    """Return the URL if the whole clipboard is a single http(s) URL, else None.

    Tolerates surrounding whitespace and a wrapping <...> (as Discord/CommonMark autolinks use).
    """
    if not text:
        return None
    candidate = text.strip()
    if candidate.startswith("<") and candidate.endswith(">"):
        candidate = candidate[1:-1]
    if not _URL_RE.match(candidate):
        return None
    try:
        parts = urlsplit(candidate)
    except ValueError:  # e.g. "http://[abc" (invalid IPv6 literal)
        return None
    if not parts.netloc:
        return None
    return candidate


# --------------------------------------------------------------------------- label heuristics


@dataclass(frozen=True)
class Guess:
    label: str
    # "readable": derived from words actually present in the URL (slug, filename, ticket key).
    # "opaque": URL carried no words; label is a generic site/kind description.
    quality: str


_DROP_EXTENSIONS = {"html", "htm", "php", "aspx", "asp", "jsp", "png", "jpg", "jpeg", "gif", "webp", "svg", "mp4", "mov", "webm"}
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_HASH_RE = re.compile(r"^[0-9a-f]{7,40}$", re.IGNORECASE)
_SMALL_WORDS = {"a", "an", "and", "are", "as", "at", "but", "by", "for", "from", "in", "is", "of", "on", "or", "the", "to", "with"}


def _segments(path: str) -> list[str]:
    return [unquote(s) for s in path.split("/") if s]


def looks_opaque(segment: str) -> bool:
    """True for ids that carry no words: numbers, uuids, hashes, base62 blobs like 6z9vNQEWDkAmAKTNi1ulDZ."""
    if not segment:
        return True
    if segment.isdigit():
        return True
    if _UUID_RE.match(segment) or (_HASH_RE.match(segment) and any(c.isdigit() for c in segment) and any(c.isalpha() for c in segment)):
        return True
    if len(segment) >= 8 and re.fullmatch(r"[A-Za-z0-9_-]+", segment):
        digits = sum(c.isdigit() for c in segment)
        # real slugs use hyphen/underscore word separators and few digits; ids are dense in digits
        has_sep = "-" in segment or "_" in segment
        if digits >= 2 and not has_sep:
            return True
        if digits >= 3 and digits / len(segment) > 0.15 and has_sep and segment.count("-") + segment.count("_") <= 2:
            return True
    return False


def _strip_extension(segment: str) -> str:
    stem, dot, ext = segment.rpartition(".")
    if dot and stem and ext.lower() in _DROP_EXTENSIONS:
        return stem
    return segment


def humanize_segment(segment: str, case: str = "preserve") -> str:
    """Turn a slug/filename into words. case: 'preserve' | 'title'."""
    segment = _strip_extension(segment)
    words_text = re.sub(r"[-_+]+", " ", segment).strip()
    if case == "title":
        out = []
        for i, w in enumerate(words_text.split()):
            if w.islower() and (i == 0 or w not in _SMALL_WORDS):
                w = w[:1].upper() + w[1:]
            out.append(w)
        return " ".join(out)
    return words_text


def site_name(host: str) -> str:
    """Hostname without 'www.' (kept whole: 'open.spotify.com' stays itself when nothing better is known)."""
    host = host.lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def _brand(host: str) -> str:
    """Short brand-ish name: 'open.spotify.com' -> 'spotify', 'xkcd.com' -> 'xkcd', 'youtu.be' -> 'youtube'."""
    host = site_name(host)
    if host in ("youtu.be",) or host.endswith("youtube.com"):
        return "YouTube"
    labels = host.split(".")
    if len(labels) >= 2:
        # drop public suffix (naively the last label) then take the last remaining one
        core = labels[-2] if len(labels[-1]) >= 2 else labels[-1]
        if len(labels) >= 3 and labels[-2] in ("co", "com", "org", "net", "gov", "ac"):
            core = labels[-3]
        return core
    return host


def brand_of(url: str) -> str:
    return _brand(urlsplit(url).netloc)


# Per-site structural rules. Each returns a Guess or None. Order matters (first hit wins).
def _site_guess(host: str, segs: list[str], case: str) -> Guess | None:
    h = site_name(host)
    brand = _brand(h)

    # YouTube
    if h == "youtu.be" or h.endswith("youtube.com"):
        if h.endswith("youtube.com") and segs and segs[0] == "playlist":
            return Guess("YouTube playlist", "opaque")
        if h.endswith("youtube.com") and segs and segs[0] == "shorts":
            return Guess("YouTube short", "opaque")
        return Guess("YouTube video", "opaque")

    # Spotify: /track/<id>, /album/<id>, /playlist/<id>, /artist/<id>
    if h.endswith("spotify.com") and segs:
        kind = segs[0] if segs[0] in {"track", "album", "playlist", "artist", "episode", "show"} else None
        if kind:
            return Guess(f"Spotify {kind}", "opaque")

    # GitHub: /owner/repo/(pull|issues)/N, /owner/repo
    if h == "github.com" and len(segs) >= 2:
        repo = segs[1]
        if len(segs) >= 4 and segs[2] in ("pull", "issues") and segs[3].isdigit():
            return Guess(f"{repo} {'PR' if segs[2] == 'pull' else 'issue'} {segs[3]}", "readable")
        if len(segs) == 2:
            return Guess(repo, "readable")

    # Bitbucket Cloud: /workspace/repo/pull-requests/N
    if h == "bitbucket.org" and len(segs) >= 4 and segs[2] == "pull-requests" and segs[3].isdigit():
        return Guess(f"{segs[1]} PR {segs[3]}", "readable")

    # Jira: /browse/KEY-123
    if "atlassian.net" in h and len(segs) >= 2 and segs[-2] == "browse":
        return Guess(segs[-1], "readable")

    # Confluence: /wiki/spaces/SPACE/pages/<id>/Page+Title
    if "atlassian.net" in h and "pages" in segs:
        i = segs.index("pages")
        if len(segs) > i + 2:
            return Guess(humanize_segment(segs[-1], case), "readable")

    return None


def heuristic_guess(url: str, case: str = "preserve") -> Guess:
    """Best instant guess at a display label, using only the URL itself."""
    g = _heuristic_guess(url, case)
    return Guess(clean_label(g.label), g.quality)


def _heuristic_guess(url: str, case: str) -> Guess:
    parts = urlsplit(url)
    segs = _segments(parts.path)
    host = parts.netloc

    site = _site_guess(host, segs, case)
    if site:
        return site

    if not segs:
        return Guess(site_name(host), "opaque")

    last = segs[-1]
    if looks_opaque(last):
        brand = _brand(host)
        if last.isdigit():
            # e.g. xkcd.com/3338/ -> "xkcd 3338"
            return Guess(f"{brand} {last}", "opaque")
        if len(segs) >= 2 and not looks_opaque(segs[-2]):
            return Guess(f"{brand} {humanize_segment(segs[-2], case)}", "opaque")
        return Guess(site_name(host), "opaque")

    return Guess(humanize_segment(last, case), "readable")


# --------------------------------------------------------------------------- label hygiene

MAX_LABEL_CHARS = 100
# Bidi controls, zero-width space/joiner-ish marks and BOM: invisible, and some reorder surrounding text.
_INVISIBLE = set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A)) | {0x200B, 0x200C, 0x200E, 0x200F, 0x2060, 0xFEFF, 0x061C}


def clean_label(text: str, max_chars: int = MAX_LABEL_CHARS) -> str:
    """Make untrusted label text (URL segments, page titles, model output) safe to paste into one line.

    Control characters (newlines, NUL, ESC, ...) become spaces; bidi and zero-width characters are dropped;
    whitespace is collapsed; the result is capped. U+200D (joiner) is kept so emoji sequences survive.
    """
    out = []
    for ch in text:
        cp = ord(ch)
        if cp in _INVISIBLE:
            continue
        out.append(" " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch)
    cleaned = " ".join("".join(out).split())
    return cleaned[:max_chars].rstrip()


def is_simple_text(text: str) -> bool:
    """True when each code point is exactly one arrow-key step.

    Combining marks, variation selectors, joiners, tag sequences, skin tones, regional indicators and line breaks can merge
    with their neighbours into a single grapheme, and the counting here is only approximate for them. We never guess about
    those: the caller declines to move the caret over text that isn't simple.
    """
    for ch in text:
        cp = ord(ch)
        if (unicodedata.category(ch) in ("Mn", "Mc", "Me", "Cc", "Cf", "Cs", "Co") or 0xFE00 <= cp <= 0xFE0F
                or 0x1F3FB <= cp <= 0x1F3FF or 0x1F1E6 <= cp <= 0x1F1FF or 0xE0020 <= cp <= 0xE007F):
            return False
    return True


# --------------------------------------------------------------------------- tracking parameters

# Only these are ever removed (plus `utm_*`, a well-known family). Anything not named here (publication ids, page numbers, timestamps `t=`,
# signed-URL parts, `v=`, `list=`, ...) stays, because removing a parameter a site needs breaks the link.
_TRACKING_EXACT = {
    "fbclid", "gclid", "dclid", "gbraid", "wbraid", "msclkid", "yclid", "igshid", "mc_cid", "mc_eid",
    "_hsenc", "_hsmi", "mkt_tok", "ref_src",
}
# Generic names that are only tracking on particular sites: host suffix -> parameter names.
_TRACKING_BY_HOST = {
    "youtube.com": {"si"}, "youtu.be": {"si"}, "spotify.com": {"si"},
}
# If any of these appear the URL is probably signed/expiring (e.g. Discord CDN, S3): never touch it.
_SIGNATURE_HINTS = {
    "sig", "signature", "hm", "token", "expires", "se", "sp", "policy", "key-pair-id", "x-amz-signature",
    "x-amz-credential", "x-amz-security-token", "x-goog-signature", "x-goog-credential",
}


def strip_tracking(url: str, extra: tuple[str, ...] = ()) -> str:
    """Remove allow-listed tracking parameters, leaving every other byte of the URL exactly as it was."""
    parts = urlsplit(url)
    if not parts.query:
        return url
    if ";" in parts.query:   # legacy ';' separators: we can't tell which pair a ';' belongs to, so don't touch anything
        return url
    pairs = parts.query.split("&")
    names = [p.split("=", 1)[0].lower() for p in pairs]
    if any(n in _SIGNATURE_HINTS for n in names):
        return url
    host = (parts.hostname or "").lower()
    host_names: set[str] = set()
    for suffix, params in _TRACKING_BY_HOST.items():
        if host == suffix or host.endswith("." + suffix):
            host_names |= params
    extra_l = {e.lower() for e in extra}
    keep = [p for p, n in zip(pairs, names)
            if not (n.startswith("utm_") or n in _TRACKING_EXACT or n in host_names or n in extra_l)]
    if len(keep) == len(pairs):
        return url
    keep = [p for p in keep if p != ""]   # we changed the query anyway: don't leave a dangling '&'

    head, _, frag = url.partition("#")
    base = head.split("?", 1)[0]
    return base + ("?" + "&".join(keep) if keep else "") + ("#" + frag if frag or "#" in url else "")


# --------------------------------------------------------------------------- Markdown

def _escape_label(label: str) -> str:
    # Brackets and backslashes can break out of link text; a backtick can swallow the rest of the line into a code span
    # and `<` can open raw HTML in renderers that allow it.
    return re.sub(r"([\\\[\]`<])", r"\\\1", label)


def _safe_destination(url: str) -> str:
    """Make a URL safe to place inside ( ... ) of a Markdown inline link."""
    # A backslash before punctuation is an escape in CommonMark (even inside <...>), so `a\_b` would render as `a_b`.
    url = url.replace(" ", "%20").replace("<", "%3C").replace(">", "%3E").replace("\\", "%5C")
    # Balanced parentheses are legal in CommonMark; unbalanced ones are not.
    depth = 0
    out = []
    for ch in url:
        if ch == "(":
            depth += 1
            out.append(ch)
        elif ch == ")":
            if depth == 0:
                out.append("%29")
            else:
                depth -= 1
                out.append(ch)
        else:
            out.append(ch)
    if depth:  # unmatched '(' left over: encode them all, simplest correct fix
        return url.replace("(", "%28").replace(")", "%29")
    return "".join(out)


@dataclass(frozen=True)
class Link:
    text: str            # the Markdown, e.g. "[label](https://example.com)"
    label_len: int       # graphemes in the label as written (after escaping)
    tail_len: int        # graphemes from the end of the label to the end of the link: "](dest)"
    label_exact: bool = True   # label_len is exact (see is_simple_text)
    tail_exact: bool = True    # tail_len is exact


def build_link(label: str, url: str, *, suppress_embed: bool = False) -> Link:
    """Build `[label](url)`. suppress_embed wraps the destination in <...> (Discord: no preview card)."""
    dest = _safe_destination(url)
    if suppress_embed:
        dest = f"<{dest}>"
    escaped = _escape_label(label)
    tail = f"]({dest})"
    return Link(f"[{escaped}{tail}", grapheme_len(escaped), grapheme_len(tail), is_simple_text(escaped), is_simple_text(tail))


# --------------------------------------------------------------------------- caret math

def grapheme_len(text: str) -> int:
    """Approximate extended grapheme cluster count (what arrow keys step over).

    Handles combining marks, variation selectors, ZWJ sequences, skin tones and regional-indicator
    pairs; good enough for URLs and short labels.
    """
    count = 0
    prev_joiner = False
    ri_run = 0
    for ch in text.replace("\r\n", "\n"):
        cp = ord(ch)
        is_ri = 0x1F1E6 <= cp <= 0x1F1FF
        extends = (
            unicodedata.combining(ch) != 0
            or unicodedata.category(ch) in ("Mn", "Mc", "Me")
            or 0xE0020 <= cp <= 0xE007F
            or 0xFE00 <= cp <= 0xFE0F
            or 0x1F3FB <= cp <= 0x1F3FF
            or cp == 0x200D
        )
        if prev_joiner:
            prev_joiner = cp == 0x200D
            continue
        if extends and count:
            prev_joiner = cp == 0x200D
            continue
        if is_ri:
            ri_run += 1
            if ri_run % 2 == 0:
                continue
        else:
            ri_run = 0
        count += 1
    return count
