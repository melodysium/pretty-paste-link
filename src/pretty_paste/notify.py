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
import subprocess
import sys
import time
import traceback

from . import logfile

KNOWN = ("notification", "sound", "dialog", "command", "none")
TITLE = "pretty-paste"
MAX_CHARS = 220


def _spawn(argv: list[str], env: dict | None = None) -> None:
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, env=env)


def _one_line(text: str) -> str:
    text = " ".join(str(text).replace("\x00", "").split())
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS - 1] + "…"


def _osascript(statement: str, message: str) -> list[str]:
    """The text travels as an argument, never inside the script, so no message can change what the script does."""
    return ["osascript", "-e", "on run argv", "-e", statement, "-e", "end run", "--", message, TITLE]


def _announce(cfg, kind: str, message: str) -> None:
    nc = cfg["notify"]
    for method in nc["methods"]:
        try:
            if method == "notification":
                _spawn(_osascript("display notification (item 1 of argv) with title (item 2 of argv)", message))
            elif method == "sound":
                _spawn(["afplay", os.path.expanduser(nc["sound_file"])])
            elif method == "dialog":
                secs = max(1, int(nc["dialog_seconds"]))
                _spawn(_osascript(f'display dialog (item 1 of argv) with title (item 2 of argv) buttons {{"OK"}} default button "OK" giving up after {secs}', message))
            elif method == "command":
                if nc["command"]:
                    _spawn(["/bin/sh", "-c", nc["command"]], env={**os.environ, "PRETTY_PASTE_ERROR": message, "PRETTY_PASTE_ERROR_KIND": kind})
            elif method != "none":
                print(f"pretty-paste: unknown notify method {method!r} (known: {', '.join(KNOWN)})", file=sys.stderr)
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
