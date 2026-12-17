"""Putting the link into the frontmost app: clipboard + Cmd+V, then arrow keys to place the caret.

Why paste rather than type: editors auto-pair brackets and quotes when you *type* `[`, which would corrupt the
link; pasting inserts the text verbatim. Why System Events (osascript): it is the mechanism the existing
Karabiner hotkeys already use, so it is already permitted.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass

from .urls import Link

KEY_LEFT = 123
KEY_RIGHT = 124

# NSEvent / CGEvent modifier masks (shift, control, option, command)
_MOD_MASK = 0x20000 | 0x40000 | 0x80000 | 0x100000


@dataclass(frozen=True)
class Plan:
    text: str          # what to paste
    lefts: int         # plain left-arrows after the paste (to reach the end of the label)
    select_left: int   # then shift+left-arrows (to select the label); 0 = just leave the caret
    rights: int = 0    # hop-out mode: right-arrows to move past the link instead
    pre_select: int = 0   # replacing a label: shift+left-arrows *before* the paste, to select the old label first


MAX_ARROWS = 1500  # a pathological URL must not become a huge key sequence


def plan_for(link: Link, *, select_label: bool) -> Plan:
    """Where to put the caret after pasting. When a count could be off, do less rather than guess:
    a wrong shift+left count would select (and the next keystroke delete) the user's own text."""
    if not link.tail_exact or link.tail_len > MAX_ARROWS:
        return Plan(text=link.text, lefts=0, select_left=0)       # leave the caret after the link
    select = select_label and link.label_exact and 0 < link.label_len <= MAX_ARROWS
    return Plan(text=link.text, lefts=link.tail_len, select_left=link.label_len if select else 0)


def _key_code_list(code: int, n: int) -> str:
    return "{" + ",".join([str(code)] * n) + "}"


def applescript(plan: Plan, settle_ms: int) -> str:
    lines = ['tell application "System Events"']
    if plan.pre_select:
        lines.append(f"  key code {_key_code_list(KEY_LEFT, plan.pre_select)} using shift down")
    if plan.text:
        lines += ['  keystroke "v" using command down', f"  delay {settle_ms / 1000:.3f}"]
    if plan.lefts:
        lines.append(f"  key code {_key_code_list(KEY_LEFT, plan.lefts)}")
    if plan.select_left:
        lines.append(f"  key code {_key_code_list(KEY_LEFT, plan.select_left)} using shift down")
    if plan.rights:
        lines.append(f"  key code {_key_code_list(KEY_RIGHT, plan.rights)}")
    lines.append("end tell")
    return "\n".join(lines)


def modifiers_down() -> bool:
    """True while any physical/virtual shift, control, option or command key is held (read-only query)."""
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cg.CGEventSourceFlagsState.restype = ctypes.c_uint64
    cg.CGEventSourceFlagsState.argtypes = [ctypes.c_int32]
    return bool(cg.CGEventSourceFlagsState(0) & _MOD_MASK)  # 0 = combined session state


def wait_modifiers_released(timeout_ms: int, poll=modifiers_down, sleep=time.sleep, clock=time.monotonic) -> bool:
    """The hotkey is Cmd-based and the arrows we post would merge with a still-held Cmd (Cmd+Left = line start)."""
    deadline = clock() + timeout_ms / 1000
    while poll():
        if clock() >= deadline:
            return False
        sleep(0.01)
    return True


def read_clipboard() -> str:
    # bytes + replace: a non-UTF-8 payload must not crash the hotkey (it simply won't look like a URL)
    return subprocess.run(["pbpaste"], capture_output=True).stdout.decode("utf-8", errors="replace")


def write_clipboard(text: str) -> None:
    subprocess.run(["pbcopy"], input=text, text=True, check=True)


class KeystrokeError(RuntimeError):
    pass


# Set once we may have sent Cmd+V: after that, falling back to another Cmd+V could paste twice.
attempted_paste = False


def run_applescript(script: str) -> None:
    global attempted_paste
    attempted_paste = True
    try:
        subprocess.run(["osascript", "-e", script], check=True, capture_output=True, text=True, timeout=15)
    except subprocess.CalledProcessError as e:
        # osascript's own message is the real diagnosis ("not allowed assistive access", ...)
        raise KeystrokeError((e.stderr or "").strip() or f"osascript exited {e.returncode}") from e


def plain_paste(settle_ms: int = 0) -> None:
    run_applescript('tell application "System Events" to keystroke "v" using command down')


def _restore_clipboard(written: str, restore_text: str | None, settle: bool = True) -> None:
    """Put the user's clipboard back, but only if it still holds what we wrote: a copy made meanwhile (a clipboard manager,
    Universal Clipboard) must not be overwritten with the stale URL."""
    if restore_text is None:
        return
    try:
        if settle:
            time.sleep(0.05)
        if read_clipboard() == written:
            write_clipboard(restore_text)
    except Exception:   # must not mask a keystroke error, or turn a finished paste into a reported failure
        traceback.print_exc(file=sys.stderr)


def execute(plan: Plan, *, settle_ms: int, modifier_timeout_ms: int, restore_text: str | None) -> dict:
    """Paste the plan's text and place the caret. Returns facts for logging.

    The clipboard is restored even when the keystrokes fail, so a failed press never leaves the link text there.
    """
    t0 = time.monotonic()
    released = wait_modifiers_released(modifier_timeout_ms)
    t1 = time.monotonic()
    if not released:
        # Arrow keys would combine with the held modifier; paste only and leave the caret at the end.
        plan = Plan(text=plan.text, lefts=0, select_left=0)
    if plan.text:
        write_clipboard(plan.text)
    t2 = time.monotonic()
    try:
        run_applescript(applescript(plan, settle_ms))
    finally:
        t3 = time.monotonic()
        if plan.text:
            _restore_clipboard(plan.text, restore_text)
    ms = lambda a, b: round((b - a) * 1000)   # noqa: E731
    # modifier_wait: waiting for you to let go of Cmd/Shift (the arrow keys would combine with them); keystrokes: the whole osascript run
    return {"modifiers_released": released, "arrows_sent": released and plan.lefts > 0,
            "timing": {"modifier_wait_ms": ms(t0, t1), "clipboard_ms": ms(t1, t2), "keystrokes_ms": ms(t2, t3)}}


def plan_replace(label_markup: str, label_exact: bool, label_chars: int, *, old_selected: bool, old_len: int, select_label: bool) -> Plan:
    """Swap the label already in the document for `label_markup` (the escaped label text, not the whole link).

    The old label is either still selected (we left it so) or the caret sits right after it (select_label off), in which
    case it is selected first. Afterwards the caret is right after the new label, which is then re-selected if wanted.
    """
    select = select_label and label_exact and 0 < label_chars <= MAX_ARROWS
    return Plan(text=label_markup, lefts=0, select_left=label_chars if select else 0, pre_select=0 if old_selected else old_len)


def replace_label(plan: Plan, *, guard, precheck=lambda: True, settle_ms: int, modifier_timeout_ms: int, restore_text: str | None) -> bool:
    """Paste over the old label. False, with nothing typed, when a modifier key is still held (the arrows would combine with
    it) or when `precheck()` / `guard()` say the document is no longer as we left it (the guard is the slow, thorough one).

    The guard runs last: after the modifier wait and after the clipboard is loaded, immediately before the keystrokes, so
    what it checked is as fresh as it can be (what remains is process start-up of osascript).
    """
    if not wait_modifiers_released(modifier_timeout_ms):
        return False
    if not precheck():   # the cheap checks first: do not put our text on the user's clipboard if it is already pointless
        return False
    write_clipboard(plan.text)
    sent = False
    try:
        if not guard():
            return False
        sent = True
        run_applescript(applescript(plan, settle_ms))
        return True
    finally:
        _restore_clipboard(plan.text, restore_text, settle=sent)
