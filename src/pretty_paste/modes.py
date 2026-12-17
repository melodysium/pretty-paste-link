"""The `mode` setting: an ordered list of label sources that all run at once.

    mode = ["llm", "title", "url"]      (the string "llm, title, url" is accepted too, and is what --mode takes)

The list is a priority order. Every listed mode starts immediately; the label on screen is always the answer of the
earliest listed mode that has arrived so far, so a later (usually faster) mode shows first and is replaced when an
earlier one arrives. See `orchestrate`.
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable

MODES = ("url", "title", "llm")

# Fully local and fully programmatic: answers instantly and always, so a mode listed after it could never be shown.
INSTANT = ("url",)


def parse_modes(value) -> list[str]:
    """Accept "llm, title, url" or ["llm", "title", "url"]; reject anything that could not behave sensibly."""
    if isinstance(value, str):
        parts = [p.strip().lower() for p in value.split(",")]
    elif isinstance(value, (list, tuple)):
        parts = [str(p).strip().lower() for p in value]
    else:
        raise ValueError(f"mode must be a string or a list, not {type(value).__name__}")
    if not parts or any(p == "" for p in parts):
        raise ValueError(f"mode {value!r} has an empty entry; expected a comma-separated list of {', '.join(MODES)}")
    for p in parts:
        if p not in MODES:
            raise ValueError(f"unknown mode {p!r} in {value!r}; valid modes are {', '.join(MODES)}")
    seen = set()
    for p in parts:
        if p in seen:
            raise ValueError(f"mode {p!r} appears more than once in {value!r}")
        seen.add(p)
    for i, p in enumerate(parts[:-1]):
        if p in INSTANT:
            raise ValueError(
                f"{parts[i + 1]!r} comes after {p!r} in {value!r}, but {p!r} answers instantly and offline, "
                f"so nothing listed after it could ever be shown; put {p!r} last")
    return parts


@dataclass
class Event:
    mode: str
    label: str
    at_ms: int
    action: str        # "paste" (first label), "replace" (a better label took over), "dropped" (could not be applied)
    detail: str = ""


# What `show` answers: keep waiting for better labels, stop because nothing more can be applied, or the label was
# not applied (the user touched something) and everything after it is moot too.
CONTINUE, DONE, DROPPED = "continue", "done", "dropped"
# ...and SKIPPED: left the screen alone on purpose (unchanged, URL-shaped, or not countable while a better answer may still come).
# The label is not "shown"; if a better answer can still arrive it stays eligible and is offered again when nothing better does.
SKIPPED = "skipped"


def orchestrate(modes: list[str], jobs: dict[str, Callable[[], str | None]],
                show: Callable[..., str], *, limit_s: float, clock=time.monotonic) -> tuple[list[Event], str | None]:
    """Run every job on its own daemon thread and show labels as they arrive, best listed mode winning.

    jobs[mode]() returns a label or None (no answer: failed, timed out, or nothing to say). `show(mode, label, first=bool, final=bool)`
    puts a label on screen and answers CONTINUE, DONE, DROPPED or SKIPPED (left alone on purpose; it stays eligible while a
    better answer may still come). Returns the events and the mode currently shown (None when nothing arrived: the caller then
    shows its own last-resort label). Stops as soon as no pending mode could beat the one shown, when `show` says so, or at
    `limit_s`, after which any held-back answer gets one last offer (so a final replacement can run slightly past the limit);
    threads still running at that point are abandoned (they are daemons).
    """
    order = {m: i for i, m in enumerate(modes)}
    arrivals: queue.Queue = queue.Queue()

    def run(mode: str) -> None:
        try:
            label = jobs[mode]()
        except Exception:   # a job must never take the hotkey down; no answer is a valid answer
            import sys, traceback
            traceback.print_exc(file=sys.stderr)
            label = None
        arrivals.put((mode, label))

    t0 = clock()
    for m in modes:
        if m in INSTANT:
            run(m)   # answers at once by definition: queue it before anything else can, so it is always the first label shown
    for m in modes:
        if m not in INSTANT:
            threading.Thread(target=run, args=(m,), daemon=True).start()

    instant_listed = any(m in INSTANT for m in modes)
    results: dict[str, str] = {}
    pending = set(modes)
    shown: int | None = None
    events: list[Event] = []

    def offer(force_final: bool = False) -> bool:
        """Show the best answer that beats what is on screen, trying the next best when one is skipped for good.
        False when the run must stop (the label went up and `show` said DONE, or it was not applied: DROPPED)."""
        nonlocal shown
        while True:
            better = [order[m] for m in results if shown is None or order[m] < shown]
            if not better:
                return True
            best = min(better)
            best_mode = modes[best]
            final = force_final or all(order[p] > best for p in pending)   # nothing still pending could beat this label
            verdict = show(best_mode, results[best_mode], first=shown is None, final=final)
            at = round((clock() - t0) * 1000)
            if verdict == SKIPPED:
                if not final:
                    return True    # held back: a better answer is still coming, and this one stays eligible
                results.pop(best_mode, None)   # nothing can change the answer to this one: go on to the next best
                continue
            if verdict == DROPPED:
                events.append(Event(best_mode, results[best_mode], at, "dropped"))
                return False
            events.append(Event(best_mode, results[best_mode], at, "paste" if shown is None else "replace"))
            shown = best
            return verdict != DONE

    running = True
    while pending and running:
        if shown is not None and all(order[p] > shown for p in pending):
            break   # whatever is still coming ranks below what is already on screen
        remaining = max(limit_s - (clock() - t0), 0.0)   # at the limit, still read what already arrived
        try:
            batch = [arrivals.get(timeout=remaining)]
        except queue.Empty:
            break
        # Answers that piled up while the last label was being typed are judged together (no pointless middle step), except
        # before the first label when an instant mode is listed: that one is always the first thing shown.
        while shown is not None or not instant_listed:
            try:
                batch.append(arrivals.get_nowait())
            except queue.Empty:
                break
        for mode, label in batch:
            pending.discard(mode)
            if label:
                results[mode] = label
        running = offer()
    if running:
        offer(force_final=True)   # out of time or waiting: whatever was held back is the best there will be
    return events, (modes[shown] if shown is not None else None)
