import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import winreg
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from claude_usage_ring import codex, usage, win
from claude_usage_ring.settings import Settings, settings_path

SAMPLE = {"five_hour": {"utilization": 14, "resets_at": "2026-12-13T17:10:00Z"},
          "seven_day": {"utilization": 83, "utilization_precise": 82.6, "resets_at": None}}


class UsageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        patch = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)

    def sign_in(self, expires_in, login_ends_in=86400, **changes):
        oauth = {"accessToken": "t", "expiresAt": (time.time() + expires_in) * 1000,
                 "refreshTokenExpiresAt": (time.time() + login_ends_in) * 1000, **changes}
        (self.dir / ".credentials.json").write_text(json.dumps({"claudeAiOauth": oauth}))

    def test_parse(self):
        five, week = usage.parse(SAMPLE)
        self.assertEqual(five[:2], ("5h", 14.0))
        self.assertEqual(five[2].astimezone(timezone.utc).hour, 17)
        self.assertEqual(week, ("Week", 82.6, None))
        with self.assertRaises(ValueError):
            usage.parse({})

    def test_null_precise_value_falls_back(self):
        rows = usage.parse({"five_hour": {"utilization_precise": None, "utilization": 5}})
        self.assertEqual(rows, [("5h", 5.0, None)])

    def test_redirect_is_refused(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()

            def log_message(self, *_args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with mock.patch.object(usage, "USAGE_URL", f"http://127.0.0.1:{server.server_port}/usage"), \
                self.assertRaises(urllib.error.HTTPError) as caught:
            usage.fetch("t")
        caught.exception.close()
        self.assertEqual(seen, ["/usage"])

    def test_hung_command_and_its_children_are_ended(self):
        child = "import time; time.sleep(60)"
        parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
        started = time.monotonic()
        self.assertFalse(usage.run_bounded([sys.executable, "-c", parent], 1))
        self.assertLess(time.monotonic() - started, 20)
        self.assertTrue(usage.run_bounded([sys.executable, "-c", "pass"], 20))

    def test_token_states(self):
        def read():
            return usage.usable_token(usage.read_oauth())

        with self.assertRaises(usage.NotSignedIn):
            read()
        self.sign_in(-10)
        with self.assertRaises(usage.TokenExpired):
            read()
        self.sign_in(-10, login_ends_in=-10)
        with self.assertRaises(usage.LoginEnded):
            read()
        # What the CLI leaves behind when a login reaches its time limit.
        self.sign_in(0, accessToken="", refreshToken="", expiresAt=0, loginEnded="time_limit")
        with self.assertRaises(usage.LoginEnded):
            read()
        self.sign_in(3600, refreshTokenExpiresAt=None)
        self.assertEqual(read(), "t")

    def test_ended_login_never_calls_cli_and_recovers_after_login(self):
        self.sign_in(0, accessToken="", expiresAt=0, loginEnded="time_limit")
        source = usage.UsageSource()
        source.poke()
        self.assertEqual(self.refreshes(source, polls=2), 0)
        self.assertTrue(source.login()[0])
        self.sign_in(3600)
        with mock.patch.object(usage, "fetch", return_value=SAMPLE):
            source.poll()
        needed, end = source.login()
        self.assertFalse(needed)
        self.assertAlmostEqual(end.timestamp(), time.time() + 86400, delta=5)

    def test_login_found_ended_by_the_cli_is_reported_at_once(self):
        self.sign_in(-10)
        source = usage.UsageSource()

        def cli(*_args):
            self.sign_in(0, accessToken="", expiresAt=0, loginEnded="time_limit")
            return False

        with mock.patch.object(usage.shutil, "which", return_value="claude"), \
                mock.patch.object(usage.win, "idle_seconds", return_value=0), \
                mock.patch.object(usage, "run_bounded", side_effect=cli):
            source.poll()
        self.assertEqual((source.login()[0], source.snapshot()[2]), (True, "login ended"))

    def test_token_renewed_by_a_failing_cli_call_is_used(self):
        self.sign_in(-10)
        source = usage.UsageSource()

        def cli(*_args):
            self.sign_in(3600, accessToken="new")
            return False

        with mock.patch.object(usage.shutil, "which", return_value="claude"), \
                mock.patch.object(usage.win, "idle_seconds", return_value=0), \
                mock.patch.object(usage, "run_bounded", side_effect=cli), \
                mock.patch.object(usage, "fetch", return_value=SAMPLE) as fetch:
            source.poll()
        fetch.assert_called_once_with("new")
        self.assertEqual(source.snapshot()[2], "")

    def test_half_written_file_does_not_hide_the_sign_in_button(self):
        source = usage.UsageSource()
        source.poll()
        self.assertTrue(source.login()[0])
        (self.dir / ".credentials.json").write_text('{"claudeAi')
        source.poll()
        self.assertTrue(source.login()[0])

    def test_open_login_runs_the_cli_from_a_path_with_spaces(self):
        folder = self.dir / "with space & more"
        folder.mkdir()
        script = folder / "claude.cmd"
        script.write_text('@echo %1 %2> "%~dp0args.txt"\n@exit /b 0\n')
        with mock.patch.object(usage.shutil, "which", return_value=str(script)), \
                mock.patch.object(usage.subprocess, "CREATE_NEW_CONSOLE", subprocess.CREATE_NO_WINDOW):
            self.assertEqual(usage.open_login().wait(20), 0)
        self.assertEqual((folder / "args.txt").read_text().strip(), "auth login")
        with mock.patch.object(usage.shutil, "which", return_value=None):
            self.assertIsNone(usage.open_login())

    def test_failure_keeps_last_numbers_and_reports(self):
        self.sign_in(3600)
        source = usage.UsageSource()
        with mock.patch.object(usage, "fetch", return_value=SAMPLE):
            source.poll()
        self.assertEqual(source.snapshot()[2], "")
        with mock.patch.object(usage, "fetch", side_effect=urllib.error.URLError("x")):
            source.poll()
        rows, _, error = source.snapshot()
        self.assertEqual((len(rows), error), (2, "offline"))

    def refreshes(self, source, idle=0, ok=True, polls=1):
        with mock.patch.object(usage.shutil, "which", return_value="claude"), \
                mock.patch.object(usage.win, "idle_seconds", return_value=idle), \
                mock.patch.object(usage, "run_bounded", return_value=ok) as run:
            for _ in range(polls):
                source.poll()
        return run.call_count

    def test_expired_token_calls_cli_once_per_cooldown_unless_asked(self):
        self.sign_in(-10)
        source = usage.UsageSource()
        self.assertEqual(self.refreshes(source, polls=2), 1)
        self.assertEqual(source.snapshot()[2], "sign-in expired")
        source.poke()
        self.assertEqual(self.refreshes(source, polls=2), 1)

    def test_no_automatic_cli_request_while_user_is_away(self):
        self.sign_in(-10)
        source = usage.UsageSource()
        self.assertEqual(self.refreshes(source, idle=3600), 0)
        self.assertEqual(self.refreshes(source, idle=0), 1)

    def test_failed_refresh_is_retried_sooner(self):
        self.sign_in(-10)
        source = usage.UsageSource()
        self.refreshes(source, ok=False)
        self.assertLessEqual(source._next_refresh - time.monotonic(), usage.REFRESH_RETRY_S)


def record(written, primary, secondary, **limits):
    """One line of a Codex session file, as Codex writes it."""
    return json.dumps({"timestamp": written, "type": "event_msg", "payload": {
        "type": "token_count", "rate_limits": {"limit_id": "codex", "primary": primary,
                                               "secondary": secondary, **limits}}})


class CodexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        patch = mock.patch.dict(os.environ, {"CODEX_HOME": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.later = time.time() + 7200

    def session(self, name, *lines, age=0):
        path = self.home / "sessions" / "2026" / "12" / "21" / f"rollout-{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def windows(self, percent=12.0, week=49.0):
        return ({"used_percent": percent, "window_minutes": 300, "resets_at": int(self.later)},
                {"used_percent": week, "window_minutes": 10080, "resets_at": int(self.later) + 86400})

    def test_reads_the_newest_record_of_the_newest_file(self):
        self.session("old", record("2026-12-21T01:00:00Z", *self.windows(90.0, 90.0)), age=500)
        self.session("new", record("2026-12-21T02:00:00Z", *self.windows(5.0, 6.0)),
                     record("2026-12-21T03:00:00Z", *self.windows(12.0, 49.0)),
                     '{"type": "event_msg", "payload": {"type": "token_count", "rate_limits": null}}')
        source = codex.CodexSource()
        source.poll()
        rows, written, error = source.snapshot()
        self.assertEqual([(label, pct) for label, pct, _ in rows], [("5h", 12.0), ("Week", 49.0)])
        self.assertEqual(datetime.fromtimestamp(written, timezone.utc).hour, 3)
        self.assertEqual(error, "")
        self.assertAlmostEqual(rows[0][2].timestamp(), self.later, delta=1)

    def test_newest_record_wins_over_the_newest_file(self):
        # A session left open keeps touching its file, so the file with the newer record is older.
        self.session("busy", record("2026-12-21T05:00:00Z", *self.windows(12.0, 49.0)))
        self.session("quiet", record("2026-12-21T13:00:00Z", *self.windows(84.0, 65.0)), age=3600)
        source = codex.CodexSource()
        source.poll()
        self.assertEqual([r[:2] for r in source.snapshot()[0]], [("5h", 84.0), ("Week", 65.0)])
        self.session("quiet", record("2026-12-21T13:00:00Z", *self.windows(84.0, 65.0)),
                     record("2026-12-21T14:00:00Z", *self.windows(90.0, 66.0)), age=3600)
        source.poll()  # the cache must notice a changed file
        self.assertEqual(source.snapshot()[0][0][:2], ("5h", 90.0))

    def test_other_limits_and_half_written_lines_are_skipped(self):
        self.session("a", record("2026-12-21T03:00:00Z", *self.windows(12.0, 49.0)),
                     record("2026-12-21T04:00:00Z", *self.windows(77.0, 77.0), limit_id="codex_other"),
                     '{"timestamp": "2026-12-21T05:00:00Z", "payload": {"rate_limits": {"prim')
        source = codex.CodexSource()
        source.poll()
        self.assertEqual(source.snapshot()[0][0][:2], ("5h", 12.0))

    def test_older_file_is_used_when_the_newest_has_no_record(self):
        self.session("old", record("2026-12-21T01:00:00Z", *self.windows()), age=500)
        self.session("new", '{"type": "session_meta"}')
        source = codex.CodexSource()
        source.poll()
        self.assertEqual(source.snapshot()[0][0][:2], ("5h", 12.0))

    def test_window_that_has_reset_reads_zero(self):
        gone = {"used_percent": 80.0, "window_minutes": 300, "resets_at": int(time.time()) - 60}
        self.session("a", record("2026-12-21T01:00:00Z", gone, self.windows()[1]))
        source = codex.CodexSource()
        source.poll()
        rows = source.snapshot()[0]
        self.assertEqual((rows[0], rows[1][:2]), (("5h", 0.0, None), ("Week", 49.0)))

    def test_no_usage_keeps_the_error_and_a_later_failure_keeps_the_numbers(self):
        source = codex.CodexSource()
        source.poll()
        self.assertEqual((source.snapshot()[0], source.snapshot()[2]), ([], "no Codex usage yet"))
        self.session("a", record("2026-12-21T01:00:00Z", *self.windows()))
        source.poll()
        with mock.patch.object(codex, "latest", side_effect=PermissionError):
            source.poll()
        rows, _, error = source.snapshot()
        self.assertEqual((len(rows), error), (2, "PermissionError"))

    def test_availability_and_labels(self):
        self.assertTrue(codex.CodexSource.available())
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home / "missing")}):
            self.assertFalse(codex.CodexSource.available())
        self.assertEqual([codex.window_label(m) for m in (300, 10080, 60, 2880, 0, None, True)],
                         ["5h", "Week", "1h", "2d", None, None, None])


class SettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)

    def test_round_trip(self):
        self.assertEqual(Settings.load(), Settings())
        wanted = Settings(background="black", draggable=True, show_claude=False, show_codex=False,
                          claude_view="left", codex_view="left", claude_windows=["Week"],
                          codex_windows=["5h"], x=-300, y=40)
        wanted.save()
        self.assertEqual(Settings.load(), wanted)

    def test_damaged_files_fall_back_to_defaults(self):
        Settings().save()
        for text in ("", "[]", '{"x": "1", "y": 2, "background": ["red"], "draggable": "yes"}'):
            settings_path().write_text(text)
            self.assertEqual(Settings.load(), Settings(), text)


    def test_bad_view_and_window_choices_fall_back(self):
        for text, view, windows in (
                ('{"claude_view": "up", "claude_windows": []}', "used", ["5h", "Week"]),
                ('{"claude_view": 1, "claude_windows": "5h"}', "used", ["5h", "Week"]),
                ('{"claude_view": "left", "claude_windows": ["Week", "Day", 3]}', "left", ["Week"]),
                ('{"claude_windows": ["Week", "5h"]}', "used", ["5h", "Week"])):
            settings_path().parent.mkdir(parents=True, exist_ok=True)
            settings_path().write_text(text)
            loaded = Settings.load()
            self.assertEqual((loaded.claude_view, loaded.claude_windows), (view, windows), text)


class FullscreenTests(unittest.TestCase):
    def covers(self, zoomed, style):
        """A foreground window exactly as large as its monitor."""
        def fill(_handle, pointer):
            target = pointer._obj
            rect = target.rcMonitor if isinstance(target, win.MonitorInfo) else target
            rect.right, rect.bottom = 1920, 1080
            return 1
        fake = mock.Mock(GetForegroundWindow=lambda: 5, GetShellWindow=lambda: 1, GetDesktopWindow=lambda: 2,
                         IsZoomed=lambda _h: zoomed, GetWindowLongW=lambda _h, _i: style,
                         GetMonitorInfoW=fill, GetWindowRect=fill)
        with mock.patch.object(win, "user32", fake):
            return win.fullscreen_app_over(9)

    def test_maximized_window_is_not_fullscreen(self):
        self.assertFalse(self.covers(1, win.WS_CAPTION))
        self.assertTrue(self.covers(0, 0))
        self.assertTrue(self.covers(1, 0))


class AutostartTests(unittest.TestCase):
    def test_toggle(self):
        key = r"Software\claude-usage-ring-test"
        approved = key + "-approved"
        for name in (key, approved):
            winreg.CreateKey(winreg.HKEY_CURRENT_USER, name).Close()
            self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, name)
        with mock.patch.object(win, "RUN_KEY", key), mock.patch.object(win, "APPROVED_KEY", approved):
            self.assertFalse(win.autostart_enabled())
            win.set_autostart(True)
            self.assertTrue(win.autostart_enabled())
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, approved, 0, winreg.KEY_SET_VALUE) as handle:
                winreg.SetValueEx(handle, win.RUN_VALUE, 0, winreg.REG_BINARY, b"\x03" + bytes(11))
            self.assertFalse(win.autostart_enabled())
            win.set_autostart(True)
            self.assertTrue(win.autostart_enabled())
            win.set_autostart(False)
            win.set_autostart(False)
            self.assertFalse(win.autostart_enabled())
        self.assertIn("-m claude_usage_ring", win.autostart_command())


if __name__ == "__main__":
    unittest.main()
