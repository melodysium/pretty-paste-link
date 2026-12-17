"""The three label sources, each answering "what should the display text be?" for one URL.

  url   : the URL alone (instant, offline). Always has an answer.
  title : the page's title, from the shared page fetch.
  llm   : a model that sees the URL, the page title (always: the fetch is part of this mode), and the text around the caret.

Each returns a cleaned label or None. They share one page fetch (`Once`), so `title` and `llm` together cost one request.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from . import deadline, llm, urls
from . import config as config_mod
from .field import FieldContext
from .modes import parse_modes

# Socket timeouts do not cover DNS, trickled headers or a hung child, so each slow step also gets a hard wall-clock limit.
FETCH_GRACE_S = 0.3
LLM_GRACE_S = 0.5
FIELD_LIMIT_S = 2.0


def _fetch():
    """The fetch module is imported on first use: urllib is ~35 ms of start-up that `url` mode never needs."""
    from . import fetch
    return fetch


def bounded(fn, *args, timeout: float):
    """deadline.call_with_deadline, with 'no answer' spelled None."""
    got = deadline.call_with_deadline(fn, *args, timeout=timeout)
    return None if got is deadline.TIMED_OUT else got


class Once:
    """A value computed on a daemon thread that any number of other threads can wait for."""

    def __init__(self, fn, *args, timeout: float, default=None):
        self._done = threading.Event()
        self._value = default
        self._timeout = timeout

        def run():
            try:
                self._value = bounded(fn, *args, timeout=timeout)
            except Exception:
                import sys, traceback
                traceback.print_exc(file=sys.stderr)
                self._value = default
            finally:
                self._done.set()

        threading.Thread(target=run, daemon=True).start()

    def peek(self):
        """The value if it has arrived, without waiting."""
        return self._value if self._done.is_set() else None

    def wait(self, extra: float = 0.5):
        self._done.wait(self._timeout + extra)
        return self._value if self._done.is_set() else None


def fetch_limit(cfg) -> float:
    return cfg["fetch"]["timeout_seconds"] + FETCH_GRACE_S


def llm_limit(cfg) -> float:
    return cfg["llm"]["timeout_seconds"] + LLM_GRACE_S


def start_fetch(url: str, cfg) -> Once:
    return Once(_fetch().fetch_page, url, cfg.data, timeout=fetch_limit(cfg))


def url_label(url: str, cfg) -> str | None:
    return urls.clean_label(urls.heuristic_guess(url, cfg["label"]["slug_case"]).label) or None


def title_label(url: str, page: "fetch.Page | None") -> str | None:
    if page is None:
        return None
    return urls.clean_label(_fetch().clean_title(page.title, urls.brand_of(url))) or None


def llm_label(url: str, cfg, page: "fetch.Page | None", ctx: FieldContext, *, app: str | None = None, notes: dict | None = None,
              exclude_example_ids: frozenset = frozenset()) -> str | None:
    """Ask the model. The page title (when the fetch got one) is always part of what it sees; hosts in fetch.skip_hosts
    are never sent to a model at all."""
    notes = notes if notes is not None else {}
    if _fetch().host_skipped(url, cfg["fetch"]["skip_hosts"]):
        notes["llm_skipped"] = "host is in fetch.skip_hosts: not sent to a model"
        return None
    guess = urls.heuristic_guess(url, cfg["label"]["slug_case"]).label
    req = llm.Request(url=url, heuristic=guess, page_title=page.title if page else None, page_author=page.author if page else None,
                      before=ctx.before, after=ctx.after, app=app or ctx.bundle_id, exclude_example_ids=exclude_example_ids)
    t0 = time.monotonic()
    predicted = bounded(llm.predict, req, cfg, timeout=llm_limit(cfg))
    notes["llm_ms"] = round((time.monotonic() - t0) * 1000)
    if predicted is None and "llm_error" not in req.extras and time.monotonic() - t0 >= cfg["llm"]["timeout_seconds"]:
        req.extras["llm_error"] = "deadline exceeded"
    if "llm_error" in req.extras:
        notes["llm_error"] = req.extras["llm_error"]
    return urls.clean_label(predicted) if predicted else None


@dataclass
class Decision:
    label: str
    source: str                       # "url" | "title" | "llm" | "empty" | "override"
    guess: str = ""
    page_title: str | None = None
    notes: dict = field(default_factory=dict)


def choose_label(url: str, cfg: config_mod.Config, *, mode: str, before: str = "", after: str = "", app: str | None = None,
                 page_title: str | None = None, page_author: str | None = None, fetch_enabled: bool = True,
                 exclude_example_ids: frozenset = frozenset()) -> Decision:
    """One mode, run to completion and synchronously (used by scripts/eval.py and tests); the hotkey itself runs the modes
    in parallel (see cli). A mode with no answer falls back to the URL guess and nothing else."""
    parsed = parse_modes(mode)
    if len(parsed) != 1:
        raise ValueError(f"choose_label runs exactly one mode, got {mode!r}; the hotkey itself runs lists")
    (mode,) = parsed
    guess = url_label(url, cfg) or ""
    d = Decision(label=guess, source="url", guess=guess)
    if mode == "url":
        return d
    page = None
    if page_title is not None:
        page = _fetch().Page(page_title, page_author)
    elif fetch_enabled:
        t0 = time.monotonic()
        page = bounded(_fetch().fetch_page, url, cfg.data, timeout=fetch_limit(cfg))
        d.notes["fetch_ms"] = round((time.monotonic() - t0) * 1000)
    if page:
        d.page_title = title_label(url, page)
    if mode == "title":
        if d.page_title:
            d.label, d.source = d.page_title, "title"
        return d
    predicted = llm_label(url, cfg, page, FieldContext(bundle_id=app, before=before, after=after), app=app, notes=d.notes,
                          exclude_example_ids=exclude_example_ids)
    if predicted:
        d.label, d.source = predicted, "llm"
    return d
