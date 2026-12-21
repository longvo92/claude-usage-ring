"""Reads Codex plan usage from the session logs Codex writes on this computer.

Every Codex turn logs the 5-hour and weekly limits it was given. This only reads those local files:
no token, no network, no request that counts against the plan. The numbers are as fresh as the last
Codex turn; a window whose reset time has passed is shown as 0%.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from .usage import Row

FETCH_EVERY_S = 30
SCAN_FILES = 30             # newest session files to look through for a usage record
TAIL_BYTES = 512 * 1024     # a record is about 1.5 KB; the last one is near the end of the file
LIMIT_IDS = (None, "codex")  # other ids are limits of single models


def codex_home() -> Path:
    base = os.environ.get("CODEX_HOME")
    return Path(base) if base else Path.home() / ".codex"


def window_label(minutes: object) -> str | None:
    if not isinstance(minutes, (int, float)) or isinstance(minutes, bool) or minutes <= 0:
        return None
    if minutes == 300:
        return "5h"
    if minutes == 10080:
        return "Week"
    return f"{round(minutes / 60)}h" if minutes < 1440 else f"{round(minutes / 1440)}d"


def parse_limits(limits: dict) -> list[Row]:
    rows: list[Row] = []
    for key in ("primary", "secondary"):
        item = limits.get(key)
        if not isinstance(item, dict):
            continue
        percent, at = item.get("used_percent"), item.get("resets_at")
        if not isinstance(percent, (int, float)) or isinstance(percent, bool):
            continue
        when = datetime.fromtimestamp(at).astimezone() if isinstance(at, (int, float)) else None
        rows.append((window_label(item.get("window_minutes")) or key.capitalize(), float(percent), when))
    return rows


def last_record(path: Path) -> tuple[list[Row], float] | None:
    """The newest usage record in one session file: (rows, when it was written)."""
    with path.open("rb") as f:
        size = f.seek(0, os.SEEK_END)
        f.seek(max(size - TAIL_BYTES, 0))
        data = f.read()
    lines = data.split(b"\n")
    if size > TAIL_BYTES:
        lines = lines[1:]  # starts in the middle of a line
    for line in reversed(lines):
        if b'"rate_limits"' not in line:
            continue
        try:
            record = json.loads(line)
            limits = record["payload"]["rate_limits"]
            if limits.get("limit_id") not in LIMIT_IDS:
                continue
            rows = parse_limits(limits)
            written = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")).timestamp()
        except (ValueError, KeyError, TypeError, AttributeError):
            continue  # half-written last line, or a record of another shape
        if rows:
            return rows, written
    return None


def latest(home: Path, cache: dict | None = None) -> tuple[list[Row], float] | None:
    """The record with the newest timestamp among the most recently touched session files.

    A file's modification time is not the time of its last usage record: a session left open keeps
    writing other events, so an older file can hold the newer usage numbers."""
    files = []
    for path in (home / "sessions").glob("*/*/*/rollout-*.jsonl"):
        try:
            stat = path.stat()
        except OSError:
            continue  # removed while we look
        files.append((stat.st_mtime_ns, stat.st_size, path))
    files.sort(reverse=True)
    best = None
    for mtime, size, path in files[:SCAN_FILES]:
        found = None
        if cache is not None and cache.get(path, (None,))[0] == (mtime, size):
            found = cache[path][1]
        else:
            try:
                found = last_record(path)
            except OSError:
                continue
            if cache is not None:
                cache[path] = ((mtime, size), found)
        if found and (best is None or found[1] > best[1]):
            best = found
    return best


class CodexSource:
    """Same shape as UsageSource: polls in a background thread; the UI only reads snapshot()."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: list[Row] = []
        self._written_at = 0.0
        self._error = "loading…"
        self._wake = threading.Event()
        self._cache: dict = {}  # session file -> (its mtime and size, its newest record)

    @staticmethod
    def available() -> bool:
        return codex_home().is_dir()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def poke(self) -> None:
        self._wake.set()

    def snapshot(self) -> tuple[list[Row], float, str]:
        """(rows, when Codex last wrote them, error). A window that has reset reads 0%."""
        with self._lock:
            rows, written_at, error = list(self._rows), self._written_at, self._error
        now = time.time()
        return ([(label, 0.0, None) if when and when.timestamp() <= now else (label, percent, when)
                 for label, percent, when in rows], written_at, error)

    def poll(self) -> None:
        try:
            found = latest(codex_home(), self._cache)
        except Exception as e:  # the polling thread must survive anything
            with self._lock:
                self._error = type(e).__name__
            return
        with self._lock:
            if found is None:
                self._error = "no Codex usage yet"
            else:
                self._rows, self._written_at = found
                self._error = ""

    def _loop(self) -> None:
        while True:
            self.poll()
            self._wake.wait(FETCH_EVERY_S)
            self._wake.clear()
