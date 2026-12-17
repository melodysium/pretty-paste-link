"""Predict a display label with a model. Provider-agnostic; every setting comes from config.

Providers
  claude_cli         the `claude` CLI in print mode: uses your own Claude Code login, no API key to manage
  anthropic          Messages API (needs a key: env var or key command)
  openai_compatible  /chat/completions on any base_url: OpenAI, Ollama, LM Studio, llama.cpp, gateways
  command            any shell command: JSON request on stdin, label on stdout (wire up anything)
  apple              on-device Apple Foundation Models via helpers/apple-fm.swift (no network, no key)
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
from urllib.parse import urlsplit, urlunsplit
from dataclasses import dataclass, field
from pathlib import Path

from .config import REPO_ROOT, Config
from .urls import clean_label

PLACEHOLDER = "{{examples}}"

# Curated default few-shot ids from examples/examples.jsonl: chosen for variety of *decisions*
# (what to leave out, when to use a demonstrative, slug vs title), not for volume.
DEFAULT_SHOT_IDS = [
    "anthropic-good-guys", "spotify-album", "spotify-track-2", "xkcd", "zyri-letter", "vrm",
    "fuck-stallman", "humans-need-not-apply", "asahi-luks", "genius-lyrics", "this-song",
    "mememe-arrangement", "outer-wilds-bonk", "a-meme",
]


@dataclass
class Request:
    url: str
    heuristic: str = ""
    page_title: str | None = None
    page_author: str | None = None
    before: str = ""
    after: str = ""
    app: str | None = None
    exclude_example_ids: frozenset = frozenset()   # eval only: keep an example out of its own prompt
    extras: dict = field(default_factory=dict)


def _clip(text: str, n: int, *, keep_end: bool) -> str:
    if len(text) <= n:
        return text
    return ("…" + text[-n:]) if keep_end else (text[:n] + "…")


def redact_url(url: str) -> str:
    """What a model gets to see of a URL: scheme, host and path. No credentials (userinfo), query or fragment, which
    is where tokens, magic-link ids and signed parameters live and where nothing a label needs is."""
    p = urlsplit(url)
    host = p.hostname or ""
    if ":" in host:   # urlsplit strips the brackets from an IPv6 literal; put them back
        host = f"[{host}]"
    if p.port:
        host += f":{p.port}"
    return urlunsplit((p.scheme, host, p.path, "", ""))


def format_request(req: Request, *, with_field: bool = True, side_chars: int = 400) -> str:
    lines = [f"URL: {redact_url(req.url)}"]
    if req.page_title:
        lines.append(f"Page title: {req.page_title}")
        if req.page_author:
            lines.append(f"Page author or channel: {req.page_author}")
    if req.heuristic:
        lines.append(f"Plain URL-based guess: {req.heuristic}")
    if with_field:
        lines.append(f"Text before the link: {json.dumps(_clip(req.before, side_chars, keep_end=True), ensure_ascii=False)}")
        lines.append(f"Text after the link: {json.dumps(_clip(req.after, side_chars, keep_end=False), ensure_ascii=False)}")
    return "\n".join(lines)


def format_example(ex: dict, side_chars: int = 160) -> str:
    req = Request(url=ex["url"], page_title=ex.get("page_title"), page_author=ex.get("page_author"), before=ex.get("before", ""), after=ex.get("after", ""))
    return f"<example>\n{format_request(req, side_chars=side_chars)}\nLabel: {ex['label']}\n</example>"


def load_examples(path: Path, ids: list[str] | None, limit: int, exclude: frozenset = frozenset()) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    rows = [r for r in rows if r.get("url")]
    by_id = {r["id"]: r for r in rows}
    chosen = [by_id[i] for i in (ids or DEFAULT_SHOT_IDS) if i in by_id and i not in exclude] or [r for r in rows if r["id"] not in exclude]
    return chosen[:limit]


def build_system_prompt(cfg: Config, exclude: frozenset = frozenset()) -> str:
    lc = cfg["llm"]
    pf = cfg.resolve_file(lc["system_prompt_file"])
    if pf is None:
        raise FileNotFoundError(f"system prompt file not found: {lc['system_prompt_file']}")
    prompt = pf.read_text()
    if PLACEHOLDER in prompt:
        ef = cfg.resolve_file(lc["examples_file"]) or (REPO_ROOT / "examples" / "examples.jsonl")
        shots = ""
        if ef.is_file():
            shots = "\n\n".join(format_example(e) for e in load_examples(ef, lc.get("example_ids"), lc["max_examples"], exclude))
        prompt = prompt.replace(PLACEHOLDER, shots)
    return prompt.strip()


def sanitize(raw: str, max_len: int = 100) -> str | None:
    """Models sometimes wrap or label their answer; reduce it to bare display text."""
    if not raw:
        return None
    text = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    text = re.sub(r"^(label|display text)\s*:\s*", "", text, flags=re.IGNORECASE)
    m = re.fullmatch(r"\[(.*)\]\(.*\)", text)  # model returned a whole link
    if m:
        text = m.group(1)
    text = text.strip().strip("`").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    text = clean_label(text, max_len)
    if not text or text.upper() in {"NONE", "N/A", "UNKNOWN"}:
        return None
    return text


# --------------------------------------------------------------------------- providers

_children: set = set()
_children_lock = threading.Lock()
_closed = False


def reopen() -> None:
    """Allow child processes again (each hotkey run starts open; kill_outstanding closes it at the end)."""
    global _closed
    with _children_lock:
        _closed = False


def kill_outstanding(close: bool = False) -> None:
    """Kill any model/key child still running and refuse to start new ones: the hotkey process is about to exit and its
    timers die with it, so an abandoned job thread must not be able to leave a child behind."""
    global _closed
    with _children_lock:
        _closed = _closed or close
        for proc in list(_children):
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass


def _run_shell(cmd, stdin: str | None, timeout: float, shell: bool = True) -> subprocess.CompletedProcess:
    """A child with a timeout can hang on grandchildren holding the pipes; run it in its own process group and kill the group.
    `cmd` is a shell string (shell=True) or an argv list (shell=False)."""
    with _children_lock:
        if _closed:
            raise RuntimeError("shutting down: not starting a new child process")
        proc = subprocess.Popen(cmd, shell=shell, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, start_new_session=True)
        _children.add(proc)
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:   # it exited just as the timer fired
            pass
        proc.communicate()
        raise
    finally:
        with _children_lock:
            _children.discard(proc)
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


MAX_ERROR_CHARS = 200


def describe_error(e: BaseException, timeout: float | None = None) -> str:
    """One short line about a failure, safe to log and show: never the command line (it holds the whole prompt, and a
    `command` provider's text may hold a token), and never more than MAX_ERROR_CHARS."""
    if isinstance(e, subprocess.TimeoutExpired):
        text = f"timed out after {e.timeout:g} s" if e.timeout else "timed out"
        return f"TimeoutExpired: {text}"
    if isinstance(e, subprocess.CalledProcessError):
        return f"CalledProcessError: exited {e.returncode}"
    text = " ".join(str(e).split())
    if len(text) > MAX_ERROR_CHARS:
        text = text[:MAX_ERROR_CHARS - 1] + "…"
    return f"{type(e).__name__}: {text}"


def _api_key(lc: dict, default_env: str = "") -> str | None:
    """A key comes only from what the user configured for *this* provider: a key command, an explicitly named
    environment variable, or the provider's own conventional variable (default_env). Never another provider's."""
    if lc.get("api_key_command"):
        try:
            out = _run_shell(lc["api_key_command"], None, 3)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except Exception:
            pass
    return os.environ.get(lc.get("api_key_env") or default_env or "-") or None


def _post_json(url: str, headers: dict, body: dict, timeout: float) -> dict:
    import urllib.request   # only the API providers need it: importing it costs ~20 ms on every hotkey press

    class _NoRedirects(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None   # urllib would forward Authorization / x-api-key to the new host

    p = urlsplit(url)
    authed = any(k.lower() in ("authorization", "x-api-key") for k in headers)
    if authed and p.scheme != "https" and (p.hostname or "") not in ("localhost", "127.0.0.1", "::1"):
        raise RuntimeError("refusing to send an API key over plain http to a non-local host")
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"content-type": "application/json", **headers})
    with urllib.request.build_opener(_NoRedirects()).open(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def _anthropic(system: str, user: str, lc: dict) -> str:
    key = _api_key(lc, "ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("no Anthropic API key (set ANTHROPIC_API_KEY, api_key_env or api_key_command)")
    data = _post_json(
        lc.get("base_url") or "https://api.anthropic.com/v1/messages",
        {"x-api-key": key, "anthropic-version": "2023-06-01"},
        {"model": lc["model"], "max_tokens": lc["max_tokens"], "temperature": lc["temperature"],
         "system": system, "messages": [{"role": "user", "content": user}]},
        lc["timeout_seconds"],
    )
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


def _openai_compatible(system: str, user: str, lc: dict) -> str:
    base = (lc.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    key = _api_key(lc)   # no default variable: another provider's key must never be sent to this base_url
    headers = {"authorization": f"Bearer {key}"} if key else {}
    data = _post_json(
        f"{base}/chat/completions", headers,
        {"model": lc["model"], "max_tokens": lc["max_tokens"], "temperature": lc["temperature"],
         "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
        lc["timeout_seconds"],
    )
    return data["choices"][0]["message"]["content"]


def _command(system: str, user: str, lc: dict) -> str:
    if not lc.get("command"):
        raise RuntimeError("provider=command needs llm.command")
    out = _run_shell(lc["command"], json.dumps({"system": system, "user": user, "model": lc["model"]}), lc["timeout_seconds"])
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or f"command exited {out.returncode}")
    return out.stdout


def claude_cli_argv(system: str, lc: dict) -> list[str]:
    """Headless, tool-less, settings-less `claude -p`: it only has to turn text into a label."""
    return [lc.get("claude_command") or "claude", "-p", "--model", lc["model"], "--no-session-persistence",
            "--tools", "", "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", "",
            "--system-prompt", system]


def _claude_cli(system: str, user: str, lc: dict) -> str:
    out = _run_shell(claude_cli_argv(system, lc), user, lc["timeout_seconds"], shell=False)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout).strip()[:200] or f"claude exited {out.returncode}")
    return out.stdout


def _apple(system: str, user: str, lc: dict) -> str:
    helper = ensure_apple_helper(lc.get("apple_helper") or None)
    payload = json.dumps({"system": system, "user": user, "max_tokens": lc["max_tokens"], "temperature": lc["temperature"]})
    out = _run_shell([str(helper)], payload, lc["timeout_seconds"], shell=False)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or f"apple-fm exited {out.returncode}")
    return out.stdout


def ensure_apple_helper(path: str | Path | None = None) -> Path:
    """The compiled helper must already exist: compiling takes seconds and must never happen on a hotkey press."""
    exe = Path(path or "~/.cache/pretty-paste/apple-fm").expanduser()
    if not exe.is_file():
        raise RuntimeError(f"apple helper not built at {exe}: run scripts/build-apple-helper.sh once (pass that path to it, or set [llm] apple_helper)")
    return exe


PROVIDERS = {"claude_cli": _claude_cli, "anthropic": _anthropic, "openai_compatible": _openai_compatible, "command": _command, "apple": _apple}


def predict(req: Request, cfg: Config) -> str | None:
    """Return a label, or None on any failure (caller falls back). Never raises."""
    lc = cfg["llm"]
    try:
        system = build_system_prompt(cfg, req.exclude_example_ids)
        user = format_request(
            req,
            with_field=lc["send_field_text"],
            side_chars=cfg["context"]["max_chars_each_side"],
        )
        if lc["provider"] == "apple" and not lc.get("apple_helper"):
            lc = {**lc, "apple_helper": str(cfg.cache_dir / "apple-fm")}   # the helper lives with the rest of the cache
        raw = PROVIDERS[lc["provider"]](system, user, lc)
        return sanitize(raw)
    except Exception as e:  # network, timeout, auth, bad config: all degrade to the fallback label
        req.extras["llm_error"] = describe_error(e)
        return None
