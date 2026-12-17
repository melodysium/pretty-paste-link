# AGENTS.md

Guidance for anyone (human or agent) changing this repo. See [README.md](README.md) for what it does and
[docs/decisions.md](docs/decisions.md) for the choices behind it.

## Test

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t .    # stdlib only, no network, never calls a real model
scripts/eval.py --mode title                                 # scores label prediction against examples/examples.jsonl
```

Run the unit tests before every commit. Tests must not call a real model or `claude`; point providers at a stub or a
failing `command`. Nothing in this repo may send keystrokes during tests: use `--dry-run`.

## Commits

- Message format: `<type>: <summary>`, no ticket id, no scope. Types are the
  [Conventional Commits](https://www.conventionalcommits.org/) ones. The summary is lower-case and imperative.
- One logical change per commit; tests (`test:`), behavior (`feat:`/`fix:`) and docs (`docs:`) separately.

## Keep this repo free of private detail

It is public. Don't commit employer-internal names, hosts, ticket keys, credentials, API keys or signed URLs. Config holds
the *name* of an environment variable or a key command, never a key. Personal notes go in `.private/` (git-ignored).
