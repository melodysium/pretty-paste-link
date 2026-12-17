# pretty-paste-link: intent

A hotkey (**CAPS + Command + V**, via Karabiner-Elements) that turns a URL on the clipboard into a Markdown inline link,
`[display text](url)`, and leaves the cursor/selection on the display text so it can be edited in place.

## Why

The maintainer prefers `[inline links](...)` for brevity: the display text describes the thing while the link supplies the
reference, inviting but not requiring a click-through. The link text stays a small noun or noun phrase inside the sentence;
the surrounding prose sets it up or debriefs it ("the time i [xyz]", "this recent [change to do abc] in our-microservice")
rather than the link stretching over every preposition and adjective.

Display text is often:

- the last path segment of the URL;
- that segment plus a few words before or after;
- the hostname plus a word or two describing the resource path;
- the page title as the browser would show it;
- a few hand-written words, when the URL isn't self-documenting.

## The manual workflow this replaces

1. Type `[](`.
2. In Discord, when no card embed is wanted: type `<`.
3. Paste. (Then `>` if needed, then `)`.)
4. If taking something from the URL: move the cursor over the URL by word to select the wanted part, and copy it.
5. Move the cursor (by word) back between the square brackets.
6. Type and/or paste the display text, or paste the whole segment and delete the parts not wanted. Especially common when the
   last path segment is exactly what's wanted and there are no query params.
7. Move the cursor to the end of the link. When the link wraps across lines this takes several "down" or
   "end of line, right, end of line" inputs.

## Three levels considered

1. A plain Karabiner script doing the exact workflow, with no prefilled display text.
2. A shell/`osascript` program that parses the URL and prefills the last path segment.
3. A model call that predicts the best display text from the URL (and optionally the text around the caret), with its
   system prompt, provider and model in a config file.

All three are implemented: the `url`, `title` and `llm` modes.

## Constraints

- Karabiner-Elements already defines the maintainer's hotkeys (a `caps_lock pressed` variable layer).
- Usable across several devices: no machine-specific paths baked in; configuration lives in a file.
- Prediction must be quick, or degrade gracefully to something instant.

## Where the examples live

- [`examples/examples.md`](../examples/examples.md): the maintainer's real links, verbatim, with their own notes.
- [`examples/examples.jsonl`](../examples/examples.jsonl): the same, structured as fixtures (text before the link, display
  text, text after, URL when not redacted, and the page title fetched on the stated date).
