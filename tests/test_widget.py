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

from claude_usage_ring import win
from claude_usage_ring.settings import Settings
from claude_usage_ring.widget import UsageRing, on_screen

app = QApplication.instance() or QApplication([])


class FakeSource:
    def __init__(self):
        now = datetime.now().astimezone()
        self.value = ([("5h", 14.0, now + timedelta(hours=4)), ("Week", 83.0, now + timedelta(days=2))],
                      time.time(), "")

    def snapshot(self):
        return self.value

    def poke(self):
        pass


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

    def widget(self, settings=None):
        widget = UsageRing(FakeSource(), settings or Settings())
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

    def test_error_without_data_is_shown(self):
        widget = self.widget()
        widget.src.value = ([], 0.0, "sign in to Claude Code")
        widget.tick()
        self.assertEqual(widget.cells()[0][3], "sign in to Claude Code")
        self.assertIn("sign in", widget.toolTip())


if __name__ == "__main__":
    unittest.main()
