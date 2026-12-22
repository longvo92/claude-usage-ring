"""Reads plan usage (the numbers behind /usage) with Claude Code's own sign-in.

The token is read from Claude Code's credentials file, sent only to
api.anthropic.com, and never stored or written. When it has expired, one minimal
`claude -p` call lets the CLI refresh it. When the login itself has ended, only
`claude auth login` helps; open_login() runs it in a console window.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from . import win
from .history import History, Limits

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
FETCH_EVERY_S = 300
REFRESH_COOLDOWN_S = 1800    # after a CLI token refresh that worked
REFRESH_RETRY_S = 600        # after one that failed, e.g. while offline
CLI_TIMEOUT_S = 120
ACTIVE_S = 600               # no automatic CLI request when the user is away longer than this
STALE_S = 900                # data older than this is drawn dimmed
LOGIN_CHECK_S = 5            # while signed out: look for a new login (reads a local file only)
LOGIN_WARN_DAYS = 7          # warn this long before the login ends
LIMITS = (("five_hour", "5h"), ("seven_day", "Week"))

Row = tuple[str, float, "datetime | None"]


class NotSignedIn(Exception):
    """No Claude Code credentials on this computer."""


class CredentialsUnreadable(Exception):
    """The file could not be read or parsed, e.g. while the CLI is writing it."""


class LoginEnded(Exception):
    """The login reached its time limit; the CLI cannot renew it any more."""


class TokenExpired(Exception):
    """The stored token is past its expiry time, or the server rejected it."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would resend the Authorization header to wherever a redirect points."""

    def redirect_request(self, *_args):
        return None  # surfaces as HTTPError 3xx


_opener = urllib.request.build_opener(_NoRedirect)


def credentials_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home() / ".claude") / ".credentials.json"


def read_oauth() -> dict:
    try:
        oauth = json.loads(credentials_path().read_text(encoding="utf-8")).get("claudeAiOauth")
    except FileNotFoundError:
        oauth = None
    except (OSError, ValueError) as e:
        raise CredentialsUnreadable from e
    if not oauth:
        raise NotSignedIn
    return oauth


def login_end(oauth: dict) -> datetime | None:
    """When the login ends. Using Claude Code does not extend it."""
    ms = oauth.get("refreshTokenExpiresAt")
    return datetime.fromtimestamp(ms / 1000).astimezone() if ms else None


def usable_token(oauth: dict) -> str:
    token = oauth.get("accessToken")
    if not token:
        raise LoginEnded  # the CLI blanks the tokens when a login ends
    if (oauth.get("expiresAt") or 0) / 1000 < time.time() + 60:
        end = login_end(oauth)
        if end and end.timestamp() <= time.time():
            raise LoginEnded
        raise TokenExpired
    return token


def fetch(token: str) -> dict:
    request = urllib.request.Request(USAGE_URL, headers={
        "Authorization": f"Bearer {token}",
        "anthropic-beta": "oauth-2025-04-20",
        "User-Agent": "claude-usage-ring",
    })
    try:
        with _opener.open(request, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise TokenExpired from e
        raise


def parse(data: dict) -> list[Row]:
    rows: list[Row] = []
    for key, label in LIMITS:
        item = data.get(key) or {}
        percent = item.get("utilization_precise")
        if percent is None:
            percent = item.get("utilization")
        if percent is None:
            continue
        reset = item.get("resets_at")
        # Python 3.10 does not accept the "Z" suffix.
        when = datetime.fromisoformat(reset.replace("Z", "+00:00")).astimezone() if reset else None
        rows.append((label, float(percent), when))
    if not rows:
        raise ValueError("no limits in response")
    return rows


def history_limits(rows: list[Row]) -> Limits:
    """The parsed rows under the API's own names, not the labels the widget shows."""
    names = {label: key for key, label in LIMITS}
    return {names[label]: (used, reset.timestamp() if reset else None) for label, used, reset in rows}


def describe(error: Exception) -> str:
    if isinstance(error, NotSignedIn):
        return "sign in to Claude Code"
    if isinstance(error, CredentialsUnreadable):
        return "cannot read the login"
    if isinstance(error, LoginEnded):
        return "login ended"
    if isinstance(error, TokenExpired):
        return "sign-in expired"
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, (urllib.error.URLError, TimeoutError)):
        return "offline"
    return type(error).__name__


class UsageSource:
    """Polls in a background thread; the UI only reads snapshot()."""

    def __init__(self, history: History | None = None) -> None:
        self._history = history
        self._history_error = ""
        self._lock = threading.Lock()
        self._rows: list[Row] = []
        self._fetched_at = 0.0
        self._error = "loading…"
        self._login_needed = False
        self._login_end: datetime | None = None
        self._next_refresh = float("-inf")
        self._asked = False          # the user chose "Refresh now"
        self._wake = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def poke(self) -> None:
        self._asked = True
        self._wake.set()

    def recheck(self) -> None:
        """Poll now, e.g. after a login window closed; unlike poke(), not a reason to run the CLI."""
        self._wake.set()

    def snapshot(self) -> tuple[list[Row], float, str]:
        with self._lock:
            return list(self._rows), self._fetched_at, self._error

    def history_error(self) -> str:
        """Why the last usage numbers could not be written to the history file; "" if they were."""
        with self._lock:
            return self._history_error

    def login(self) -> tuple[bool, datetime | None]:
        """(the user must sign in now, when the current login ends if known)"""
        with self._lock:
            return self._login_needed, self._login_end

    def _read_token(self) -> str:
        oauth = read_oauth()
        with self._lock:
            self._login_end = login_end(oauth)
        return usable_token(oauth)

    def poll(self) -> None:
        """One fetch. Failures keep the last numbers and set the error text."""
        asked, self._asked = self._asked, False
        token = None
        try:
            try:
                token = self._read_token()
                data = fetch(token)
            except TokenExpired:
                refreshed = self._refresh_via_cli(asked)
                failed, token = token, self._read_token()  # raises if the CLI found the login ended
                # The CLI may renew the token and still fail, e.g. when the plan limit is reached.
                if not refreshed and token == failed:
                    raise
                data = fetch(token)
            rows = parse(data)
        except Exception as e:  # the polling thread must survive anything
            with self._lock:
                self._error = describe(e)
                if not isinstance(e, CredentialsUnreadable):  # says nothing about the login
                    self._login_needed = isinstance(e, (NotSignedIn, LoginEnded))
        else:
            with self._lock:
                self._login_needed = False
                self._rows, self._fetched_at, self._error = rows, time.time(), ""
            self._record(rows)

    def _record(self, rows: list[Row]) -> None:
        if self._history is None:
            return
        error = ""
        try:
            self._history.record(history_limits(rows), time.time())
        except OSError as e:  # the rings keep working; the tooltip says why nothing is kept
            error = e.strerror or type(e).__name__
        with self._lock:
            self._history_error = error

    def _loop(self) -> None:
        while True:
            self.poll()
            self._wake.wait(LOGIN_CHECK_S if self._login_needed else FETCH_EVERY_S)
            self._wake.clear()

    def _refresh_via_cli(self, asked: bool) -> bool:
        """Let the CLI renew the token. Its request counts against the plan and can open a
        new 5-hour window, so without the user asking it only runs while they are active."""
        if not asked and (time.monotonic() < self._next_refresh or win.idle_seconds() > ACTIVE_S):
            return False
        exe = shutil.which("claude")
        if not exe:
            return False
        ok = run_bounded(
            [exe, "-p", "Reply with: ok", "--model", "haiku", "--no-session-persistence",
             "--strict-mcp-config", "--setting-sources", "project", "--tools", ""], CLI_TIMEOUT_S)
        self._next_refresh = time.monotonic() + (REFRESH_COOLDOWN_S if ok else REFRESH_RETRY_S)
        return ok


def open_login() -> subprocess.Popen | None:
    """Run `claude auth login` in its own console window; None when the CLI is not found.

    The window closes after a successful login and stays open to show an error."""
    exe = shutil.which("claude")
    if not exe:
        return None
    return subprocess.Popen(f'cmd.exe /d /s /c "call "{exe}" auth login || pause"', cwd=Path.home(),
                            creationflags=subprocess.CREATE_NEW_CONSOLE)


def run_bounded(command: list[str], timeout: float) -> bool:
    """Run without a console. On timeout end the whole tree: claude.cmd starts node as a child."""
    process = subprocess.Popen(command, cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        return process.wait(timeout) == 0
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], check=False,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            pass  # nothing more to do; polling must go on
        return False
