"""The log: one line per record, newest last, trimmed to a maximum number of lines as new ones are appended."""

from __future__ import annotations

import fcntl
import os
import sys
import time
import traceback
from pathlib import Path

MAX_RECORD_CHARS = 20000   # one press never makes more than a few KB; this only bounds a runaway record


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def private_write(path: Path, text: str) -> None:
    """Replace a small file atomically, readable by the user only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        _write_all(fd, text.encode("utf-8", errors="replace"))
    finally:
        os.close(fd)
    os.replace(tmp, path)


def append(path: Path, line: str, max_lines: int) -> None:
    """Append one record (newlines in it are flattened). When the file would hold more than max_lines lines, the oldest go.
    max_lines <= 0 means never trim. The file is private to the user (0600); concurrent presses take turns.

    A trim rewrites the file from its start and cuts it to the new length afterwards, so there is never a moment at which the
    file is empty. An interruption between the two steps can leave a stale tail of the old content after the new lines (there
    is no recovery for that: it needs the process to die in a window of microseconds).
    """
    line = " ".join(line.splitlines())
    if len(line) > MAX_RECORD_CHARS:
        line = line[:MAX_RECORD_CHARS - 1] + "…"
    new = (line + "\n").encode("utf-8", errors="replace")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            if os.fstat(fd).st_mode & 0o077:
                os.fchmod(fd, 0o600)   # a log from an older version may have been created more openly
        except OSError:
            pass                       # not ours, or not a regular file (/dev/null): leave it as it is
        fcntl.flock(fd, fcntl.LOCK_EX)
        size = os.fstat(fd).st_size
        torn = size > 0 and os.pread(fd, 1, size - 1) != b"\n"   # a last line that never got its newline
        if max_lines <= 0:   # never trim: no need to read the file
            os.lseek(fd, 0, os.SEEK_END)
            _write_all(fd, (b"\n" if torn else b"") + new)
            return
        data = b""
        while len(data) < size:
            chunk = os.pread(fd, size - len(data), len(data))
            if not chunk:
                break
            data += chunk
        if torn:
            data += b"\n"
        if data.count(b"\n") + 1 <= max_lines:
            os.lseek(fd, 0, os.SEEK_END)
            _write_all(fd, (b"\n" if torn else b"") + new)
            return
        kept = data.split(b"\n")[:-1]                      # whole lines only (the data ends with a newline)
        out = (b"\n".join(kept[-(max_lines - 1):]) + b"\n" if max_lines > 1 and kept else b"") + new
        os.lseek(fd, 0, os.SEEK_SET)
        _write_all(fd, out)
        os.ftruncate(fd, len(out))
    finally:
        os.close(fd)   # releases the lock


def write(cfg, message: str, *, force: bool = False) -> None:
    """Log through the configuration: skipped when logging is disabled, unless force (errors are always recorded).
    A log that cannot be written is reported on stderr and never stops the paste."""
    try:
        lc = cfg["log"]
        if not (lc["enabled"] or force):
            return
        append(cfg.log_path, f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}", int(lc["max_lines"]))
    except Exception:
        traceback.print_exc(file=sys.stderr)
