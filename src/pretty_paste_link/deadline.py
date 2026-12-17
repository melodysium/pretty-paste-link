"""Hard wall-clock limits for steps that can stall in places a socket timeout does not reach (DNS, slow headers, a hung child)."""
from __future__ import annotations

import threading
from typing import Any, Callable

TIMED_OUT = object()


def call_with_deadline(fn: Callable[..., Any], *args: Any, timeout: float) -> Any:
    """Run fn(*args) on a daemon thread; return its result, re-raise its exception, or return TIMED_OUT after `timeout` seconds.

    A timed-out call is abandoned, not killed: the daemon thread cannot keep the process alive, and the process is about to
    finish anyway. Callers must treat TIMED_OUT as "no answer" and fall back.
    """
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn(*args)
        except BaseException as e:  # noqa: BLE001 - handed to the caller below
            box["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(max(timeout, 0.0))
    if t.is_alive():
        return TIMED_OUT
    if "error" in box:
        raise box["error"]
    return box.get("value")
