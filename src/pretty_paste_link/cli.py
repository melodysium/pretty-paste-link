"""Entry point: read the clipboard, decide the label, paste `[label](url)`, leave the label selected.

With several modes listed (`mode = ["llm", "title", "url"]`) they all run at once: the first answer is pasted, and each better
answer (an earlier mode in the list) replaces the label in place, as long as the user has not typed, clicked or moved on.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from dataclasses import asdict
from pathlib import Path

from . import activity
from . import config as config_mod
from . import field as field_mod
from . import labeler, llm, logfile, modes as modes_mod, notify, typist, urls
from .field import FieldContext
from .labeler import Decision, Once, choose_label   # noqa: F401  (choose_label: used by scripts/eval.py and tests)
from .modes import CONTINUE, DONE, DROPPED, SKIPPED


def _state_path(cfg: config_mod.Config) -> Path:
    return cfg.cache_dir / "state.json"


def _active_path(cfg: config_mod.Config) -> Path:
    return cfg.cache_dir / "active"


def _claim(cfg: config_mod.Config) -> str:
    """Mark this run as the newest hotkey press. Any run still waiting to replace a label sees that it has been superseded
    and stops: a second press means the user has moved on (or is pasting again), whatever the input checks can see."""
    token = f"{os.getpid()}-{time.time_ns()}"
    path = _active_path(cfg)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".active.{os.getpid()}")
        tmp.write_text(token)
        os.replace(tmp, path)
    except OSError:
        traceback.print_exc(file=sys.stderr)
    return token


def _is_current(token: str, cfg: config_mod.Config) -> bool:
    try:
        return _active_path(cfg).read_text() == token
    except OSError:
        return False   # cannot tell: treat as superseded


def _log(cfg: config_mod.Config, message: str) -> None:
    logfile.write(cfg, message)


def _error_config(args: argparse.Namespace) -> config_mod.Config:
    """The configuration for reporting a failure: the user's, or the built-in defaults when it is what failed to load."""
    try:
        return config_mod.load(args.config)
    except Exception:
        return config_mod.defaults()


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="pretty-paste-link", description=__doc__)
    ap.add_argument("--config", type=Path, help="config file (default: see config.py)")
    ap.add_argument("--mode", help="override config mode: one of url, title, llm, or a comma-separated priority list such as \"llm, title, url\"")
    ap.add_argument("--url", help="use this instead of the clipboard")
    ap.add_argument("--label", help="skip prediction and use this label")
    ap.add_argument("--no-embed", action="store_true", help="wrap the destination in <...> (Discord: no preview card)")
    ap.add_argument("--embed", action="store_true", help="never wrap, even in an app configured for no-embed")
    ap.add_argument("--dry-run", action="store_true", help="print what would be pasted and typed; touch nothing")
    ap.add_argument("--no-context", action="store_true", help="don't read the frontmost app / text field")
    ap.add_argument("--no-fetch", action="store_true", help="don't fetch the page title")
    ap.add_argument("--test-notify", action="store_true", help="show the configured error announcements once, then exit (touches nothing else)")
    return ap


def main(argv: list[str] | None = None, *, last_run: bool = False) -> int:
    """Karabiner has already swallowed the real Cmd+V, so an error here must never mean "nothing pasted".

    last_run: this process exits right after (the real entry point): also refuse to start any new child process, so an
    abandoned job thread cannot leave a model call behind.
    """
    args = build_parser().parse_args(argv)
    if args.test_notify:
        notify.announce_test(config_mod.load(args.config))
        return 0
    llm.reopen()
    try:
        return _run(args)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)  # Karabiner's rule appends stderr to ~/.cache/pretty-paste-link/stderr.log
        if not args.dry_run and not typist.attempted_paste:
            try:
                typist.wait_modifiers_released(1000)
                typist.plain_paste()
            except Exception:
                traceback.print_exc(file=sys.stderr)
        if not args.dry_run:   # after the fallback paste: the user's text comes first, the announcement second
            notify.report_error(_error_config(args), "crash", llm.describe_error(e))
        return 1
    finally:
        llm.kill_outstanding(close=last_run)   # a model call abandoned by an early stop must not outlive the hotkey process


def _run(args: argparse.Namespace) -> int:
    t_start = time.monotonic()
    # The frontmost-app lookup does not depend on anything else: start it before the config and clipboard reads.
    bundle_once = None if args.no_context else Once(field_mod.read_field, False, timeout=labeler.FIELD_LIMIT_S)
    cfg = config_mod.load(args.config)
    listed_modes = modes_mod.parse_modes(args.mode if args.mode is not None else cfg["mode"])   # a bad list fails before anything is pasted
    token = None if args.dry_run else _claim(cfg)

    clipboard = args.url if args.url is not None else typist.read_clipboard()
    url = urls.parse_clipboard_url(clipboard)
    tc = cfg["typing"]
    if url is not None and cfg["url"]["strip_tracking"]:
        url = urls.strip_tracking(url, tuple(cfg["url"]["extra_params"]))

    if url is None:
        # Not a lone URL: behave exactly like the Cmd+V we intercepted.
        if args.dry_run:
            print(json.dumps({"action": "plain-paste", "reason": "clipboard is not a single http(s) URL"}))
            return 0
        typist.wait_modifiers_released(tc["modifier_release_timeout_ms"])
        typist.plain_paste()
        _log(cfg, "plain-paste (clipboard not a URL)")
        return 0

    # Second press shortly after a paste: hop the caret out past the link instead of pasting again.
    state_file = _state_path(cfg)
    if tc["hop_out"] and not args.dry_run and state_file.is_file():
        try:
            st = json.loads(state_file.read_text())
            if st.get("url") == url and time.time() - st["ts"] <= tc["hop_out_window_seconds"]:
                state_file.unlink()
                typist.wait_modifiers_released(tc["modifier_release_timeout_ms"])
                typist.run_applescript(typist.applescript(typist.Plan(text="", lefts=0, select_left=0, rights=st["tail"]), 0))
                _log(cfg, f"hop-out {st['tail']}")
                return 0
        except (OSError, ValueError, KeyError):
            pass

    need_label = args.label is None and not cfg["label"]["empty_label"]
    modes = listed_modes if need_label else []
    notes: dict = {}
    want_text = "llm" in modes and cfg["context"]["read_field_text"] and cfg["llm"]["send_field_text"] and not args.no_context

    # Everything slow starts now, in parallel: frontmost app, text around the caret, the page fetch (shared by title and llm).
    text_once = Once(field_mod.read_field, True, timeout=labeler.FIELD_LIMIT_S) if want_text else None
    needs_fetch = bool({"title", "llm"} & set(modes)) and not args.no_fetch
    fetch_once = labeler.start_fetch(url, cfg) if needs_fetch else None

    def page():
        return fetch_once.wait() if fetch_once else None

    def llm_job():
        ctx = text_once.wait() if text_once else None
        if ctx is None or ctx.bundle_id is None:   # the text read failed or was off: the model still gets the app id if we have it
            quick = bundle_once.peek() if bundle_once else None
            ctx = FieldContext(bundle_id=quick.bundle_id if quick else None, before=ctx.before if ctx else "", after=ctx.after if ctx else "")
        return labeler.llm_label(url, cfg, page(), ctx, notes=notes)

    jobs = {
        "url": lambda: labeler.url_label(url, cfg),
        "title": lambda: labeler.title_label(url, page()),
        "llm": llm_job,
    }
    display = Display(url=url, cfg=cfg, args=args, clipboard=clipboard, bundle_once=bundle_once, dry=args.dry_run, state_file=state_file,
                      current=(lambda: _is_current(token, cfg)) if token else (lambda: True), t0=t_start)

    if args.label is not None:
        events, shown = [], None
        display.show("override", args.label, first=True)
        events.append(modes_mod.Event("override", args.label, 0, "paste"))
    elif cfg["label"]["empty_label"]:
        display.show("empty", "", first=True)
        events = [modes_mod.Event("empty", "", 0, "paste")]
    else:
        limit = max(labeler.fetch_limit(cfg) if needs_fetch else 0.0, labeler.FIELD_LIMIT_S + 0.5 if want_text else 0.0) \
            + (labeler.llm_limit(cfg) if "llm" in modes else 0.0) + 0.5 + (0.0 if args.no_context else 0.6)   # the last: reading the selection after each edit
        events, shown = modes_mod.orchestrate(modes, jobs, display.show, limit_s=limit)
        if shown is None and not display.pasted:   # no listed mode had an answer: the plain URL guess is the last resort
            display.show("url", labeler.url_label(url, cfg) or "", first=True)
            events.append(modes_mod.Event("url", display.label, round((time.monotonic() - t_start) * 1000), "paste", "no listed mode answered"))

    page_now = fetch_once.peek() if fetch_once else None
    report = {**display.report, "mode": ", ".join(modes) if modes else "override", "page_title": labeler.title_label(url, page_now),
              "events": [asdict(e) for e in events], "final_label": display.label, "notes": {**notes, **display.notes},
              "prepare_ms": round((time.monotonic() - t_start) * 1000)}
    if args.dry_run:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    try:
        _log(cfg, json.dumps({**report, **display.facts}, ensure_ascii=False))
    except Exception:
        traceback.print_exc(file=sys.stderr)
    if notes.get("llm_error"):
        print(f"pretty-paste-link: model call failed: {notes['llm_error']}", file=sys.stderr)
        notify.report_error(cfg, "model", f"Model call failed: {notes['llm_error']}")
    return 0


class Display:
    """Puts labels on screen: the first paste, then in-place replacements while nothing has moved."""

    def __init__(self, *, url: str, cfg: config_mod.Config, args: argparse.Namespace, clipboard: str, bundle_once, dry: bool,
                 state_file: Path, current=lambda: True, t0: float | None = None):
        self.url, self.cfg, self.args, self.clipboard, self.bundle_once, self.dry, self.state_file = url, cfg, args, clipboard, bundle_once, dry, state_file
        self.current = current       # False once a newer hotkey press has superseded this run
        self.t0 = t0                 # when the run started (monotonic), for the timing record
        self.pasted = False
        self.label = ""
        self.report: dict = {}
        self.facts: dict = {}
        self.notes: dict = {}
        self.bundle: str | None = None
        self.anchor = field_mod.Selection()   # what Accessibility said right after the first paste (location, length)
        self.baseline = 0.0
        self.selected = False       # the label is currently selected (else the caret is right after it)
        self.label_chars = 0
        self.expected_selection = 0  # UTF-16 units the Accessibility selection should have if nothing has moved
        self.label_start: int | None = None   # where the label begins (UTF-16 offset), when the app reports positions
        self.skew = 0               # how much longer than the label the app's reported selection length is (Firefox: 1), see _confirms_label

    def show(self, mode: str, label: str, *, first: bool, final: bool = True) -> str:
        try:
            return self._first(mode, label) if first else self._replace(mode, label, final)
        except Exception as e:
            if first:
                raise
            traceback.print_exc(file=sys.stderr)   # a failed upgrade must not undo or repeat the paste that already happened
            self.notes["dropped"] = f"{mode}: {llm.describe_error(e)}"
            notify.report_error(self.cfg, "update", f"Could not update the label ({mode}): {llm.describe_error(e)}")
            return DROPPED

    def _first(self, mode: str, label: str) -> str:
        cfg, args, tc = self.cfg, self.args, self.cfg["typing"]
        t_wait = time.monotonic()
        ctx = (self.bundle_once.wait() if self.bundle_once else None) or FieldContext()
        timing = {"app_lookup_wait_ms": round((time.monotonic() - t_wait) * 1000)}
        if self.t0 is not None:
            timing["start_to_paste_ms"] = round((time.monotonic() - self.t0) * 1000)   # process start-up before this point is not counted
        self.bundle = ctx.bundle_id
        label = urls.clean_label(label)
        suppress = args.no_embed or (not args.embed and ctx.bundle_id in cfg["discord"]["no_embed_bundle_ids"])
        link = urls.build_link(label, self.url, suppress_embed=suppress)
        plan = typist.plan_for(link, select_label=cfg["label"]["select_label"] and bool(label))
        self.report = {"action": "paste-link", "text": link.text, "label": label, "label_source": mode, "guess": labeler.url_label(self.url, cfg),
                       "app": ctx.bundle_id, "suppress_embed": suppress, "plan": asdict(plan)}
        if self.dry:
            self.facts = {"modifiers_released": True, "arrows_sent": plan.lefts > 0}
        else:
            self.facts = typist.execute(plan, settle_ms=tc["paste_settle_ms"], modifier_timeout_ms=tc["modifier_release_timeout_ms"],
                                        restore_text=self.clipboard if (tc["restore_clipboard"] and args.url is None) else None)
            self.facts["timing"] = {**timing, **self.facts.get("timing", {})}
        self.pasted, self.label = True, label
        positioned = self.facts["arrows_sent"]
        self.selected = positioned and plan.select_left > 0
        self.label_chars = link.label_len
        self.expected_selection = len(urls._escape_label(label).encode("utf-16-le")) // 2 if self.selected else 0
        try:  # bookkeeping after the paste has happened: failures here must not trigger a second paste
            if tc["hop_out"] and positioned:
                logfile.private_write(self.state_file, json.dumps({"url": self.url, "ts": time.time(), "tail": link.tail_len}))
        except Exception:
            traceback.print_exc(file=sys.stderr)
        replaceable = positioned and link.label_exact and 0 < link.label_len <= typist.MAX_ARROWS
        if replaceable and args.no_context:
            replaceable = False   # --no-context promises not to look at the frontmost app or field, and the checks need that
        if replaceable and not self.dry:
            replaceable = self._anchor()
        return CONTINUE if replaceable else DONE

    def _anchor(self) -> bool:
        """Right after the first paste: what does the app say about the selection? A failed read, another app in front, or a
        selection other than the label we meant to select means no replacements at all. Apps that report no range are fine."""
        try:
            self.baseline = activity.last_input_time()
            for attempt in range(2):   # Accessibility can lag a moment behind the keystrokes that just ran
                if attempt:
                    time.sleep(0.1)
                sel = field_mod.read_selection()
                if sel.ok and (self.bundle is None or sel.bundle_id == self.bundle) and self._confirms_label(sel):
                    break
            else:
                self.notes["not_replaceable"] = (
                    "could not confirm the selection after the paste: "
                    f"read {'ok' if sel.ok else 'failed'}, app {sel.bundle_id!r} (expected {self.bundle!r}), "
                    f"selection location {sel.location!r} length {sel.length!r} (expected length {self.expected_selection})"
                    # what the selection holds is the user's own text in the failing cases, so only its size and whether it matched are logged
                    + ("" if sel.text is None else f", selected text {'matches' if sel.text == self._label_text() else 'differs'} ({len(sel.text)} characters)"))
                return False
        except Exception:
            traceback.print_exc(file=sys.stderr)
            return False
        if self.selected and sel.text is not None and sel.length is not None:
            self.skew = sel.length - self.expected_selection   # the text is exactly the label: the range's extra length is the app's own quirk
        self.anchor = sel
        if self.bundle is None:
            self.bundle = sel.bundle_id   # the early app lookup timed out; the one just made knows
        if sel.location is not None:
            own = len(urls._escape_label(self.label).encode("utf-16-le")) // 2
            self.label_start = sel.location if self.selected else sel.location - own
        return True

    def _label_text(self) -> str:
        """The label as it sits in the document (escaped), which is what a selection over it contains."""
        return urls._escape_label(self.label)

    def _confirms_label(self, sel) -> bool:
        """Is the selection just after the first paste the label we meant to select (or, with select_label off, an empty one)?
        The text itself decides when the app reports it: Firefox reports a selection range one longer than the text it
        selected, so comparing lengths alone would refuse every replacement there. Otherwise the length decides."""
        if self.selected and sel.text is not None:
            # the range may be longer than the text by the app's one-unit quirk (Firefox), never shorter and never by more
            return sel.text == self._label_text() and (sel.length is None or 0 <= sel.length - self.expected_selection <= 1)
        return sel.length is None or sel.length == self.expected_selection

    def _expected_range(self) -> tuple[int, int] | None:
        """(location, length) the selection should have now, or None when the app reports no positions."""
        if self.label_start is None:
            return None
        own = len(urls._escape_label(self.label).encode("utf-16-le")) // 2
        return (self.label_start, own + self.skew) if self.selected else (self.label_start + own, 0)

    def _precheck(self) -> bool:
        if not self.current():
            self.notes["dropped"] = "a newer hotkey press took over"
        elif not activity.untouched_since(self.baseline):
            self.notes["dropped"] = "a key or click happened since the last edit"
        else:
            return True
        return False

    def _guard(self, mode: str) -> bool:
        """Is everything still exactly as we left it? Runs right before the keystrokes; any doubt (including a failed read)
        means no. An app that never reports a selection (many Electron apps) is checked by app and activity only."""
        def no(why: str) -> bool:
            self.notes["dropped"] = f"{mode}: {why}"
            return False
        if not self.current():
            return no("a newer hotkey press took over")
        sel = field_mod.read_selection()
        if not sel.ok or (self.bundle and sel.bundle_id != self.bundle):
            return no("the frontmost app changed or could not be read")
        expected = self._expected_range()
        if self.selected and self.anchor.text is not None and sel.text is not None:
            if expected is not None and sel.location != expected[0]:
                return no("the selection is not where it was left")
            if sel.text != self._label_text():
                return no("the selected text is not the label")
            if expected is not None and sel.length is not None and sel.length != expected[1]:
                return no("the selection's length changed")
        elif self.anchor.length is not None and (expected is None or (sel.location, sel.length) != expected):
            return no("the selection is not where it was left")
        if not activity.untouched_since(self.baseline):
            return no("a key or click happened since the last edit")
        return True

    def _replace(self, mode: str, label: str, final: bool) -> str:
        cfg, tc = self.cfg, self.cfg["typing"]
        label = urls.clean_label(label)
        if label == self.label:
            self.notes.setdefault("skipped", f"{mode}: same label as already shown")
            return SKIPPED    # nothing to change: do not touch the document for it
        if urls.parse_clipboard_url(label) is not None:
            self.notes.setdefault("skipped", f"{mode}: the label is a URL")
            return SKIPPED    # many editors turn "paste a URL over selected text" into a link of their own
        m = urls.label_markup(label)
        countable = m.exact and 0 < m.chars <= typist.MAX_ARROWS
        if not countable and not final:
            self.notes.setdefault("skipped", f"{mode}: label not countable, waiting for a better one")
            return SKIPPED    # it would end every later replacement; wait for a better one if one can still come
        plan = typist.plan_replace(m.text, m.exact, m.chars, old_selected=self.selected, old_len=self.label_chars,
                                   select_label=cfg["label"]["select_label"])
        if not self.dry:
            ok = typist.replace_label(plan, guard=lambda: self._guard(mode), precheck=self._precheck, settle_ms=tc["paste_settle_ms"],
                                      modifier_timeout_ms=tc["modifier_release_timeout_ms"],
                                      restore_text=self.clipboard if (tc["restore_clipboard"] and self.args.url is None) else None)
            if not ok:
                self.notes.setdefault("dropped", f"{mode}: a modifier key was held")
                return DROPPED
            try:
                self.baseline = activity.last_input_time()
            except Exception:
                traceback.print_exc(file=sys.stderr)
                countable = False   # cannot guard the next replacement: this one is the last
        self.label = label
        self.selected = plan.select_left > 0
        self.label_chars = m.chars
        self.expected_selection = m.utf16 if self.selected else 0
        self.report["final_plan"] = asdict(plan)
        return CONTINUE if countable else DONE


if __name__ == "__main__":
    sys.exit(main(last_run=True))
