#!/usr/bin/env python3
"""Score label prediction against the maintainer's real labels (examples/examples.jsonl).

Each example is evaluated with its own entry removed from the few-shot prompt, so a model cannot just
copy the answer. Page titles/authors come from the stored fixture fields (no network), so runs are repeatable.

  scripts/eval.py --mode url
  scripts/eval.py --mode title
  scripts/eval.py --mode llm --provider apple            # on-device, no key
  scripts/eval.py --mode llm --provider anthropic        # needs a key (see config)
  scripts/eval.py --mode llm --provider command --command './my-model.sh'
  scripts/eval.py --mode llm --no-context                # drop before/after text, to measure what context buys

"match" = identical after case/punctuation folding; "close" = similarity >= 0.75 or one contains the other.
"""
import argparse, difflib, json, re, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pretty_paste import cli, config, fetch  # noqa: E402


def fold(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s%&]", " ", s.casefold()).split())


def score(pred: str, truth: str) -> str:
    a, b = fold(pred), fold(truth)
    if a == b:
        return "match"
    if difflib.SequenceMatcher(None, a, b).ratio() >= 0.75 or (a and b and (a in b or b in a)):
        return "close"
    return "miss"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("url", "title", "llm"))
    ap.add_argument("--export-batch", type=Path, metavar="DIR", help="write 2-fold prompt files for an external model, then exit")
    ap.add_argument("--score-batch", type=Path, nargs="+", metavar="ANSWERS", help="score answer files ({id: label}) from --export-batch, then exit")
    ap.add_argument("--provider"); ap.add_argument("--model"); ap.add_argument("--base-url"); ap.add_argument("--command")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--no-context", action="store_true", help="omit text before/after the link")
    ap.add_argument("--no-title", action="store_true", help="omit page title/author")
    ap.add_argument("--only", help="comma-separated example ids")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if not (args.mode or args.export_batch or args.score_batch):
        ap.error("--mode is required")
    cfg = config.load(env={"PRETTY_PASTE_CONFIG": ""})
    cfg.data["fetch"]["skip_hosts"] = ["*"]  # belt and braces: eval never touches the network for titles
    lc = cfg["llm"]
    lc["timeout_seconds"] = args.timeout
    for k, v in (("provider", args.provider), ("model", args.model), ("base_url", args.base_url), ("command", args.command)):
        if v:
            lc[k] = v
    if args.no_context:
        lc["send_field_text"] = False

    rows = [json.loads(l) for l in (ROOT / "examples" / "examples.jsonl").read_text().splitlines() if l.strip()]
    rows = [r for r in rows if r["url"]]
    if args.only:
        rows = [r for r in rows if r["id"] in args.only.split(",")]

    if args.export_batch:
        from pretty_paste import llm
        args.export_batch.mkdir(parents=True, exist_ok=True)
        for k in (0, 1):
            fold = [r for i, r in enumerate(rows) if i % 2 == k]
            system = llm.build_system_prompt(cfg, frozenset(r["id"] for r in fold))
            items = [{"id": r["id"], "user": llm.format_request(llm.Request(
                url=r["url"], page_title=None if args.no_title else r.get("page_title"), page_author=None if args.no_title else r.get("page_author"),
                before=r["before"], after=r["after"]), with_field=not args.no_context, side_chars=cfg["context"]["max_chars_each_side"])}
                for r in fold]
            (args.export_batch / f"fold{k}.json").write_text(json.dumps({"system": system, "items": items}, ensure_ascii=False, indent=1))
            print(f"wrote fold{k}.json: {len(items)} items, system prompt {len(system)} chars")
        return
    if args.score_batch:
        truth = {r["id"]: r["label"] for r in rows}
        counts = {"match": 0, "close": 0, "miss": 0}
        for path in args.score_batch:
            for id_, pred in json.loads(path.read_text()).items():
                v = score(pred, truth[id_]); counts[v] += 1
                print({"match": "✓", "close": "~", "miss": "✗"}[v], f"{id_:22} {pred!r:60} (hers: {truth[id_]!r})")
        n = sum(counts.values())
        print(f"\n{dict(counts, n=n, match_or_close_pct=round(100 * (counts['match'] + counts['close']) / max(n, 1)))}")
        return

    results, counts = [], {"match": 0, "close": 0, "miss": 0}
    for r in rows:
        t0 = time.monotonic()
        d = cli.choose_label(
            r["url"], cfg, mode=args.mode, before=r["before"], after=r["after"],
            page_title=None if args.no_title else r.get("page_title"),
            page_author=None if args.no_title else r.get("page_author"),
            fetch_enabled=False, exclude_example_ids=frozenset({r["id"]}),
        )
        if d.page_title and args.mode == "title":
            d.label = fetch.clean_title(r["page_title"])
        verdict = score(d.label, r["label"])
        counts[verdict] += 1
        results.append({"id": r["id"], "truth": r["label"], "pred": d.label, "source": d.source, "verdict": verdict,
                        "ms": round((time.monotonic() - t0) * 1000), "error": d.notes.get("llm_error")})
        if not args.json:
            mark = {"match": "✓", "close": "~", "miss": "✗"}[verdict]
            print(f"{mark} {r['id']:22} {d.source:5} {d.label!r:60} (hers: {r['label']!r})" + (f"  !! {d.notes['llm_error']}" if d.notes.get("llm_error") else ""))
    n = len(rows)
    summary = {"mode": args.mode, "provider": lc["provider"] if args.mode == "llm" else None, "n": n, **counts,
               "match_or_close_pct": round(100 * (counts["match"] + counts["close"]) / max(n, 1))}
    print(json.dumps(summary) if args.json else f"\n{summary}")
    if args.json:
        print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()
