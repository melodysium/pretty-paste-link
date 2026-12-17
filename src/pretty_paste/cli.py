"""Entry point: read the clipboard, decide the label, paste `[label](url)`, leave the label selected."""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config as config_mod
from . import field as field_mod
from . import fetch, llm, typist, urls

MODES = ("url", "title", "llm")


@dataclass
class Decision:
    label: str
    source: str                       # "url" | "title" | "llm" | "empty" | "override"
    guess: str = ""
    page_title: str | None = None
    notes: dict = field(default_factory=dict)


def choose_label(url: str, cfg: config_mod.Config, *, mode: str, before: str = "", after: str = "",
                 app: str | None = None, page_title: str | None = None, page_author: str | None = None,
                 fetch_enabled: bool = True,
                 exclude_example_ids: frozenset = frozenset()) -> Decision:
    """The label pipeline (also used by scripts/eval.py): url guess -> page title -> model, each falling back."""
    guess = urls.heuristic_guess(url, cfg["label"]["slug_case"])
    d = Decision(label=guess.label, source="url", guess=guess.label)
    if mode == "url":
        return d

    if page_title is None and fetch_enabled:
        t0 = time.monotonic()
        page = fetch.fetch_page(url, cfg.data)
        page_title, page_author = (page.title, page.author) if page else (None, None)
        d.notes["fetch_ms"] = round((time.monotonic() - t0) * 1000)
    if page_title:
        d.page_title = fetch.clean_title(page_title, urls.brand_of(url))
        d.label, d.source = d.page_title, "title"
    if mode == "title":
        return d

    if fetch.host_skipped(url, cfg["fetch"]["skip_hosts"]):
        d.notes["llm_skipped"] = "host is in fetch.skip_hosts: not sent to a model"
        return d
    req = llm.Request(url=url, heuristic=guess.label, page_title=page_title, page_author=page_author, before=before, after=after, app=app,
                      exclude_example_ids=exclude_example_ids)
    t0 = time.monotonic()
    predicted = llm.predict(req, cfg)
    d.notes["llm_ms"] = round((time.monotonic() - t0) * 1000)
    if "llm_error" in req.extras:
        d.notes["llm_error"] = req.extras["llm_error"]
    if predicted:
        d.label, d.source = predicted, "llm"
    return d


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
    ap.add_argument("--mode", choices=MODES, help="override config mode")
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
    mode = args.mode or cfg["mode"]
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

    # Gather context concurrently: frontmost app + text around the caret (osascript), and the page title (network).
    need_label = args.label is None and not cfg["label"]["empty_label"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        want_text = mode == "llm" and cfg["context"]["read_field_text"] and cfg["llm"]["send_field_text"]
        f_field = None if args.no_context else pool.submit(field_mod.read_field, want_text)
        f_title = pool.submit(fetch.fetch_page, url, cfg.data) if (need_label and mode != "url" and not args.no_fetch) else None
        ctx = f_field.result() if f_field else field_mod.FieldContext()
        page = f_title.result() if f_title else None
        page_title, page_author = (page.title, page.author) if page else (None, None)
    if not cfg["context"]["read_field_text"]:
        ctx.before = ctx.after = ""

    if args.label is not None:
        decision = Decision(label=args.label, source="override")
    elif cfg["label"]["empty_label"]:
        decision = Decision(label="", source="empty")
    else:
        decision = choose_label(url, cfg, mode=mode, before=ctx.before, after=ctx.after, app=ctx.bundle_id,
                                page_title=page_title, page_author=page_author, fetch_enabled=False)

    decision.label = urls.clean_label(decision.label)
    suppress = args.no_embed or (not args.embed and ctx.bundle_id in cfg["discord"]["no_embed_bundle_ids"])
    link = urls.build_link(decision.label, url, suppress_embed=suppress)
    plan = typist.plan_for(link, select_label=cfg["label"]["select_label"] and bool(decision.label))
    elapsed = round((time.monotonic() - t_start) * 1000)

    report = {
        "action": "paste-link", "mode": mode, "text": link.text, "label": decision.label, "label_source": decision.source,
        "guess": decision.guess, "page_title": decision.page_title, "app": ctx.bundle_id, "suppress_embed": suppress,
        "plan": asdict(plan), "notes": decision.notes, "prepare_ms": elapsed,
    }
    if args.dry_run:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    facts = typist.execute(plan, settle_ms=tc["paste_settle_ms"], modifier_timeout_ms=tc["modifier_release_timeout_ms"],
                           restore_text=clipboard if (tc["restore_clipboard"] and args.url is None) else None)
    try:  # bookkeeping after the paste has happened: failures here must not trigger a second paste
        if tc["hop_out"] and facts["arrows_sent"]:
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(json.dumps({"url": url, "ts": time.time(), "tail": link.tail_len + (1 if plan.select_left else 0)}))
        _log(cfg, json.dumps({**report, **facts}, ensure_ascii=False))
    except Exception:
        traceback.print_exc(file=sys.stderr)
    if decision.notes.get("llm_error"):
        print(f"pretty-paste: model call failed, used {decision.source} label: {decision.notes['llm_error']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
