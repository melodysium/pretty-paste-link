# Decisions

Choices made while building, and why. Newest context last.

| Question | Decision |
|---|---|
| Default mode | `url`: instant and offline. `title` and `llm` are opt-in in the config. |
| Model-call budget | 5 seconds by default (was 1: a `claude -p` call, which starts a whole CLI, rarely fits in one), configurable. On timeout the model has no answer; the other listed modes (or the URL guess) stand. |
| Page-title fetch budget | 1 second by default, configurable. On timeout those modes have no page title. The caller enforces the limit (a small grace on top), so stalled DNS or slow servers are abandoned. Worst case is fetch plus model, roughly 7 seconds, only while a slow model is still pending; with `url` listed the link is already on screen. |
| Several modes at once | `mode` is a priority list (`"llm, title, url"` or an array). All modes start together; the first answer is pasted, and each answer from an earlier-listed mode replaces the label in place. Each mode at most once; nothing after `url`, because it always answers instantly and offline. This replaced the old fixed fallback chain (llm, then title, then url): a single `mode = "llm"` no longer falls back to the page title, so write `"llm, title, url"` for that. |
| The first paste with and without `url` | `url` runs inline and is always the first label shown, so listing it gives an instant paste. Without it nothing is pasted until some mode answers (or all give up and the URL guess is used). |
| When a replacement is allowed | Only while no key press or mouse click happened since our last edit (CoreGraphics last-event times), the same app is in front, and, if the app reports a selection, it is exactly the old label. Any doubt (a failed read counts) drops the replacement and every later one: the user's text always wins. The checks run last, after the modifier wait and the clipboard load, immediately before the keystrokes; a newer hotkey press supersedes an older run through a claim file, because Karabiner swallows the press so it never reaches the input clock. Mouse movement, scrolling and bare modifier keys do not count as touching. |
| Replacement mechanics | The old label is selected (it already is, unless `select_label` is off, then shift+left over its known length), the new label text alone is pasted over it, and it is re-selected. Replacing needs an exactly countable old label and new label, same rule as the first selection. Answers that pile up while a label is being typed are judged together (one replacement, not several). |
| `llm` always fetches the page | The model's request always carries the page title and channel when the fetch got them, and the fetch is shared with `title`. The old `send_page_title` option is gone. `--no-fetch` and `fetch.skip_hosts` still disable the fetch. |
| Slug capitalization | Keep slug words as they are (`slug_case = "preserve"`); title-casing is an option. |
| Tracking parameters | Preserved by default. `[url] strip_tracking = true` removes only an explicit allow-list (`utm_*`, `fbclid`, `gclid`, ..., and `si` on YouTube/Spotify). Every other parameter, the fragment, and anything that looks signed is left alone, because removing a parameter a site needs (for example a Substack publication id) breaks the link. |
| Second press "hop-out" | Built, off by default (`hop_out = false`). |
| Discord embed suppression | A separate hotkey, CAPS+Cmd+Shift+V, which writes `[label](<url>)`. The desktop Discord app is also detected automatically; Discord in a browser cannot be. |
| Empty vs. selected label | With a label, it is left selected; `empty_label = true` pastes `[](url)` with the caret inside instead. |
| Link syntax | Markdown only. Other tools (issue trackers, wikis, chat) accept Markdown and convert it. |
| Errors | Karabiner has already swallowed the real Cmd+V, so any failure falls back to a plain paste (unless keystrokes were already attempted, to avoid pasting twice) and the clipboard is restored in a `finally`. |
| Caret math | Never guess: if the label or URL contains text whose arrow-key count is ambiguous (combining marks, joiners, flags, line breaks), the link is pasted and the caret left after it. A wrong selection would delete the user's own text. |
| Untrusted text | Page titles, URL segments and model output are cleaned (control, bidi and zero-width characters removed, 100-character cap) and escaped (`[ ] \\ ` <`) before becoming link text; backslashes in destinations are percent-encoded. |
| What a model sees of a URL | Scheme, host and path only. `skip_hosts` also keeps a host away from the model, not just from the page fetch. |
| Where the files live | `cache_dir` (default `~/.cache/pretty-paste`) holds everything the tool writes: log, newest-press marker, hop-out state, notification record, Apple helper. One setting so it can be found from the config file. The Karabiner rule's own `stderr.log` stays at the default path because the rule is a shell command that cannot read the config; it only catches crashes before the config loads. |
| Logging | On by default, because a tool that fails silently under a hotkey is hard to diagnose. It keeps the newest `log.max_lines` (1000) lines, trimmed on append under a file lock, and is created private to the user. Errors are always written, even with logging off. The cost is that the file holds the URLs you paste and their labels; the README's privacy section says so. Text around the caret is never logged. |
| Telling the user about errors | The hotkey has no window and Karabiner discards its output, so errors were visible only to someone reading the log (an expired model login went unnoticed for a whole test session). `[notify] methods` picks banner, sound, dialog or a command; the default is a banner, because a dialog takes keyboard focus and could swallow what the user types next. The same error is announced at most once per `repeat_after_minutes` so a broken login is not a banner on every press. Notifiers run detached and can never fail the paste. Not verified live: whether macOS shows a banner from `osascript` when Karabiner started it. |
| Looking up the frontmost app | `lsappinfo` first (about 20 ms), System Events only as the fallback (about 220 ms). It runs on a thread started before the config and clipboard are read, because the first paste waits for it (Discord detection). |
| Provider keys | Never shared across providers; no key over plain http to a remote host; no redirects on authenticated requests. |
| Default model provider | `claude_cli`: the `claude` CLI in print mode, through the user's own Claude Code login, so there is no API key to store and the provider is whatever the user's organization already permits. Direct API, OpenAI-compatible endpoints and on-device Apple models remain available but are not the default. See "Choosing a provider" in the README. |

## Ideas not built

- **A typed decision model first.** Small models such as [Jev](https://typesafe.ai/blog/introducing-system-one-models-and-jev)
  take similar inputs to an LLM but only emit a type-safe structured value (compare
  [structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs), which constrain a
  general model instead). One could pick the strategy per link (page title, last segment, ask a larger model) and
  branch. Not built: higher modes generally do better anyway, and quality probably doesn't vary enough per link to pay for
  an extra stage. Worth revisiting if latency or cost starts to matter.
- **Paste the instant guess, then swap in the model's label** if nothing has been typed yet.
- **Stripping tracking parameters per site**, beyond the conservative allow-list.
