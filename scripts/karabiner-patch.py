#!/usr/bin/env python3
"""Insert the pretty-paste-link rules at the TOP of the selected profile in a karabiner.json.

Order matters: Karabiner uses the first matching manipulator, and an existing `CAPS + V` rule with
`optional: any` would otherwise swallow CAPS+Cmd+V. By default this only prints the patched JSON (or
writes --out); it never modifies the live file unless you pass --apply (which keeps a .bak beside it).

  scripts/karabiner-patch.py                      # patched JSON to stdout
  scripts/karabiner-patch.py --out /tmp/k.json    # then: karabiner_cli --lint-complex-modifications ...
  scripts/karabiner-patch.py --diff               # unified diff vs the current file
  scripts/karabiner-patch.py --apply              # edit in place (Karabiner reloads immediately!)
"""
import argparse, difflib, json, os, re, shutil, sys, tempfile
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
    ap.add_argument("--rules", type=Path, default=ROOT / "karabiner" / "pretty-paste-link.json")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--diff", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    original = args.target.read_text(encoding="utf-8")
    patched = text_patch(original, json.loads(args.rules.read_text(encoding="utf-8"))["rules"])

    if args.apply:
        if patched == original:
            print("nothing to do: the rules are already present (no backup written, file untouched)", file=sys.stderr)
            return
        real = Path(os.path.realpath(args.target))      # dotfile setups symlink karabiner.json: replace the real file, keep the link
        bak = real.with_name(real.name + ".bak")
        shutil.copy2(real, bak)
        # Karabiner reloads the moment the file changes: write a temp file and rename so it never sees a partial file.
        fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=".karabiner-patch-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(patched)
            shutil.copymode(real, tmp)
            os.replace(tmp, real)
        except BaseException:
            os.unlink(tmp)
            raise
        print(f"patched {real} (backup: {bak})", file=sys.stderr)
    elif args.out:
        args.out.write_text(patched, encoding="utf-8")
    elif args.diff:
        sys.stdout.writelines(difflib.unified_diff(original.splitlines(True), patched.splitlines(True), "karabiner.json", "karabiner.json (patched)"))
    else:
        sys.stdout.write(patched)


if __name__ == "__main__":
    main()
