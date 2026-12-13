import json
import os
import tempfile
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

    def test_expired_token_calls_cli_at_most_once_per_cooldown(self):
        self.sign_in(-10)
        source = usage.UsageSource()
        with mock.patch.object(usage.shutil, "which", return_value="claude"), \
                mock.patch.object(usage.subprocess, "run") as run:
            source.poll()
            source.poll()
        self.assertEqual(run.call_count, 1)
        self.assertEqual(source.snapshot()[2], "sign-in expired")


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


class AutostartTests(unittest.TestCase):
    def test_toggle(self):
        key = r"Software\claude-usage-ring-test"
        winreg.CreateKey(winreg.HKEY_CURRENT_USER, key).Close()
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, key)
        with mock.patch.object(win, "RUN_KEY", key):
            self.assertFalse(win.autostart_enabled())
            win.set_autostart(True)
            self.assertTrue(win.autostart_enabled())
            win.set_autostart(False)
            win.set_autostart(False)
            self.assertFalse(win.autostart_enabled())
        self.assertIn("-m claude_usage_ring", win.autostart_command())


if __name__ == "__main__":
    unittest.main()
