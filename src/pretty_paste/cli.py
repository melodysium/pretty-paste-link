"""Entry point: read the clipboard, decide the label, paste `[label](url)`, leave the label selected.

With several modes listed (`mode = "llm, title, url"`) they all run at once: the first answer is pasted, and each better
answer (an earlier mode in the list) replaces the label in place, as long as the user has not typed, clicked or moved on.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from dataclasses import asdict
from pathlib import Path

from . import activity
from . import config as config_mod
from . import field as field_mod
from . import fetch, labeler, modes as modes_mod, typist, urls
from .field import FieldContext
from .labeler import Decision, Once, choose_label   # noqa: F401  (choose_label: used by scripts/eval.py and tests)
from .modes import CONTINUE, DONE, DROPPED


def _state_path() -> Path:
    return Path("~/.cache/pretty-paste/state.json").expanduser()


def _log(cfg: config_mod.Config, message: str) -> None:
    lc = cfg["log"]
    if not lc["enabled"]:
        return
    p = Path(lc["file"]).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as f:
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="pretty-paste", description=__doc__)
    ap.add_argument("--config", type=Path, help="config file (default: see config.py)")
    ap.add_argument("--mode", help="override config mode: one of url, title, llm, or a comma-separated priority list such as \"llm, title, url\"")
    ap.add_argument("--url", help="use this instead of the clipboard")
    ap.add_argument("--label", help="skip prediction and use this label")
    ap.add_argument("--no-embed", action="store_true", help="wrap the destination in <...> (Discord: no preview card)")
    ap.add_argument("--embed", action="store_true", help="never wrap, even in an app configured for no-embed")
    ap.add_argument("--dry-run", action="store_true", help="print what would be pasted and typed; touch nothing")
    ap.add_argument("--no-context", action="store_true", help="don't read the frontmost app / text field")
    ap.add_argument("--no-fetch", action="store_true", help="don't fetch the page title")
    return ap


def main(argv: list[str] | None = None) -> int:
    """Karabiner has already swallowed the real Cmd+V, so an error here must never mean "nothing pasted"."""
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except Exception:
        traceback.print_exc(file=sys.stderr)  # Karabiner's rule appends stderr to ~/.cache/pretty-paste/stderr.log
        if not args.dry_run and not typist.attempted_paste:
            try:
                typist.wait_modifiers_released(1000)
                typist.plain_paste()
            except Exception:
                traceback.print_exc(file=sys.stderr)
        return 1


def _run(args: argparse.Namespace) -> int:
    cfg = config_mod.load(args.config)
    t_start = time.monotonic()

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
    state_file = _state_path()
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
    modes = modes_mod.parse_modes(args.mode if args.mode is not None else cfg["mode"]) if need_label else []
    notes: dict = {}
    want_text = "llm" in modes and cfg["context"]["read_field_text"] and cfg["llm"]["send_field_text"] and not args.no_context

    # Everything slow starts now, in parallel: frontmost app, text around the caret, the page fetch (shared by title and llm).
    bundle_once = None if args.no_context else Once(field_mod.read_field, False, timeout=labeler.FIELD_LIMIT_S)
    text_once = Once(field_mod.read_field, True, timeout=labeler.FIELD_LIMIT_S) if want_text else None
    needs_fetch = bool({"title", "llm"} & set(modes)) and not args.no_fetch
    fetch_once = labeler.start_fetch(url, cfg) if needs_fetch else None

    def page():
        return fetch_once.wait() if fetch_once else None

    def llm_job():
        ctx = (text_once.wait() if text_once else None) or FieldContext(bundle_id=bundle_once.peek().bundle_id if bundle_once and bundle_once.peek() else None)
        return labeler.llm_label(url, cfg, page(), ctx, notes=notes)

    jobs = {
        "url": lambda: labeler.url_label(url, cfg),
        "title": lambda: labeler.title_label(url, page()),
        "llm": llm_job,
    }
    display = Display(url=url, cfg=cfg, args=args, clipboard=clipboard, bundle_once=bundle_once, dry=args.dry_run, state_file=state_file)

    if args.label is not None:
        events, shown = [], None
        display.show("override", args.label, first=True)
        events.append(modes_mod.Event("override", args.label, 0, "paste"))
    elif cfg["label"]["empty_label"]:
        display.show("empty", "", first=True)
        events = [modes_mod.Event("empty", "", 0, "paste")]
    else:
        limit = max(labeler.fetch_limit(cfg) if needs_fetch else 0.0, labeler.FIELD_LIMIT_S + 0.5 if want_text else 0.0) \
            + (labeler.llm_limit(cfg) if "llm" in modes else 0.0) + 0.5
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
        print(f"pretty-paste: model call failed: {notes['llm_error']}", file=sys.stderr)
    return 0


class Display:
    """Puts labels on screen: the first paste, then in-place replacements while nothing has moved."""

    def __init__(self, *, url: str, cfg: config_mod.Config, args: argparse.Namespace, clipboard: str, bundle_once, dry: bool, state_file: Path):
        self.url, self.cfg, self.args, self.clipboard, self.bundle_once, self.dry, self.state_file = url, cfg, args, clipboard, bundle_once, dry, state_file
        self.pasted = False
        self.label = ""
        self.report: dict = {}
        self.facts: dict = {}
        self.notes: dict = {}
        self.bundle: str | None = None
        self.baseline = 0.0
        self.selected = False       # the label is currently selected (else the caret is right after it)
        self.label_chars = 0
        self.expected_selection = 0  # UTF-16 units the Accessibility selection should have if nothing has moved

    def show(self, mode: str, label: str, *, first: bool) -> str:
        try:
            return self._first(mode, label) if first else self._replace(mode, label)
        except typist.KeystrokeError:
            raise
        except Exception:
            if first:
                raise
            traceback.print_exc(file=sys.stderr)   # a failed upgrade must not undo or repeat the paste that already happened
            return DROPPED

    def _first(self, mode: str, label: str) -> str:
        cfg, args, tc = self.cfg, self.args, self.cfg["typing"]
        ctx = (self.bundle_once.wait() if self.bundle_once else None) or FieldContext()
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
            self.baseline = activity.last_input_time()
        self.pasted, self.label = True, label
        positioned = self.facts["arrows_sent"]
        self.selected = positioned and plan.select_left > 0
        self.label_chars = link.label_len
        self.expected_selection = len(urls._escape_label(label).encode("utf-16-le")) // 2 if self.selected else 0
        try:  # bookkeeping after the paste has happened: failures here must not trigger a second paste
            if tc["hop_out"] and positioned:
                self.state_file.parent.mkdir(parents=True, exist_ok=True)
                self.state_file.write_text(json.dumps({"url": self.url, "ts": time.time(), "tail": link.tail_len}))
        except Exception:
            traceback.print_exc(file=sys.stderr)
        replaceable = positioned and link.label_exact and 0 < link.label_len <= typist.MAX_ARROWS
        return CONTINUE if replaceable else DONE

    def _replace(self, mode: str, label: str) -> str:
        cfg, tc = self.cfg, self.cfg["typing"]
        if not self.dry:
            sel = field_mod.read_selection()
            if self.bundle and sel.bundle_id and sel.bundle_id != self.bundle:
                self.notes["dropped"] = f"{mode}: frontmost app changed"
                return DROPPED
            if sel.length is not None and sel.length != self.expected_selection:
                self.notes["dropped"] = f"{mode}: the selection is not where it was left"
                return DROPPED
            if not activity.untouched_since(self.baseline):
                self.notes["dropped"] = f"{mode}: a key or click happened since the last edit"
                return DROPPED
        label = urls.clean_label(label)
        m = urls.label_markup(label)
        plan = typist.plan_replace(m.text, m.exact, m.chars, old_selected=self.selected, old_len=self.label_chars,
                                   select_label=cfg["label"]["select_label"])
        if not self.dry:
            if not typist.replace_label(plan, settle_ms=tc["paste_settle_ms"], modifier_timeout_ms=tc["modifier_release_timeout_ms"],
                                        restore_text=self.clipboard if (tc["restore_clipboard"] and self.args.url is None) else None):
                self.notes["dropped"] = f"{mode}: a modifier key was held"
                return DROPPED
            self.baseline = activity.last_input_time()
        self.label = label
        self.selected = plan.select_left > 0
        self.label_chars = m.chars
        self.expected_selection = m.utf16 if self.selected else 0
        self.report["final_plan"] = asdict(plan)
        return CONTINUE if (m.exact and 0 < m.chars <= typist.MAX_ARROWS) else DONE


if __name__ == "__main__":
    sys.exit(main())
