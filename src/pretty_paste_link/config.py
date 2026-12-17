"""Configuration: built-in defaults, overridden by a TOML file.

Search order for the file (first that exists wins):
  1. $PRETTY_PASTE_LINK_CONFIG
  2. ~/.config/pretty-paste-link/config.toml
  3. <repo>/config/config.toml  (the checked-in defaults)
"""

from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

DEFAULTS: dict = {
    # Where pretty-paste-link keeps its own files: the log, the "newest press" marker, hop-out state, the notification de-duplication
    # record and the optional Apple helper. Must be absolute or start with "~". (The Karabiner rule's own stderr.log, a last
    # resort for crashes before this file is read, stays at ~/.cache/pretty-paste-link/stderr.log: the rule cannot read this file.)
    "cache_dir": "~/.cache/pretty-paste-link",
    # A priority list (a TOML array such as ["llm", "title", "url"]; a comma-separated string still works). All listed modes run at once; the label on screen is
    # always the answer of the earliest listed mode that has arrived, replaced in place as better ones come in.
    #   url   : instant guess from the URL alone (nothing may be listed after it)
    #   title : the page's <title>/og:title
    #   llm   : ask a model; it always sees the page title too (the fetch is part of this mode)
    "mode": ["url"],
    "url": {
        # Remove well-known tracking parameters from the pasted URL. Off by default (the URL is pasted exactly as copied).
        # Conservative on purpose: only an explicit allow-list is ever removed; every other parameter, the fragment,
        # and signed/expiring URLs are left untouched. Add your own names under extra_params.
        "strip_tracking": False,
        "extra_params": [],
    },
    "label": {
        "slug_case": "preserve",   # "preserve" | "title"
        "select_label": True,      # leave the label selected so typing replaces it
        "empty_label": False,      # paste `[](url)` with the caret inside the brackets, no guess at all
    },
    "typing": {
        "paste_settle_ms": 120,    # wait after Cmd+V before moving the caret (apps paste asynchronously)
        "modifier_release_timeout_ms": 1500,  # wait for physical Cmd/Opt/Ctrl/Shift to be up before arrows
        "restore_clipboard": True, # put the original URL back on the clipboard afterwards
        "hop_out": False,          # a 2nd press shortly after jumps the caret past the link
        "hop_out_window_seconds": 30,
    },
    "discord": {
        # Frontmost-app bundle ids where the destination gets wrapped in <...> to suppress the embed card.
        # (Browsers can't be detected this way: use the --no-embed hotkey variant for Discord-in-browser.)
        "no_embed_bundle_ids": ["com.hnc.Discord"],
    },
    "fetch": {
        "timeout_seconds": 1.0,   # page-title fetch; on timeout the URL guess is used
        "max_bytes": 262144,
        "user_agent": "pretty-paste-link/0.1 (+local hotkey tool)",
        "skip_hosts": [],          # glob patterns, e.g. ["*.example-corp.com"]: never requested, never sent to a model
    },
    "context": {
        "read_field_text": True,   # best effort: text around the caret via the Accessibility API
        "max_chars_each_side": 400,
    },
    "llm": {
        # "claude_cli" (the `claude` CLI: runs through your own Claude Code login, no API key)
        # | "command" (any program) | "anthropic" (direct API, key needed) | "openai_compatible" | "apple" (on-device)
        "provider": "claude_cli",
        "model": "haiku",          # claude_cli takes an alias ("haiku") or full id; anthropic wants a full id
        "claude_command": "claude",
        "base_url": "",            # openai_compatible only, e.g. http://localhost:11434/v1
        "api_key_env": "",         # name of an env var holding the key; anthropic also tries ANTHROPIC_API_KEY, others never default
        "api_key_command": "",     # shell command printing the key, e.g. `security find-generic-password -s pretty-paste-link -w`
        "command": "",             # provider=command: reads JSON request on stdin, prints the label
        "timeout_seconds": 5.0,   # model call; on timeout this mode has no answer (the model starts after the page fetch, so fetch + model)
        "max_tokens": 40,
        "temperature": 0.2,
        "system_prompt_file": "system-prompt.md",
        "examples_file": "",       # path to examples.jsonl used to fill {{examples}} in the prompt
        "max_examples": 12,
        "send_field_text": True,   # include text around the caret in the request
        "apple_helper": "",        # provider=apple: path of the compiled helper; "" = <cache_dir>/apple-fm
    },
    # One line per hotkey press: the URL, the label and what each mode answered (so it holds URLs: see the README's privacy section).
    # Errors are written even when the log is disabled.
    "log": {
        "enabled": True,
        "file": "",                # "" = <cache_dir>/pretty-paste-link.log
        "max_lines": 1000,         # the oldest lines are dropped as new ones are appended; 0 = never trim
    },
    # What to do, besides writing the log, when something goes wrong while you are using the hotkey.
    "notify": {
        # Any of: "notification" (a macOS notification with actions; needs the helper from scripts/build-notify-helper.sh, else a dialog is shown), "sound", "dialog" (a window that takes focus: it can swallow what you type next),
        # "command" (your own program: gets the text in $PRETTY_PASTE_LINK_ERROR and the kind in $PRETTY_PASTE_LINK_ERROR_KIND), "none".
        "methods": ["notification"],
        "repeat_after_minutes": 0,    # 0 = announce every time; N = the same error is announced again only after N minutes (it is always logged)
        "sound_file": "/System/Library/Sounds/Basso.aiff",
        "dialog_seconds": 15,         # a dialog closes itself after this long
        "command": "",
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def find_config_path(env: dict | None = None) -> Path | None:
    env = os.environ if env is None else env
    candidates = []
    if env.get("PRETTY_PASTE_LINK_CONFIG"):
        candidates.append(Path(env["PRETTY_PASTE_LINK_CONFIG"]).expanduser())
    candidates.append(Path("~/.config/pretty-paste-link/config.toml").expanduser())
    candidates.append(REPO_ROOT / "config" / "config.toml")
    for c in candidates:
        if c.is_file():
            return c
    return None


class Config:
    def __init__(self, data: dict, path: Path | None):
        self.data = data
        self.path = path

    def __getitem__(self, key):
        return self.data[key]

    @property
    def cache_dir(self) -> Path:
        p = Path(self.data["cache_dir"]).expanduser()
        return p if p.is_absolute() else Path.home() / p

    @property
    def log_path(self) -> Path:
        name = self.data["log"]["file"]
        if not name:
            return self.cache_dir / "pretty-paste-link.log"
        p = Path(name).expanduser()
        return p if p.is_absolute() else self.cache_dir / p

    @property
    def base_dir(self) -> Path:
        return self.path.parent if self.path else REPO_ROOT / "config"

    def resolve_file(self, name: str) -> Path | None:
        """Resolve a file named in the config relative to the config's directory, then the repo's."""
        if not name:
            return None
        p = Path(name).expanduser()
        for cand in ([p] if p.is_absolute() else [self.base_dir / p, REPO_ROOT / "config" / p, REPO_ROOT / p]):
            if cand.is_file():
                return cand
        return None


def defaults() -> Config:
    """The built-in defaults only: ignores every config file (for tests, evals and scripts that must be hermetic)."""
    return Config(copy.deepcopy(DEFAULTS), None)


def load(path: Path | None = None, env: dict | None = None) -> Config:
    path = path or find_config_path(env)
    data = DEFAULTS
    if path:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
        if "send_page_title" in raw.get("llm", {}):
            import sys
            print(f"pretty-paste-link: {path}: llm.send_page_title is no longer an option (the model always gets the page title); "
                  "use fetch.skip_hosts or --no-fetch to keep a page away from it", file=sys.stderr)
        data = _merge(DEFAULTS, raw)
    cfg = Config(copy.deepcopy(data), path)
    _sanitize(cfg.data)
    return cfg


def _sanitize(data: dict) -> None:
    """A value of the wrong type in the config must not make every press fail: use the default and say so on stderr."""
    import sys

    def fallback(where: str, got) -> None:
        print(f"pretty-paste-link: ignoring {where} = {got!r}: using the default", file=sys.stderr)

    for section in ("log", "notify"):   # `notify = "x"` would replace the whole table
        if not isinstance(data[section], dict):
            fallback(section, data[section])
            data[section] = copy.deepcopy(DEFAULTS[section])

    if not isinstance(data["cache_dir"], str) or not data["cache_dir"].strip() or data["cache_dir"].strip() in (".", ".."):
        fallback("cache_dir", data["cache_dir"])
        data["cache_dir"] = DEFAULTS["cache_dir"]
    methods = data["notify"]["methods"]
    if isinstance(methods, str):
        data["notify"]["methods"] = [methods]
    elif not isinstance(methods, list) or not all(isinstance(m, str) for m in methods):
        fallback("notify.methods", methods)
        data["notify"]["methods"] = list(DEFAULTS["notify"]["methods"])
    for section, key in (("log", "max_lines"), ("notify", "repeat_after_minutes"), ("notify", "dialog_seconds")):
        v = data[section][key]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            fallback(f"{section}.{key}", v)
            data[section][key] = DEFAULTS[section][key]
    if not isinstance(data["log"]["file"], str):
        fallback("log.file", data["log"]["file"])
        data["log"]["file"] = ""
