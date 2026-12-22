import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QImage, QMouseEvent, QRegion
from PySide6.QtWidgets import QApplication, QWidget

from claude_usage_ring import widget as widget_module
from claude_usage_ring import win
from claude_usage_ring.settings import Settings
from claude_usage_ring.widget import UsageRing, on_screen

app = QApplication.instance() or QApplication([])


class FakeSource:
    def __init__(self):
        now = datetime.now().astimezone()
        self.value = ([("5h", 14.0, now + timedelta(hours=4)), ("Week", 83.0, now + timedelta(days=2))],
                      time.time(), "")
        self.login_state = (False, None)
        self.recheck = mock.Mock()
        self.unsaved = ""

    def history_error(self):
        return self.unsaved

    def login(self):
        return self.login_state

    def snapshot(self):
        return self.value

    def poke(self):
        pass


class FakeCodex:
    def __init__(self):
        now = datetime.now().astimezone()
        self.value = ([("5h", 12.0, now + timedelta(hours=3)), ("Week", 49.0, now + timedelta(days=4))],
                      time.time(), "")
        self.installed = True
        self.poke = mock.Mock()

    def available(self):
        return self.installed

    def snapshot(self):
        return self.value


class WidgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patch in (mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp.name}),
                      mock.patch.object(win, "keep_on_top"),
                      mock.patch.object(win, "fullscreen_app_over", return_value=False),
                      mock.patch.object(win, "light_taskbar", return_value=False)):
            patch.start()
            self.addCleanup(patch.stop)

    def widget(self, settings=None, codex=None):
        widget = UsageRing(FakeSource(), settings or Settings(), codex)
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.timer.stop)
        return widget

    @staticmethod
    def drag(widget, by):
        start = widget.pos() + QPoint(5, 5)
        for kind, at, button, held in (
                (QEvent.MouseButtonPress, start, Qt.LeftButton, Qt.LeftButton),
                (QEvent.MouseMove, start + by, Qt.NoButton, Qt.LeftButton),
                (QEvent.MouseButtonRelease, start + by, Qt.LeftButton, Qt.NoButton)):
            app.sendEvent(widget, QMouseEvent(kind, QPointF(5, 5), QPointF(at), button, held, Qt.NoModifier))

    @staticmethod
    def corner(widget):
        image = QImage(widget.size(), QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        widget.render(image, QPoint(), QRegion(), QWidget.RenderFlag(0))
        return image.pixelColor(widget.width() // 2, 1)

    def test_drag_only_when_allowed_and_position_survives_restart(self):
        widget = self.widget()
        home = widget.pos()
        self.drag(widget, QPoint(100, -200))
        self.assertEqual(widget.pos(), home)

        widget.drag_action.setChecked(True)
        self.drag(widget, QPoint(100, -200))
        self.assertEqual(widget.pos(), home + QPoint(100, -200))
        self.assertEqual(self.widget(Settings.load()).pos(), home + QPoint(100, -200))

        widget.dock()
        self.assertEqual(widget.pos(), home)
        self.assertIsNone(Settings.load().x)

    def test_position_on_a_missing_screen_is_brought_back(self):
        widget = self.widget(Settings(x=90000, y=-90000))
        self.assertTrue(app.primaryScreen().geometry().contains(widget.geometry()))

    def test_gap_between_scaled_screens_keeps_the_nearest(self):
        screens = [mock.Mock(geometry=lambda: QRect(0, 0, 1707, 1067)),
                   mock.Mock(geometry=lambda: QRect(2560, 0, 1920, 1080))]
        with mock.patch.object(QApplication, "screens", return_value=screens):
            self.assertEqual(on_screen(QRect(2411, 300, 190, 36)).x(), 2560)

    def test_background_choice(self):
        widget = self.widget()
        self.assertEqual(self.corner(widget).alpha(), 1)
        black = next(a for a in widget.background_group.actions() if a.text() == "Black")
        black.trigger()
        self.assertEqual(self.corner(widget).getRgb(), (0, 0, 0, 255))
        self.assertEqual(Settings.load().background, "black")

    def test_click_signs_in_only_when_login_is_needed(self):
        widget = self.widget()
        with mock.patch.object(widget_module, "open_login") as open_login:
            self.drag(widget, QPoint(0, 0))
            open_login.assert_not_called()
            widget.src.login_state = (True, None)
            widget.tick()
            self.assertEqual(widget.cells()[0][2], "Sign in to Claude")
            open_login.return_value.poll.return_value = None
            self.drag(widget, QPoint(0, 0))
            self.drag(widget, QPoint(0, 0))  # still running: no second window
            open_login.assert_called_once()
            widget.tick()
            widget.src.recheck.assert_not_called()
            open_login.return_value.poll.return_value = 0
            widget.tick()
            widget.tick()
            widget.src.recheck.assert_called_once()

    def test_warning_before_login_ends(self):
        widget = self.widget()
        now = datetime.now().astimezone()
        for days, expected in ((20, None), (7.5, None), (6.5, 6), (0.5, 0), (-1, 0)):
            widget.src.login_state = (False, now + timedelta(days=days))
            self.assertEqual(widget.login_days_left(), expected, days)
        self.assertIn("login ends by", widget.tooltip())

    def test_error_without_data_is_shown(self):
        widget = self.widget()
        widget.src.value = ([], 0.0, "sign in to Claude Code")
        widget.tick()
        self.assertEqual(widget.cells()[0][3], "sign in to Claude Code")
        self.assertIn("sign in", widget.toolTip())

    def test_history_write_failure_is_in_the_tooltip(self):
        widget = self.widget()
        self.assertNotIn("History", widget.tooltip())
        widget.src.unsaved = "Access is denied"
        self.assertIn("History not saved: Access is denied", widget.tooltip())

    def test_both_rings_show_and_each_hides_on_its_own(self):
        widget = self.widget(codex=FakeCodex())
        self.assertEqual([c.key for c in widget.cells()],
                         ["claude:5h", "claude:Week", "codex:5h", "codex:Week"])
        self.assertTrue(widget.cells()[0].note.startswith("Claude 5h"))
        self.assertTrue(widget.cells()[2].note.startswith("Codex 5h"))
        both = widget.width()
        self.assertIn("Codex", widget.tooltip())

        widget.sync_show_actions()
        widget.codex_action.trigger()  # untick
        self.assertEqual({c.group for c in widget.cells()}, {"Claude"})
        self.assertEqual(widget.cells()[0].note.split(" · ")[0], "5h")  # no tag when alone
        self.assertLess(widget.width(), both)
        self.assertNotIn("Codex", widget.tooltip())
        self.assertFalse(Settings.load().show_codex)

        widget.sync_show_actions()
        self.assertFalse(widget.claude_action.isEnabled())  # the last one cannot be unticked
        widget.codex_action.trigger()  # tick again
        self.assertEqual({c.group for c in widget.cells()}, {"Claude", "Codex"})

    def test_last_ring_group_cannot_be_unticked_and_missing_codex_is_hidden(self):
        codex = FakeCodex()
        widget = self.widget(Settings(show_claude=False), codex)
        self.assertEqual({c.group for c in widget.cells()}, {"Codex"})
        self.assertEqual(widget.cells()[0].note.split(" · ")[0], "5h")
        widget.contextMenuEvent(mock.Mock(globalX=lambda: 0))
        widget.menu.hide()
        self.assertFalse(widget.codex_action.isEnabled())
        self.assertTrue(widget.claude_action.isEnabled())

        codex.installed = False  # Codex removed: Claude comes back instead of an empty strip
        widget.tick()
        self.assertEqual({c.group for c in widget.cells()}, {"Claude"})

    def test_sign_in_button_is_only_the_claude_cell(self):
        widget = self.widget(codex=FakeCodex())
        widget.src.login_state = (True, None)
        widget.tick()
        self.assertEqual([c.group for c in widget.cells()], ["Claude", "Codex", "Codex"])
        cell, x, width = widget.layout(widget.cells())[0][0]
        self.assertTrue(widget.sign_in_hit(QPoint(x + 3, 10)))
        self.assertTrue(widget.sign_in_hit(QPoint(2, 10)))
        self.assertFalse(widget.sign_in_hit(QPoint(widget.width() - 20, 10)))
        with mock.patch.object(widget_module, "open_login") as open_login:
            self.drag(widget, QPoint(0, 0))  # press at (5, 5): on the button
            open_login.assert_called_once()

    def test_refresh_pokes_both_sources(self):
        widget = self.widget(codex=FakeCodex())
        widget.src.poke = mock.Mock()
        widget.refresh()
        widget.src.poke.assert_called_once()
        widget.codex.poke.assert_called_once()

    def test_left_view_per_provider_keeps_the_colour_of_what_is_used(self):
        widget = self.widget(Settings(claude_view="left"), FakeCodex())
        claude, _, codex, _ = widget.cells()
        self.assertEqual((claude.pct, claude.value, claude.level), (86.0, "86% left", 14.0))
        self.assertEqual((codex.pct, codex.value, codex.level), (12.0, "12%", 12.0))  # Codex still shows used
        week = widget.cells()[1]
        self.assertEqual((week.pct, week.level), (17.0, 83.0))  # 83% used is yellow, though the ring is short
        self.assertEqual(widget_module.level_color(week.level).name(), widget_module.YELLOW.lower())
        self.assertIn("83.0% used, 17.0% left", widget.tooltip())

        widget.sync_show_actions()
        widget.options["Codex"]["views"]["left"].trigger()
        self.assertEqual(Settings.load().codex_view, "left")
        self.assertEqual(widget.cells()[2].value, "88% left")
        widget.options["Claude"]["views"]["used"].trigger()
        self.assertEqual(widget.cells()[0].value, "14%")

    def test_a_limit_can_be_hidden_but_one_always_stays(self):
        widget = self.widget(codex=FakeCodex())
        widget.sync_show_actions()
        widget.options["Claude"]["windows"]["5h"].trigger()  # untick
        self.assertEqual([c.key for c in widget.cells()], ["claude:Week", "codex:5h", "codex:Week"])
        self.assertEqual(Settings.load().claude_windows, ["Week"])
        widget.sync_show_actions()
        self.assertFalse(widget.options["Claude"]["windows"]["Week"].isEnabled())
        self.assertTrue(widget.options["Codex"]["windows"]["Week"].isEnabled())
        widget.set_window("Claude", "Week", False)  # even if asked, the last one stays
        self.assertEqual(Settings.load().claude_windows, ["Week"])
        widget.options["Claude"]["windows"]["5h"].trigger()  # tick again
        self.assertEqual(Settings.load().claude_windows, ["5h", "Week"])

    def test_a_chosen_window_that_does_not_exist_shows_what_there_is(self):
        codex = FakeCodex()
        codex.value = ([("Week", 49.0, None)], time.time(), "")
        widget = self.widget(Settings(codex_windows=["5h"]), codex)
        self.assertEqual([c.key for c in widget.cells()][2:], ["codex:Week"])


if __name__ == "__main__":
    unittest.main()
