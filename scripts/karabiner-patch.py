#!/usr/bin/env python3
"""Insert the pretty-paste rules at the TOP of the selected profile in a karabiner.json.

Order matters: Karabiner uses the first matching manipulator, and an existing `CAPS + V` rule with
`optional: any` would otherwise swallow CAPS+Cmd+V. By default this only prints the patched JSON (or
writes --out); it never modifies the live file unless you pass --apply (which keeps a .bak beside it).

  scripts/karabiner-patch.py                      # patched JSON to stdout
  scripts/karabiner-patch.py --out /tmp/k.json    # then: karabiner_cli --lint-complex-modifications ...
  scripts/karabiner-patch.py --diff               # unified diff vs the current file
  scripts/karabiner-patch.py --apply              # edit in place (Karabiner reloads immediately!)
"""
import argparse, difflib, json, re, shutil, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TARGET = Path("~/.config/karabiner/karabiner.json").expanduser()


def dump(data) -> str:
    return json.dumps(data, indent=4, sort_keys=True, ensure_ascii=False) + "\n"


def structural_patch(data: dict, new_rules: list[dict]) -> dict:
    profile = next((p for p in data["profiles"] if p.get("selected")), data["profiles"][0])
    rules = profile.setdefault("complex_modifications", {}).setdefault("rules", [])
    have = {r.get("description") for r in rules}
    rules[0:0] = [r for r in new_rules if r["description"] not in have]
    return data


def text_patch(original: str, new_rules: list[dict]) -> str:
    """Insert the rules textually, right after the selected profile's `"rules": [`, so the user's
    own formatting everywhere else is untouched (the file is tracked in dotfiles; keep the diff small).
    Result is verified equal to the structural patch; on any doubt we raise instead of guessing."""
    data = json.loads(original)
    profile = next((p for p in data["profiles"] if p.get("selected")), data["profiles"][0])
    have = {r.get("description") for r in profile["complex_modifications"]["rules"]}
    fresh = [r for r in new_rules if r["description"] not in have]
    if not fresh:
        return original
    cm_at = original.index('"complex_modifications"')
    m = re.compile(r'"rules"\s*:\s*\[[ \t]*\n([ \t]*)').search(original, cm_at)
    if not m:
        raise SystemExit("couldn't find a multi-line \"rules\": [ in complex_modifications; refusing to guess")
    indent = m.group(1)
    block = ",\n".join("\n".join(indent + line for line in json.dumps(r, indent=4, sort_keys=True, ensure_ascii=False).splitlines()) for r in fresh)
    patched = original[: m.start(1)] + block + ",\n" + indent + original[m.end(1):]
    if json.loads(patched) != structural_patch(json.loads(original), new_rules):
        raise SystemExit("text patch did not match structural patch; refusing")
    return patched


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=Path, default=DEFAULT_TARGET)
    ap.add_argument("--rules", type=Path, default=ROOT / "karabiner" / "pretty-paste.json")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--diff", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    original = args.target.read_text()
    patched = text_patch(original, json.loads(args.rules.read_text())["rules"])

    if args.apply:
        shutil.copy2(args.target, str(args.target) + ".bak")
        args.target.write_text(patched)
        print(f"patched {args.target} (backup: {args.target}.bak)", file=sys.stderr)
    elif args.out:
        args.out.write_text(patched)
    elif args.diff:
        sys.stdout.writelines(difflib.unified_diff(original.splitlines(True), patched.splitlines(True), "karabiner.json", "karabiner.json (patched)"))
    else:
        sys.stdout.write(patched)


if __name__ == "__main__":
    main()
