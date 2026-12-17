README: 🤖 AI-generated  
Underlying work: 🤖 AI, minimal human oversight  
usage: Sonnet 5.5 + Haiku 5.5 · Claude Code · ~32.0M tokens (30.5M cache reads, 1.2M new input, 332k output) across 3 subagents · ~$9.85 est.

---

> **Disclaimer: this project is fully vibe coded.** Claude (via Claude Code) wrote all of the code, tests and docs here, and
> the maintainer who directed it has not reviewed the code themself. Its unit tests pass (with every keystroke, clipboard and
> input query stubbed), and the maintainer has tried the basic paste in real apps and reports it working pretty well, but
> **there has been no systematic live testing, and the in-place label replacement (several modes at once) has not been run live
> at all**. Read the source before you rely on it. Bug reports and pull requests are welcome.

# pretty-paste

**CAPS + Command + V** turns a URL on your clipboard into a Markdown inline link, `[label](url)`, and leaves the label
*selected* so you can type over it. For macOS, using [Karabiner-Elements](https://karabiner-elements.pqrs.org/) for the hotkey.

```
clipboard: https://nothinghuman.substack.com/p/anthropic-are-the-good-guys
press:     CAPS+Cmd+V
result:    [anthropic are the good guys](https://nothinghuman.substack.com/p/anthropic-are-the-good-guys)
            └──────── selected, caret here ───────┘
```

If the clipboard isn't a single http(s) URL, it pastes normally, so the shortcut is always safe to press. The intent, the
manual workflow it replaces, and the real examples it was designed against are in [docs/intent.md](docs/intent.md) and
[examples/examples.md](examples/examples.md); the reasoning behind each choice is in [docs/decisions.md](docs/decisions.md).

## Status

| Piece | State |
|---|---|
| URL parsing, label heuristic, Markdown building (escaping, parentheses, `<url>` for Discord) | built; unit tested |
| Page-title fetch, including YouTube and Spotify via oEmbed | built; checked against the live example URLs |
| Model labels: `claude` CLI, any shell command, Anthropic API, OpenAI-compatible endpoints, Apple on-device | built; request shapes tested against a local fake server; the Apple provider run for real; the `claude` CLI provider only against a stub |
| Cautious tracking-parameter stripping (opt-in) | built; unit tested |
| Failure safety: crash falls back to a plain paste; clipboard always restored; labels sanitized; fetches bounded | built; unit tested; reviewed by a read-only subagent |
| Eval harness against the maintainer's real labels | built (results below) |
| Karabiner rules and a non-destructive patcher | built; pass `karabiner_cli --lint-complex-modifications`; installed by the maintainer |
| Live typing into an app (paste, arrow keys, label selection, timing) | tried informally by the maintainer, reported working; no systematic testing |
| Several modes at once, replacing the label in place (`mode = "llm, title, url"`) | built; unit tested with all keystrokes, clipboard and input queries stubbed; **not run live** |
| Reading the text around the caret (Accessibility API) | written and parser-tested; **not run live** |

## How it works

1. Karabiner runs `pretty-paste` when CAPS is held and you press Cmd+V ([karabiner/pretty-paste.json](karabiner/pretty-paste.json)).
2. It reads the clipboard, picks a label (see modes), and builds `[label](url)`.
3. It puts that on the clipboard, sends Cmd+V through System Events, then sends left-arrows to the end of the label and
   shift+left-arrows to select it, then restores your clipboard.

Why paste instead of typing: editors auto-pair `[` and `(` when typed, which would corrupt the link. Why wait for modifiers:
Karabiner's Cmd may still be down when the arrows go out, and Cmd+Left means "start of line"; the tool waits (up to 1.5 s)
for Cmd/Shift/Option/Ctrl to be released first.

### Modes (`mode` in the config)

| mode | the label comes from | cost |
|---|---|---|
| `url` (default) | the URL alone: the last path segment as words, or site + kind for opaque ids ("YouTube video", "Spotify track", "xkcd 3338", "my-repo PR 42") | instant, offline |
| `title` | the page's title (oEmbed for YouTube/Spotify, otherwise `og:title` or `<title>`) with a trailing site name removed | one HTTP request, 1 s timeout |
| `llm` | a model that sees the URL, the page title and channel, and the text before and after the caret | the same page fetch as `title`, then the model call |

`mode` is a priority list, comma-separated (`mode = "llm, title, url"`) or a TOML array (`mode = ["llm", "title", "url"]`), and all
listed modes start at once. The first answer is pasted immediately; whenever a mode that is *earlier* in the list answers, it replaces
the label in place. With `"llm, title, url"` you get the URL guess instantly, then the page title when the fetch returns, then the
model's label when it does. A mode with no answer (timeout, failure, no title) is skipped. If no listed mode answers, the plain URL
guess is pasted. Rules, checked when the config loads: each mode at most once, and nothing after `url` (it always answers
instantly, so a later mode could never be shown). `llm` always includes the page fetch (a model that has read the title does much
better), so it shares the fetch with `title` and starts its call when that finishes; `--no-fetch` and `fetch.skip_hosts` still
switch the fetch off, and a skipped host never reaches the model.

A replacement happens only while it is safe, and any doubt, including a check that cannot be read, drops it and every later
one (your text is never touched on a guess). Immediately before the keystrokes (after waiting for held modifier keys) it checks that:

- no newer hotkey press has started (each press claims `~/.cache/pretty-paste/active`; an older run that is still waiting sees it
  has been superseded and stops);
- the same app is still in front (when the first paste could read it; `--no-context` turns replacement off altogether, since
  it would have to look);
- where the app reports a selection, it is the same range, in the same place, that the first paste left (checked right after
  that paste too, and the label is not replaced at all if the app disagrees with what we meant to select);
- no key press or mouse click has happened since our last edit (system last-input time; mouse movement, scrolling and bare modifier
  presses do not count). Apps that report no selection at all (many Electron apps, Discord among them) are only protected by the
  app and key/click checks, and I could not verify from here that keystrokes synthesized by System Events show up in that clock
  (which is why a baseline is sampled after each of our own edits), so treat that guard as unproven until tried in those apps.

A replacement also needs the old and new label to be countable (see "known limits"); a new label that is not (say, with a ™ or
Vietnamese text) is skipped while a better answer can still arrive and applied, as the last label, if none can. (The very first label is pasted as soon as it arrives, countable or not; if it is not, nothing replaces it.) A label that is
unchanged, or that is itself a URL (editors turn that into a link of their own), is not pasted over a selection. The label is
re-selected after each replacement when `select_label` is on, otherwise the caret stays just after it. There is still a window
of roughly a tenth of a second or more (starting `osascript`) between the final check and the keystrokes; if you type inside it,
your first characters may land in the old label. The clipboard is restored after each replacement only if it still holds what we
put there.

Timeouts are configurable (1 s each by default) and enforced as hard wall-clock limits by the caller (plus a small grace: 0.3 s for the
fetch, 0.5 s for the model), so a stalled DNS lookup or a trickling server is abandoned rather than waited on. In `llm` mode the model
call starts after the fetch, so the slowest case is roughly 3 s and the process stays alive that long (only when the model is slow, and
it exits as soon as no pending mode could beat what is on screen, and it kills any model call still running when it exits; in a list like `title, llm` the model is still called, since all listed modes start together, so list only what you want to pay for). **CAPS+Cmd+Shift+V** wraps the destination
in `<...>` (`[label](<url>)`), which suppresses Discord's embed card; the Discord desktop app is also detected automatically.
An optional second press shortly after a paste (`hop_out`, off by default) jumps the caret past the link; it assumes you typed over the
selected label (if the label is still selected, press Right once more). A second press (of the hotkey) also ends any pending replacement.

## Quick start (nothing here touches your Karabiner configuration)

```bash
git clone https://github.com/melodysium/pretty-paste.git && cd pretty-paste
PYTHONPATH=src python3 -m unittest discover -s tests -t .                  # tests (stdlib only, Python 3.11+)
bin/pretty-paste --dry-run --no-context --url 'https://xkcd.com/3338/'    # shows exactly what it would paste and type
scripts/eval.py --mode title                                               # score against the maintainer's real labels
```

### Installing

The rules fire only while Karabiner's `caps_lock pressed` variable is 1, i.e. you need a CAPS layer. If you don't have one,
add this manipulator to your own rules (it makes holding CAPS set the variable; CAPS alone then does nothing):

```json
{
    "type": "basic",
    "from": { "key_code": "caps_lock", "modifiers": { "optional": ["any"] } },
    "to": [{ "set_variable": { "name": "caps_lock pressed", "value": 1 } }],
    "to_after_key_up": [{ "set_variable": { "name": "caps_lock pressed", "value": 0 } }]
}
```

```bash
ln -s "$PWD/bin/pretty-paste" ~/.local/bin/pretty-paste
mkdir -p ~/.cache/pretty-paste ~/.config/pretty-paste && cp config/config.toml ~/.config/pretty-paste/
scripts/karabiner-patch.py --diff       # review: inserts two rules at the TOP of your selected profile
scripts/karabiner-patch.py --apply      # writes karabiner.json (with a .bak); Karabiner reloads immediately
```

The rules must sit **above** any existing manipulator that also matches CAPS+V (for example one with `optional: any`),
because Karabiner uses the first match; the patcher inserts at the top for that reason. It edits the file as text, so the
rest of your formatting is untouched, and refuses to write if the result differs from a structural patch. The first live
press may prompt for Accessibility or Automation permission for whichever process runs the shell command.

## Configuration

[config/config.toml](config/config.toml) (copy to `~/.config/pretty-paste/config.toml`; the first file found wins, or set
`$PRETTY_PASTE_CONFIG`). Every key and its default is in [src/pretty_paste/config.py](src/pretty_paste/config.py). The model's
instructions are in [config/system-prompt.md](config/system-prompt.md); its `{{examples}}` placeholder is filled from
[examples/examples.jsonl](examples/examples.jsonl), so adding a line there teaches the model.

### Choosing a provider (and what leaves your machine)

In `llm` mode the model is sent: the URL's scheme, host and path (never the query, fragment or credentials, where tokens
live; a path can still contain an id, so use `skip_hosts` for anything private), the page title and channel (the fetch is part of this mode, so the model's host is also contacted by this tool, unless `--no-fetch` or `skip_hosts` says otherwise), up to about 400 characters of text on each side of the caret
(`send_field_text = false` keeps your surrounding prose out), and the ~12 few-shot examples from `examples/examples.jsonl`.
`fetch.skip_hosts` makes matching hosts (internal wikis, say) neither requested nor sent to a model at all. Page fetches
refuse redirects to skipped hosts, non-http(s) schemes and literal private addresses, but resolve no DNS, so a public name
pointing at a private address is not caught. **Check what your employer or organization allows before enabling the model
mode**: some only permit specific AI tools, and some forbid local open-weight models. Two small files also hold full URLs:
`~/.cache/pretty-paste/state.json` (only with `hop_out`) and the optional log (`[log] enabled`). The providers:

- `claude_cli` (default): runs `claude -p` headless, with no tools, no MCP servers, no session saved, through your own
  Claude Code login. No API key to store, and it's whatever Claude Code your organization already permits. Process start-up
  probably costs more than the 1 s default budget; raise `[llm] timeout_seconds` if it keeps falling back. (Not yet measured.)
- `command`: any program; the request JSON arrives on stdin and the label is read from stdout. Wire up anything.
- `anthropic`: the Messages API directly. `openai_compatible`: any `/chat/completions` endpoint (OpenAI, a gateway, Ollama).
  Keys are never stored in the config: use `api_key_env` or `api_key_command` (for example a Keychain lookup).
- `apple`: on-device Foundation Models via [helpers/apple-fm.swift](helpers/apple-fm.swift); run
  `scripts/build-apple-helper.sh` once (it is never compiled on a keypress). No network and no key, but modest quality
  (below) and about 1.3 s warm.

Keys are read only from what you configured for that provider (`api_key_command`, an explicitly named `api_key_env`, or, for
`anthropic`, `ANTHROPIC_API_KEY`); one provider's key is never sent to another's endpoint, never over plain http to a remote
host, and never across a redirect.

## Known limits

- **Caret movement is exact only for simple text.** When a label or the URL contains combining marks, joiners, flags, skin
  tones or line breaks, the tool pastes the link but leaves the caret after it rather than risk selecting your own words.
  Apps that rewrite pasted Markdown (some rich-text composers) can still shift the selection; use `select_label = false`
  there. In terminals and non-text contexts the arrow keys do whatever those do.
- **Pasting is `keystroke "v"`**, which assumes a Latin keyboard layout. The clipboard is restored `paste_settle_ms` + 50 ms
  after Cmd+V; an app that reads the pasteboard slowly (some web editors, remote desktops) may paste the restored URL
  instead. Raise `paste_settle_ms`.
- **Errors rarely eat the paste:** if anything fails *before* the paste keystroke is sent, the original Cmd+V is sent as a plain
  paste and the reason goes to `~/.cache/pretty-paste/stderr.log`. Once the paste has been attempted, nothing is sent a second
  time (that would paste twice). The launcher does not verify that the package imports, so a broken install pastes nothing.
- Two very rapid presses can race on the clipboard; there is no lock.

## Results: label prediction against the maintainer's real labels

23 of the 30 examples have real URLs. "match" means identical after folding case and punctuation; "close" means similar or
containing.

| approach | match | close | match + close |
|---|---|---|---|
| `url` heuristic | 1 | 4 | 22% |
| `title` (cleaned page title) | 4 | 5 | 39% |
| `llm`, Apple on-device model | 3 | 5 | 35% (and it refuses some inputs with a language guardrail error) |
| `llm`, Haiku-class model (proxy: two subagent folds, each example left out of its own prompt) | 8 | 3 | 48% |

The model number is a proxy rather than the real provider path, and n is small: read it as "the prompt works", not a
benchmark. Many remaining misses need knowledge only the writer has ("the beat", "today's xkcd", the opening sentence of a
short). `scripts/eval.py --mode llm` runs the configured provider (a stub `command` provider is enough to test the plumbing); it never
fetches pages, using the titles saved in the examples file.

## Layout

```
bin/pretty-paste            sh launcher (finds python3 under Karabiner's minimal PATH, follows symlinks)
src/pretty_paste/           urls.py (heuristics, tracking, label hygiene, Markdown) fetch.py llm.py field.py typist.py cli.py config.py
                            modes.py (mode list, parallel runner) labeler.py (the three label sources) activity.py (key/click check) deadline.py
config/                     config.toml, system-prompt.md
helpers/apple-fm.swift      on-device model helper, built by scripts/build-apple-helper.sh into ~/.cache/pretty-paste/
karabiner/pretty-paste.json importable rules; scripts/karabiner-patch.py inserts them safely
examples/                   real links with surrounding text (verbatim .md, structured .jsonl with fetched page titles)
scripts/                    eval.py, enrich_examples.py, karabiner-patch.py
tests/                      stdlib unittest; no network, never a real model
docs/                       intent.md, decisions.md
```

## License

[MIT](LICENSE)
