"""Best-effort read of the frontmost app and the text around the caret (Accessibility API).

Reading is passive: it does not move focus or send input. Many apps (notably Electron/Chromium ones such as
Discord, Slack, VS Code) expose little or nothing here; callers must treat the text as optional.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

_SCRIPT = r'''
tell application "System Events"
  set p to first application process whose frontmost is true
  set bid to bundle identifier of p
  set out to bid
  try
    set f to value of attribute "AXFocusedUIElement" of p
    set v to value of attribute "AXValue" of f
    set r to value of attribute "AXSelectedTextRange" of f
    set out to bid & linefeed & (item 1 of r as text) & linefeed & (item 2 of r as text) & linefeed & v
  end try
  return out
end tell
'''


_BUNDLE_ONLY = '''tell application "System Events" to get bundle identifier of first application process whose frontmost is true'''


_SELECTION = r'''
tell application "System Events"
  set p to first application process whose frontmost is true
  set out to bundle identifier of p
  try
    set f to value of attribute "AXFocusedUIElement" of p
    set r to value of attribute "AXSelectedTextRange" of f
    set out to out & linefeed & (item 1 of r as text) & linefeed & (item 2 of r as text)
    try
      set selText to value of attribute "AXSelectedText" of f
      if selText is not missing value then set out to out & linefeed & "T:" & selText
    end try
  end try
  return out
end tell
'''


@dataclass(kw_only=True)
class Selection:
    ok: bool = True               # False: the query itself failed (timeout, error), which is not the same as "no range reported"
    bundle_id: str | None = None
    location: int | None = None   # None: the app does not say (many Electron apps)
    length: int | None = None
    text: str | None = None       # the selected text itself, when the app reports it (it can disagree with the range: see cli.Display)


MAX_SELECTED_TEXT = 1000   # a selection larger than any label is not read in full


def read_selection(timeout: float = 0.6) -> Selection:
    """Frontmost app and the caret/selection range, reading only the selected text (cheap, and nothing is sent anywhere)."""
    try:
        out = subprocess.run(["osascript", "-e", _SELECTION], capture_output=True, text=True, timeout=timeout)
    except Exception:
        return Selection(ok=False)
    if out.returncode != 0:
        return Selection(ok=False)
    body = out.stdout[:-1] if out.stdout.endswith("\n") else out.stdout   # osascript adds one newline; the text may contain its own
    lines = body.split("\n", 3)
    sel = Selection(bundle_id=lines[0].strip() or None)
    if len(lines) >= 3 and re.fullmatch(r"\d+", lines[1].strip()) and re.fullmatch(r"\d+", lines[2].strip()):
        sel.location, sel.length = int(lines[1]), int(lines[2])
        if len(lines) == 4 and lines[3].startswith("T:") and len(lines[3]) <= MAX_SELECTED_TEXT + 2:
            sel.text = lines[3][2:]
    return sel


LSAPPINFO = "/usr/bin/lsappinfo"


def frontmost_bundle_id(timeout: float = 0.6) -> str | None:
    """The frontmost app's bundle id from Launch Services (`lsappinfo`): about 20 ms per call, where asking System Events
    through osascript takes about 220 ms. None when it cannot say (the caller then asks System Events)."""
    timeout = min(timeout, 0.3)   # it answers in ~20 ms; a stuck one must not delay the first paste or the System Events fallback
    try:
        asn = subprocess.run([LSAPPINFO, "front"], capture_output=True, text=True, timeout=timeout).stdout.strip()
        if not asn:
            return None
        out = subprocess.run([LSAPPINFO, "info", "-only", "bundleid", asn], capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return None
    m = re.search(r'"CFBundleIdentifier"="([^"]+)"', out)
    return m.group(1) if m else None


@dataclass
class FieldContext:
    bundle_id: str | None = None
    before: str = ""
    after: str = ""


def split_at_caret(value: str, location: int, length: int) -> tuple[str, str]:
    """AXSelectedTextRange counts UTF-16 code units; split the Python string accordingly.

    Text covered by the selection is dropped (it will be replaced by the paste).
    """
    raw = value.encode("utf-16-le")
    before = raw[: 2 * location].decode("utf-16-le", errors="ignore")
    after = raw[2 * (location + length):].decode("utf-16-le", errors="ignore")
    return before, after


def parse_output(out: str) -> FieldContext:
    lines = out.rstrip("\n").split("\n", 3)
    ctx = FieldContext(bundle_id=lines[0].strip() or None)
    if len(lines) == 4 and re.fullmatch(r"\d+", lines[1].strip()) and re.fullmatch(r"\d+", lines[2].strip()):
        ctx.before, ctx.after = split_at_caret(lines[3], int(lines[1]), int(lines[2]))
    return ctx


def read_field(want_text: bool = True, timeout: float = 0.6) -> FieldContext:
    """Frontmost app's bundle id and, when want_text, the text around the caret.

    The cheap bundle-id-only query is enough for url/title modes (it only checks that the app has not changed) and can't be slowed by a huge document:
    it uses `lsappinfo` first and System Events only when that has no answer.
    """
    if not want_text:
        quick = frontmost_bundle_id(timeout)
        if quick:
            return FieldContext(bundle_id=quick)
    try:
        out = subprocess.run(["osascript", "-e", _SCRIPT if want_text else _BUNDLE_ONLY], capture_output=True, text=True, timeout=timeout)
    except Exception:
        return FieldContext()
    if out.returncode != 0:
        return FieldContext()
    return parse_output(out.stdout)
