#!/bin/sh
# Compile the on-device model helper once. (It is never built on a hotkey press: swiftc takes seconds.)
# Usage: build-apple-helper.sh [output-file]   (default: <cache_dir>/apple-fm, i.e. ~/.cache/pretty-paste-link/apple-fm unless you
# changed `cache_dir`; if you build elsewhere, set `[llm] apple_helper` to that path)
set -e
root=$(cd "$(dirname "$0")/.." && pwd)
out="${1:-$HOME/.cache/pretty-paste-link/apple-fm}"
mkdir -p "$(dirname "$out")"
swiftc -O -o "$out" "$root/helpers/apple-fm.swift"
echo "built $out"
