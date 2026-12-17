"""The log: one line per record, newest last, trimmed to a maximum number of lines as new ones are appended."""

from __future__ import annotations

import fcntl
import os
import time
from pathlib import Path


def append(path: Path, line: str, max_lines: int) -> None:
    """Append one record (newlines in it are flattened). When the file would hold more than max_lines lines, the oldest go.
    max_lines <= 0 means never trim. The file is private to the user (0600); concurrent presses take turns."""
    line = " ".join(line.splitlines())
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        data = os.read(fd, os.fstat(fd).st_size) if os.fstat(fd).st_size else b""
        torn = bool(data) and not data.endswith(b"\n")   # a last line that never got its newline: keep it as a line of its own
        if torn:
            data += b"\n"
        new = (line + "\n").encode("utf-8", errors="replace")
        if torn or (max_lines > 0 and data.count(b"\n") + 1 > max_lines):
            if max_lines > 0:
                kept = data.split(b"\n")[:-1]               # whole lines only (the data ends with a newline)
                data = b"\n".join(kept[-(max_lines - 1):]) + b"\n" if max_lines > 1 and kept else b""
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, data + new)
        else:
            os.lseek(fd, 0, os.SEEK_END)
            os.write(fd, new)
    finally:
        os.close(fd)   # releases the lock


def write(cfg, message: str, *, force: bool = False) -> None:
    """Log through the configuration: skipped when logging is disabled, unless force (errors are always recorded)."""
    lc = cfg["log"]
    if not (lc["enabled"] or force):
        return
    append(cfg.log_path, f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}", int(lc["max_lines"]))
