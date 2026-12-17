#!/usr/bin/env python3
"""Fetch the live page title for each example URL and store it as `page_title` (with the fetch date).

Why: few-shot examples in the prompt should show the model the same inputs it will get at run time
(URL + page title + surrounding text), paired with what the user actually wrote. Titles drift, so each
is stamped. Only public URLs from examples.jsonl are requested (plain GET, no credentials).

Usage: scripts/enrich_examples.py [--write]
"""
import argparse, datetime, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pretty_paste import config, fetch  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--write", action="store_true")
args = ap.parse_args()

cfg = config.load(env={"PRETTY_PASTE_CONFIG": ""}).data
cfg["fetch"]["timeout_seconds"] = 6
path = ROOT / "examples" / "examples.jsonl"
rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
today = datetime.date.today().isoformat()
for r in rows:
    if not r["url"]:
        continue
    page = fetch.fetch_page(r["url"], cfg)
    print(f"{r['id']:24} {(page.title, page.author, page.via) if page else None!r}")
    if page:
        r["page_title"], r["page_title_fetched"] = page.title, today
        if page.author:
            r["page_author"] = page.author
if args.write:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    print("written")
