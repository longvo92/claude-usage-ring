import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import winreg
from datetime import timezone
from pathlib import Path
from unittest import mock

from claude_usage_ring import usage, win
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

    def sign_in(self, expires_in):
        oauth = {"accessToken": "t", "expiresAt": (time.time() + expires_in) * 1000}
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
        with self.assertRaises(usage.NotSignedIn):
            usage.read_token()
        self.sign_in(-10)
        with self.assertRaises(usage.TokenExpired):
            usage.read_token()
        self.sign_in(3600)
        self.assertEqual(usage.read_token(), "t")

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


class SettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)

    def test_round_trip(self):
        self.assertEqual(Settings.load(), Settings())
        wanted = Settings(background="black", draggable=True, x=-300, y=40)
        wanted.save()
        self.assertEqual(Settings.load(), wanted)

    def test_damaged_files_fall_back_to_defaults(self):
        Settings().save()
        for text in ("", "[]", '{"x": "1", "y": 2, "background": ["red"], "draggable": "yes"}'):
            settings_path().write_text(text)
            self.assertEqual(Settings.load(), Settings(), text)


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
