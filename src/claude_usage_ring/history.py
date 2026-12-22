"""Appends Claude's plan usage to a local JSON Lines file, for other tools to read.

One object per line: {"v": 1, "ts": epoch, "limits": {name: {"used_percent", "resets_at"}}}.
Only numbers are written: no token and nothing about the account.
"""
from __future__ import annotations

import json
from pathlib import Path

from .settings import settings_path

VERSION = 1
HEARTBEAT_S = 1800          # unchanged numbers are written again after this long
MAX_BYTES = 5 * 1024 * 1024  # then the file becomes history.1.jsonl, replacing the older one

Limits = dict[str, tuple[float, "float | None"]]  # name -> (used percent, reset time as epoch)


def history_path() -> Path:
    return settings_path().with_name("history.jsonl")


class History:
    def __init__(self, path: Path | None = None, max_bytes: int = MAX_BYTES) -> None:
        self.path = path or history_path()
        self.max_bytes = max_bytes
        self._last: Limits | None = None
        self._written_at = 0.0

    def record(self, limits: Limits, ts: float) -> None:
        """Append one line if the numbers changed or the heartbeat is due. Raises OSError."""
        if limits == self._last and ts - self._written_at < HEARTBEAT_S:
            return
        line = json.dumps({"v": VERSION, "ts": ts, "limits": {
            name: {"used_percent": used, "resets_at": reset} for name, (used, reset) in limits.items()}},
            separators=(",", ":"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_file() and self.path.stat().st_size >= self.max_bytes:
            self.path.replace(self.path.with_name(f"{self.path.stem}.1{self.path.suffix}"))
        with self.path.open("a+b") as handle:
            if handle.tell():  # end a line cut short by a crash, so this one stays readable
                handle.seek(-1, 2)
                if handle.read(1) != b"\n":
                    line = "\n" + line
            handle.write(f"{line}\n".encode())
        self._last, self._written_at = limits, ts
