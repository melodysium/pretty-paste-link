"""Has the user typed, pressed a key or clicked since a moment ago? (Read-only: asks the system how long ago the last one was.)

pretty-paste-link may swap the label for a better one a moment after the first paste. That is only safe while the selection
is still where we left it, so any key press or mouse click since our last edit means "hands off". Mouse movement and
scrolling do not move the caret and are ignored; modifier keys alone are ignored too.
"""

from __future__ import annotations

import ctypes
import time
from typing import Callable

# CGEventType values: kCGEventLeftMouseDown, RightMouseDown, KeyDown, OtherMouseDown
_EVENT_TYPES = (1, 3, 10, 25)
_COMBINED_SESSION_STATE = 0   # includes synthesized events too, which is the conservative direction
_EPSILON_S = 0.05             # two samples of "the last event time" differ by clock noise only when nothing happened


_fn = None


def _seconds_since(event_type: int) -> float:
    global _fn
    if _fn is None:   # load once: the first call is slow enough (tens of ms) to look like input if it happened mid-sample
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        _fn = cg.CGEventSourceSecondsSinceLastEventType
        _fn.restype = ctypes.c_double
        _fn.argtypes = [ctypes.c_int32, ctypes.c_uint32]
    return float(_fn(_COMBINED_SESSION_STATE, event_type))


def last_input_time(query: Callable[[int], float] = _seconds_since, now: Callable[[], float] = time.time) -> float:
    """Wall-clock time of the most recent key press or mouse click (a long time ago if none since login)."""
    seconds = min(query(t) for t in _EVENT_TYPES)
    return now() - seconds


def untouched_since(baseline: float, sample: Callable[[], float] = last_input_time) -> bool:
    """True when no key press or click has happened after `baseline` (a value from last_input_time)."""
    return sample() <= baseline + _EPSILON_S
