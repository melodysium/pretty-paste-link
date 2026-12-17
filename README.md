README: 🤖 AI-generated  
Underlying work: 🤖 AI, minimal human oversight  
usage: Sonnet 5.5 + Haiku 5.5 · Claude Code · ~90.4M tokens (87.5M cache reads, 2.2M new input, 754k output) across 5 subagents · ~$23.11 est.

---

> **Disclaimer: this project is fully vibe coded.** Claude (via Claude Code) wrote all of the code, tests and docs here, and
> the maintainer who directed it has not reviewed the code themself. Its unit tests pass (with every keystroke, clipboard and
> input query stubbed), and the maintainer has tried the basic paste in real apps and reports it working pretty well, but
> **there has been no systematic live testing, and the in-place label replacement (several modes at once) has been tried live in
> one app only (Firefox, where it needed a fix and now works for the maintainer)**. Read the source before you rely on it. Bug reports and pull requests are welcome.

# pretty-paste-link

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
| Several modes at once, replacing the label in place (`mode = ["llm", "title", "url"]`) | built; unit tested with all keystrokes, clipboard and input queries stubbed; run live in Firefox: the first version refused every replacement because Firefox reports a selection range one character longer than its text; after comparing the selected text instead, the maintainer reports it works |
| Reading the text around the caret (Accessibility API) | parser-tested; the selected-text read (used to confirm the label) works for the maintainer in Firefox; the read of the text around the caret is not confirmed in any app |
| Error notifications (banner, sound, dialog, command), log trimming, `cache_dir` | built; unit tested with every notifier stubbed; the maintainer has seen the dialogs and the helper's notification path work; not verified: the helper started by Karabiner, a click after the helper has exited, a helper that dies before it says anything (now a fallback, untested live) |

## How it works

1. Karabiner runs `pretty-paste-link` when CAPS is held and you press Cmd+V ([karabiner/pretty-paste-link.json](karabiner/pretty-paste-link.json)).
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
| `title` | the page's title (oEmbed for YouTube/Spotify, otherwise `og:title` or `<title>`) with a trailing site name removed | one HTTP request, 1 s timeout (configurable) |
| `llm` | a model that sees the URL, the page title and channel, and the text before and after the caret | the same page fetch as `title`, then the model call |

`mode` is a priority list, a TOML array (`mode = ["llm", "title", "url"]`; a comma-separated string such as `"llm, title, url"` is also accepted, and is what `--mode` takes), and all
listed modes start at once. The first answer is pasted immediately; whenever a mode that is *earlier* in the list answers, it replaces
the label in place. With `["llm", "title", "url"]` you get the URL guess instantly, then the page title when the fetch returns, then the
model's label when it does. A mode with no answer (timeout, failure, no title) is skipped. If no listed mode answers, the plain URL
guess is pasted. Rules, checked when the config loads: each mode at most once, and nothing after `url` (it always answers
instantly, so a later mode could never be shown). `llm` always includes the page fetch (a model that has read the title does much
better), so it shares the fetch with `title` and starts its call when that finishes; `--no-fetch` and `fetch.skip_hosts` still
switch the fetch off, and a skipped host never reaches the model.

A replacement happens only while it is safe, and any doubt, including a check that cannot be read, drops it and every later
one (your text is never touched on a guess). Immediately before the keystrokes (after waiting for held modifier keys) it checks that:

- no newer hotkey press has started (each press claims `~/.cache/pretty-paste-link/active`; an older run that is still waiting sees it
  has been superseded and stops);
- the same app is still in front (when the first paste could read it; `--no-context` turns replacement off altogether, since
  it would have to look);
- where the app reports a selection, it is the same range, in the same place, that the first paste left (checked right after
  that paste too, and the label is not replaced at all if the app disagrees with what we meant to select). When the app also reports
  the selected *text*, that text must equal the label and the location must be unchanged, and the range's length may exceed the label's by one unit and then has to stay the same: Firefox
  (seen live) reports a range one character longer than the text it selected, every time, so a length comparison alone refused every replacement there;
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

Timeouts are configurable (1 s for the page fetch, 5 s for the model by default) and enforced as hard wall-clock limits by the caller (plus a small grace: 0.3 s for the
fetch, 0.5 s for the model), so a stalled DNS lookup or a trickling server is abandoned rather than waited on. In `llm` mode the model
call starts after the fetch, so the slowest case is roughly 7 s and the process stays alive that long (only when the model is slow, and
it exits as soon as no pending mode could beat what is on screen, and it kills any model call still running when it exits; in a list like `title, llm` the model is still called, since all listed modes start together, so list only what you want to pay for). **CAPS+Cmd+Shift+V** wraps the destination
in `<...>` (`[label](<url>)`), which suppresses Discord's embed card. The text is the same in every app: only the hotkey decides whether the destination is wrapped.
An optional second press shortly after a paste (`hop_out`, off by default) jumps the caret past the link; it assumes you typed over the
selected label (if the label is still selected, press Right once more). A second press (of the hotkey) also ends any pending replacement.

## Quick start (nothing here touches your Karabiner configuration)

```bash
git clone https://github.com/melodysium/pretty-paste-link.git && cd pretty-paste-link
PYTHONPATH=src python3 -m unittest discover -s tests -t .                  # tests (stdlib only, Python 3.11+)
bin/pretty-paste-link --dry-run --no-context --url 'https://xkcd.com/3338/'    # shows exactly what it would paste and type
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
ln -s "$PWD/bin/pretty-paste-link" ~/.local/bin/pretty-paste-link
mkdir -p ~/.config/pretty-paste-link && cp config/config.toml ~/.config/pretty-paste-link/
scripts/karabiner-patch.py --diff       # review: inserts two rules at the TOP of your selected profile
scripts/karabiner-patch.py --apply      # writes karabiner.json (with a .bak); Karabiner reloads immediately
```

The rules must sit **above** any existing manipulator that also matches CAPS+V (for example one with `optional: any`),
because Karabiner uses the first match; the patcher inserts at the top for that reason. It edits the file as text, so the
rest of your formatting is untouched, and refuses to write if the result differs from a structural patch. The first live
press may prompt for Accessibility or Automation permission for whichever process runs the shell command.

## Configuration

[config/config.toml](config/config.toml) (copy to `~/.config/pretty-paste-link/config.toml`; the first file found wins, or set
`$PRETTY_PASTE_LINK_CONFIG`). Every key and its default is in [src/pretty_paste_link/config.py](src/pretty_paste_link/config.py). The model's
instructions are in [config/system-prompt.md](config/system-prompt.md); its `{{examples}}` placeholder is filled from
[examples/examples.jsonl](examples/examples.jsonl), so adding a line there teaches the model.

### Choosing a provider (and what leaves your machine)

`fetch.skip_hosts` makes matching hosts (internal wikis, say) neither requested nor sent to a model at all. Page fetches
refuse redirects to skipped hosts, non-http(s) schemes and literal private addresses, but resolve no DNS, so a public name
pointing at a private address is not caught. **Check what your employer or organization allows before enabling the model
mode**: some only permit specific AI tools, and some forbid local open-weight models. The full list of what leaves your
machine is in [Privacy](#privacy-what-llm-mode-sends-and-where). The providers:

- `claude_cli` (default): runs `claude -p` headless, with no tools, no MCP servers, no session saved, through your own
  Claude Code login. No API key to store, and it's whatever Claude Code your organization already permits. It starts a whole CLI
  on every press, so it is slow (seconds, not milliseconds); that is why the default budget is 5 s. (Not yet measured against a real login.)
- `command`: any program; the request JSON arrives on stdin and the label is read from stdout. Wire up anything.
- `anthropic`: the Messages API directly. `openai_compatible`: any `/chat/completions` endpoint (OpenAI, a gateway, Ollama).
  Keys are never stored in the config: use `api_key_env` or `api_key_command` (for example a Keychain lookup).
- `apple`: on-device Foundation Models via [helpers/apple-fm.swift](helpers/apple-fm.swift); run
  `scripts/build-apple-helper.sh` once (it is never compiled on a keypress; the provider looks for `<cache_dir>/apple-fm`, so with a custom
  `cache_dir` pass that path to the script or set `[llm] apple_helper`). No network and no key, but modest quality
  (below) and about 1.3 s warm.

Keys are read only from what you configured for that provider (`api_key_command`, an explicitly named `api_key_env`, or, for
`anthropic`, `ANTHROPIC_API_KEY`); one provider's key is never sent to another's endpoint, never over plain http to a remote
host, and never across a redirect.

## Privacy: what `llm` mode sends, and where

**`llm` mode sends data about what you are pasting, and possibly what you are writing around it, to whatever model provider you
choose.** Nothing is sent in `url` or `title` mode (`title` does request the page itself, like a browser would, so the site
sees a request from your machine). With the default provider, `claude_cli`, the destination is Anthropic, through your own
Claude Code login; with `anthropic`, `openai_compatible` or `command` it is whatever you pointed them at. Each press that
reaches the model sends:

- the URL's scheme, host and path: never the query, fragment or credentials, where tokens usually live. A path can still hold
  an identifier (a document id, a username), so list private hosts in `fetch.skip_hosts`, which keeps them away from both the
  page fetch and the model;
- the page's title and author or channel, when the fetch got them (the fetch is part of this mode);
- **up to about 400 characters of your own text on each side of the caret** (`context.max_chars_each_side`), so the model can
  match the sentence you are writing. This is `[llm] send_field_text`, **on by default**. Set it to `false` to keep your
  surrounding text out of every request, or `[context] read_field_text = false` to not read it at all;
- the model instructions and about a dozen example links with their labels, from the files in this repository.

The frontmost app's identifier is read to check that you are still in the same app before a label is replaced; it is not sent to the model.

**About "limited by Accessibility settings".** Reading the text around the caret goes through macOS's Accessibility API, by
running `osascript`, which asks System Events for the focused text field's value. macOS controls that with two permissions,
both granted to *the program that starts the command*, not to pretty-paste-link and not per target app:

1. **Privacy & Security → Accessibility**, the same permission that lets this tool press keys at all, and
2. **Privacy & Security → Automation** (that program may control "System Events").

Under Karabiner the program is most likely Karabiner's background helper (`karabiner_console_user_server`); I could not verify
which process macOS attributes it to, because the permission database is not readable without Full Disk Access. System Settings
lists what holds the permission. Two consequences. First, **these settings are not a switch for this feature**: if the paste
itself works, the permission already exists, and the tool can read any text field that exposes its contents. Second, the limit
that does exist is technical, not protective: native text fields expose their text, while many Electron and Chromium apps
(Discord, Slack, VS Code, most web content) expose little or nothing, so there nothing is read and nothing sent. Whether macOS
hides the contents of password fields from this API is not something I have checked; do not rely on it. If you do not want your
text read, `send_field_text = false` is the setting.

Things stored on your machine, all in `cache_dir` (default `~/.cache/pretty-paste-link`):

- **the log** (`log.enabled`, on by default; the newest `log.max_lines` lines are kept): the full link as pasted (so the URL
  with its query and fragment, unlike what the model gets), the label, the page title, the frontmost app's bundle id, the
  timings, what each mode answered and any error text. The text it reads from around your caret is not written to it, but an
  error message can quote what a provider says back (a `command` provider that prints its input on failure would echo that
  text, which can include the surrounding text); error text is cut to 200 characters. The file is made readable by you only;
- `state.json` (only with `hop_out`) and the notification record (`notified.json`, short error texts and times), also private to you.

Error notifications show the first ~200 characters of an error message, which can quote a provider's reply; they appear on
screen, so a screen share will show them. Set `[notify] methods = []` to turn them off (errors are still logged).

## Logs, errors and notifications

Every press adds one line to the log (`cache_dir`/`pretty-paste-link.log`, or `[log] file`) with its timings. **Errors are always logged**, even with
`[log] enabled = false`, and are also announced as set in `[notify] methods`: `notification` (a macOS notification posted by a small helper app, the default),
`sound`, `dialog` (a window that takes keyboard focus: it can swallow what you type next, so it is not the default), `command`
(your own program, with the text in `$PRETTY_PASTE_LINK_ERROR`) or `none`. The same error is announced at most once per
`repeat_after_minutes` (0 by default: every time; set it to 30 to get one banner per half hour for the same error). Announced: a failed model call, a crash
(after the plain paste fallback has run), and a failed label update. A timed-out model call counts as a failure. `notification` is a real macOS notification with actions: clicking it, or "Show error log", reveals the log in Finder; "Show config" opens the
config file; "Dismiss" closes it. It takes no keyboard focus. `osascript` cannot do this (its banners belong to Script Editor, and clicking one opens
that), so it is a small helper app, built once with `scripts/build-notify-helper.sh` from [helpers/notify.swift](helpers/notify.swift) into
`<cache_dir>/pretty-paste-link-notify.app`. The actions show when you hover the banner, or always if you set that app's alert style to "Alerts".

How macOS permission works here: the first time an app posts a notification, macOS shows its own "allow notifications?" question. It asks **once** per app
and remembers the answer. After a "Don't Allow", asking again does nothing (the request just returns "denied"), and only System Settings →
Notifications → pretty-paste-link-notify can change it, so retrying cannot nag you. When the notification cannot be shown (the helper is not built, or
macOS says denied), a **dialog is shown instead**, whether or not `dialog` is in your methods (and only once if it is). It says what happened ("FYI: the
notification could not be shown: ...") and, for a denial, has four buttons: OK, Show log, Open config and Notification settings (which opens
System Settings at that app's page, or at Notifications in general if macOS does not know the app yet). AppleScript's own dialog stops at three buttons, so
that one is drawn by the helper. "Show log" and "Open config" appear only when those files exist. If you answer macOS's very first question with "Don't Allow",
that one error is only in the log; later ones get the dialog. `pretty-paste-link --test-notify` runs your configured announcements once. Not verified: that the helper's
actions work when it is started by Karabiner rather than by hand, that its click handling works after it has exited (macOS is meant to start it again for the click),
and that the System Settings link lands on the right page on every macOS version.

The Karabiner rule also appends anything printed to stderr to `~/.cache/pretty-paste-link/stderr.log`. That path is written into the
rule itself and does not follow `cache_dir`; it is the last resort for failures that happen before the config is read.

## Why it is not instant

The maintainer sees the link appear about half a second after the keys and the label selected about a third of a second after
that. What was measured, on one machine (Apple silicon, Python 3.15, nothing typed into any app), and what was not:

| step | time |
|---|---|
| the `sh` launcher plus Python start-up, imports and config (a `--dry-run`, so no keystrokes) | about 80 ms now (the first run after a pause can be several times that), 90 to 140 ms before the changes below |
| `pbpaste` (read the clipboard) | about 25 ms |
| asking which app is in front | about 20 ms with `lsappinfo`; about 220 ms through System Events, which the first paste used to wait for |
| waiting for you to let go of Cmd (and Shift) | **not measured**: it is however long your fingers take, and nothing is sent before it ends, because the arrow keys would combine with a held Cmd (Cmd+Left is "line start"). Each log line now records it |
| `pbcopy`, then `osascript` starts (about 65 ms by itself) and System Events presses Cmd+V | partly measured (the start-up); the keystroke itself **not measured** |
| `paste_settle_ms`, so that apps that paste asynchronously have inserted the text before the caret moves | 120 ms by default (a fixed delay in the script) |
| about 50 synthesized left-arrow and shift+left-arrow key events (one per character of `](url)` and of the label) | **not measured**: it needs real keystrokes. It is the other part of the gap before the selection appears |

The measured parts of the old half-second (launcher and Python, the System Events app lookup the paste waited for, the clipboard,
`osascript` start-up) add up to roughly 400 ms; the rest is your modifier release and the keystroke itself. The gap before the
selection is the settle delay plus those key events. Each log line records `modifier_wait_ms`, `clipboard_ms`, `keystrokes_ms` (the whole
`osascript` run) and `app_lookup_wait_ms`, so the real figures for your presses are in your log.
What could still shrink it: a lower `paste_settle_ms` (risky in slow apps, which would then move the caret before the text is
there); posting the key events from the tool itself instead of through System Events (would change which program needs the
Accessibility permission, and has not been tried); and moving the caret by setting the selection through the Accessibility API
where an app allows it (not Electron apps). None of these are built.

## Known limits

- **Caret movement is exact only for simple text.** When a label or the URL contains combining marks, joiners, flags, skin
  tones or line breaks, the tool pastes the link but leaves the caret after it rather than risk selecting your own words.
  Apps that rewrite pasted Markdown (some rich-text composers) can still shift the selection; use `select_label = false`
  there. In terminals and non-text contexts the arrow keys do whatever those do.
- **Pasting is `keystroke "v"`**, which assumes a Latin keyboard layout. The clipboard is restored `paste_settle_ms` + 50 ms
  after Cmd+V; an app that reads the pasteboard slowly (some web editors, remote desktops) may paste the restored URL
  instead. Raise `paste_settle_ms`.
- **Errors rarely eat the paste:** if anything fails *before* the paste keystroke is sent, the original Cmd+V is sent as a plain
  paste and the reason goes to the log, a notification and `~/.cache/pretty-paste-link/stderr.log`. Once the paste has been attempted, nothing is sent a second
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
bin/pretty-paste-link             sh launcher (finds python3 under Karabiner's minimal PATH, follows symlinks)
src/pretty_paste_link/            urls.py (heuristics, tracking, label hygiene, Markdown) fetch.py llm.py field.py typist.py cli.py config.py
                                  logfile.py (trimmed log) notify.py (error banners, sound, dialog, command)
                                  modes.py (mode list, parallel runner) labeler.py (the three label sources) activity.py (key/click check) deadline.py
config/                           config.toml, system-prompt.md
helpers/apple-fm.swift            on-device model helper, built by scripts/build-apple-helper.sh (default output ~/.cache/pretty-paste-link/apple-fm)
helpers/notify.swift              notification-with-actions helper app, built by scripts/build-notify-helper.sh (~/.cache/pretty-paste-link/pretty-paste-link-notify.app)
karabiner/pretty-paste-link.json  importable rules; scripts/karabiner-patch.py inserts them safely
examples/                         real links with surrounding text (verbatim .md, structured .jsonl with fetched page titles)
scripts/                          eval.py, enrich_examples.py, karabiner-patch.py
tests/                            stdlib unittest; no network, never a real model
docs/                             intent.md, decisions.md
```

## License

[MIT](LICENSE)
