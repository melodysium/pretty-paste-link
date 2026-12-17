"""URL handling: recognise a clipboard URL, guess a display label from it, build the Markdown link.

Everything here is pure (no I/O) so it is instant and unit-testable.
"""

from __future__ import annotations

import html.entities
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
def clean_label(text: str, max_chars: int = MAX_LABEL_CHARS) -> str:
    """Make untrusted label text (URL segments, page titles, model output) safe to paste into one line.

    Control characters (newlines, NUL, ESC, ...) become spaces; every format character (bidi controls, zero-width marks,
    soft hyphen, Unicode tag characters used for hidden text) is dropped except U+200D (emoji sequences) and U+200C (spelling in Persian and Indic scripts);
    whitespace is collapsed; the result is capped.
    """
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat == "Cf" and ch not in ("\u200d", "\u200c"):
            continue
        out.append(" " if cat in ("Cc", "Zl", "Zp") else ch)
    cleaned = " ".join("".join(out).split())
    return cleaned[:max_chars].rstrip()


# Code points that are always exactly one arrow-key step when they appear alone, and that never merge with a neighbour
# *if the neighbour is also in this set*. Deliberately an allow-list: anything else (combining marks, jamo, Thai/Lao/Indic
# vowel signs, halfwidth voiced marks, joiners, variation selectors, flags, skin tones, tags, line breaks, ...) can merge into
# a single cluster, and guessing wrong selects the user's own text.
_SIMPLE_RANGES = (
    (0x20, 0x7E),        # ASCII printable
    (0xA0, 0xAC), (0xAE, 0xFF),   # Latin-1 (no soft hyphen, no C1 controls)
    (0x100, 0x2AF),      # Latin Extended, IPA (precomposed letters; combining marks live at 0x300)
    (0x370, 0x3FF),      # Greek
    (0x400, 0x482), (0x48A, 0x52F),   # Cyrillic (0x483-0x489 are combining)
    (0x2010, 0x2027), (0x2030, 0x205E),   # general punctuation (no zero-width/bidi block)
    (0x20A0, 0x20BF),    # currency
    (0x2190, 0x23FF), (0x2500, 0x27BF),   # arrows, math, technical, box, shapes, dingbats (no VS16 needed to be one step)
    (0x3000, 0x3029), (0x3030, 0x3038), (0x3041, 0x3096), (0x30A1, 0x30FF),   # CJK punctuation, hiragana, katakana (no 3099/309A combining)
    (0x3400, 0x4DBF), (0x4E00, 0x9FFF),   # CJK ideographs
    (0xAC00, 0xD7A3),    # precomposed Hangul syllables (jamo 0x1100-0x11FF are excluded)
    (0xFF01, 0xFF5E),    # fullwidth ASCII (halfwidth katakana FF65-FF9F excluded)
    (0x1F300, 0x1F3FA), (0x1F400, 0x1F64F), (0x1F680, 0x1F6FF), (0x1F900, 0x1FAFF),   # emoji (no skin tones, no flags)
)


def is_simple_text(text: str) -> bool:
    """True only when every code point is in the allow-list above, i.e. one arrow-key step each."""
    return all(any(lo <= ord(ch) <= hi for lo, hi in _SIMPLE_RANGES) for ch in text)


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


def _is_entity(body: str) -> bool:
    return body.startswith("#") or (body + ";") in html.entities.html5


def _safe_destination(url: str) -> str:
    """Make a URL safe to place inside ( ... ) of a Markdown inline link."""
    # A backslash before punctuation is an escape in CommonMark (even inside <...>), so `a\_b` would render as `a_b`.
    url = url.replace(" ", "%20").replace("<", "%3C").replace(">", "%3E").replace("\\", "%5C")
    # Control and format characters (NUL, ESC, bidi overrides, ...) have no business in a pasted link: percent-encode them.
    url = "".join("".join(f"%{b:02X}" for b in ch.encode("utf-8")) if unicodedata.category(ch) in ("Cc", "Cf") else ch for ch in url)
    # Renderers decode entities in destinations (`&amp;` -> `&`); a literal ampersand that starts one must stay literal.
    # Only real entities (named, from the HTML5 table, or numeric): '&b;c=2' in a ';'-separated query is not one, and stays.
    url = re.sub(r"&(?=(#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]*);)", lambda m: "%26" if _is_entity(m.group(1)) else "&", url)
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


@dataclass(frozen=True)
class LabelMarkup:
    text: str       # the label as written into the Markdown (escaped)
    chars: int      # graphemes (what arrow keys step over)
    utf16: int      # UTF-16 code units (what Accessibility selection ranges count)
    exact: bool     # `chars` is certain (see is_simple_text)


def label_markup(label: str) -> LabelMarkup:
    escaped = _escape_label(label)
    return LabelMarkup(escaped, grapheme_len(escaped), len(escaped.encode("utf-16-le")) // 2, is_simple_text(escaped))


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
