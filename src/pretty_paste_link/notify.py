"""Telling the user that something went wrong while the hotkey ran.

The hotkey has no window of its own and Karabiner discards the output, so a failure (an expired login for the model, a
crash) would otherwise be seen only by someone who goes looking in the log. Every error is logged, always; on top of that
the configured `[notify] methods` run, but a given error is announced at most once per `repeat_after_minutes`.

Nothing here waits for the user: notifications run in a detached process, and a failing notifier is never an error itself.
"""

from __future__ import annotations

import json
import os
import re
import select
import subprocess
import sys
import time
import traceback
from pathlib import Path

from . import logfile

KNOWN = ("notification", "sound", "dialog", "command", "none")
TITLE = "pretty-paste-link"
MAX_CHARS = 220


def _spawn(argv: list[str], env: dict | None = None) -> None:
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, env=env)


def _one_line(text: str) -> str:
    text = " ".join(str(text).replace("\x00", "").split())
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS - 1] + "…"


def _osascript(statement: str, message: str, *extra: str) -> list[str]:
    """The text travels as an argument, never inside the script, so no message can change what the script does."""
    return ["osascript", "-e", "on run argv", "-e", statement, "-e", "end run", "--", message, TITLE, *extra]


HELPER_NAME = "pretty-paste-link-notify.app"


def helper_path(cfg):
    """The compiled notification helper (scripts/build-notify-helper.sh), or None when it has not been built."""
    exe = cfg.cache_dir / HELPER_NAME / "Contents" / "MacOS" / "pretty-paste-link-notify"
    return exe if exe.is_file() else None


def config_file(cfg):
    """The config file in use (the checked-in one when there is no other), or None."""
    return cfg.path


def _short_path(path) -> str:
    home = str(os.path.expanduser("~"))
    p = str(path)
    return "~" + p[len(home):] if p.startswith(home + "/") else p


SETTINGS_HINT = "System Settings > Notifications > pretty-paste-link-notify > Allow Notifications"
NOT_BUILT = "the notification helper is not built (run scripts/build-notify-helper.sh)"
DENIED = f"macOS has notifications turned off for pretty-paste-link-notify ({SETTINGS_HINT})"


def _existing_config(cfg):
    """The config file as an absolute path (the helper and `open` run elsewhere), or None when there is none on disk."""
    path = config_file(cfg)
    if not path:
        return None
    path = Path(path).expanduser().resolve()
    return path if path.is_file() else None
_detached: list = []
HELPER_WAIT_S = 3.0   # how long the hotkey process waits to hear whether the helper could post (the paste is long done by then)


def _helper_says(argv: list[str], timeout: float = HELPER_WAIT_S) -> str | None:
    """Start the helper and return the first line it prints ("asking", "posted", "denied", "error: ..."), or None when it says
    nothing within `timeout` (macOS may be waiting for the user to answer its permission question). The helper keeps running
    detached, to catch a click on the notification."""
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    _detached.append(proc)   # it outlives this call on purpose; keeping the object avoids a "still running" warning when it is collected
    ready, _, _ = select.select([proc.stdout], [], [], timeout)
    try:
        if not ready:
            return None
        line = proc.stdout.readline().decode("utf-8", errors="replace").strip()
        if line:
            return line
        try:   # the pipe closed without a word: the helper died before it could say anything (a bad signature, a crash)
            code = proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            return None
        return f"error: the helper exited with {code} before saying anything"
    finally:
        proc.stdout.close()   # the helper ignores a closed pipe; we need only its first line


def _try_notification(cfg, message: str) -> str | None:
    """Post the notification. None when it was posted (or macOS is asking the user for permission); otherwise the reason it
    could not be shown, for the dialog that takes its place."""
    helper = helper_path(cfg)
    if not helper:
        return NOT_BUILT
    argv = [str(helper), "--message", message, "--subtitle", f"Details: {_short_path(cfg.log_path)}"]
    if cfg.log_path.is_file():
        argv += ["--log", str(cfg.log_path)]
    conf = _existing_config(cfg)
    if conf:
        argv += ["--config", str(conf)]
    try:
        said = _helper_says(argv)
    except Exception as e:
        return f"the notification helper could not start ({type(e).__name__})"
    if said == "denied":
        return DENIED
    if said and said.startswith("error"):
        return f"the notification helper failed ({_one_line(said)})"
    return None


def _dialog(cfg, message: str, fyi: str | None = None) -> None:
    """A window with buttons; it takes keyboard focus. `fyi` says why it replaces a notification."""
    nc = cfg["notify"]
    secs = max(1, int(nc["dialog_seconds"]))
    log = cfg.log_path if cfg.log_path.is_file() else None
    conf = _existing_config(cfg)
    if fyi:
        message = f"{message}\n\nFYI: the notification could not be shown: {fyi}. This dialog is shown instead."
    helper = helper_path(cfg)
    if fyi == DENIED and helper:
        # four buttons (OK, Show log, Open config, Notification settings): AppleScript's dialog stops at three, so the helper shows it
        argv = [str(helper), "--alert", "--message", message, "--settings", "--wait", str(secs)]
        if log:
            argv += ["--log", str(log)]
        if conf:
            argv += ["--config", str(conf)]
        _spawn(argv)
        return
    # "Show log" reveals the log in Finder and "Open config" opens the config file, when each exists (paths are arguments, quoted
    # by AppleScript, never part of the script)
    names = (["Show log"] if log else []) + (["Open config"] if conf else []) + ["OK"]
    script = (f'set r to display dialog (item 1 of argv) with title (item 2 of argv) buttons {{{", ".join(chr(34) + n + chr(34) for n in names)}}} '
              f'default button "OK" giving up after {secs}\nset b to button returned of r')
    extra: list[str] = []
    if log:
        script += '\nif b is "Show log" then do shell script "open -R " & quoted form of (item 3 of argv)'
        extra.append(str(log))
    if conf:
        script += f'\nif b is "Open config" then do shell script "open " & quoted form of (item {3 + len(extra)} of argv)'
        extra.append(str(conf))
    _spawn(_osascript(script, message, *extra))


def _announce(cfg, kind: str, message: str) -> None:
    nc = cfg["notify"]
    methods = list(dict.fromkeys(nc["methods"]))   # a method listed twice runs once
    fyi = None
    if "notification" in methods:   # first, because when it cannot be shown the dialog takes its place (with the reason)
        try:
            fyi = _try_notification(cfg, message)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            fyi = "the notification could not be posted"
    dialog_done = False
    for method in methods:
        try:
            if method == "notification":
                if fyi and "dialog" not in methods:
                    _dialog(cfg, message, fyi)
                    dialog_done = True
            elif method == "sound":
                _spawn(["afplay", os.path.expanduser(nc["sound_file"])])
            elif method == "dialog":
                if not dialog_done:
                    _dialog(cfg, message, fyi)
                    dialog_done = True
            elif method == "command":
                if nc["command"]:
                    _spawn(["/bin/sh", "-c", nc["command"]], env={**os.environ, "PRETTY_PASTE_LINK_ERROR": message, "PRETTY_PASTE_LINK_ERROR_KIND": kind})
            elif method != "none":
                print(f"pretty-paste-link: unknown notify method {method!r} (known: {', '.join(KNOWN)})", file=sys.stderr)
        except Exception:
            traceback.print_exc(file=sys.stderr)   # a broken notifier must not break the paste, or hide the error it was announcing


def _due(cfg, key: str, now: float) -> bool:
    """True when `key` has not been announced within repeat_after_minutes; records the announcement."""
    window = float(cfg["notify"]["repeat_after_minutes"]) * 60
    if window <= 0:
        return True
    path = cfg.cache_dir / "notified.json"
    try:
        seen = json.loads(path.read_text())
        seen = {k: v for k, v in seen.items() if isinstance(v, (int, float)) and 0 <= now - v < window}   # a clock set back expires too
    except (OSError, ValueError, AttributeError):
        seen = {}
    due = key not in seen
    if due:
        seen[key] = now
        try:
            logfile.private_write(path, json.dumps(seen))
        except OSError:
            traceback.print_exc(file=sys.stderr)
    return due


def announce_test(cfg) -> None:
    """`pretty-paste-link --test-notify`: run the configured announcements once, without logging or de-duplication."""
    _announce(cfg, "test", "This is a test of pretty-paste-link's error announcements.")


def report_error(cfg, kind: str, message: str, *, now: float | None = None) -> None:
    """Log an error (always) and announce it (de-duplicated). Never raises."""
    message = _one_line(message)
    try:
        logfile.write(cfg, json.dumps({"error": kind, "message": message}, ensure_ascii=False), force=True)
    except Exception:
        traceback.print_exc(file=sys.stderr)
    try:
        # numbers in the key are folded (addresses, ids, counters), so the same failure is one error however it is numbered
        key = f"{kind}:{re.sub(r'[0-9a-fA-F]*[0-9][0-9a-fA-F]*', '#', message)[:80]}"
        if cfg["notify"]["methods"] and _due(cfg, key, time.time() if now is None else now):
            _announce(cfg, kind, message)
    except Exception:
        traceback.print_exc(file=sys.stderr)
