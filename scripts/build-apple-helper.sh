#!/bin/sh
# Compile the on-device model helper once. (It is never built on a hotkey press: swiftc takes seconds.)
set -e
root=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$HOME/.cache/pretty-paste"
swiftc -O -o "$HOME/.cache/pretty-paste/apple-fm" "$root/helpers/apple-fm.swift"
echo "built $HOME/.cache/pretty-paste/apple-fm"
