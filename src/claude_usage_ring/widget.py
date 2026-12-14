"""The widget: two rings with percentages and reset times."""
from __future__ import annotations

import math
import time
from datetime import datetime

from PySide6.QtCore import QEasingCurve, QPoint, QRect, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QActionGroup, QColor, QFont, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QWidget

from . import win
from .settings import BACKGROUNDS, BLACK, Settings
from .usage import LOGIN_WARN_DAYS, STALE_S, open_login

TICK_MS = 1000

# Logical pixels; Qt applies the display scale.
LEFT_OFFSET = 8
HEIGHT, PAD_X, RADIUS = 36, 8, 6
RING, STROKE = 14, 2  # same size as the usage ring in Claude Code
TEXT_GAP, CELL_GAP = 7, 14
VALUE_PX, NOTE_PX, LINE_H = 11, 10, 14
DOT = 5               # "login ends soon" mark

GREEN, YELLOW, RED = "#6fcf97", "#f2b94b", "#f2766b"


def fmt_reset(when: datetime | None) -> str:
    if when is None:
        return ""
    left = when.timestamp() - time.time()
    if left <= 0:
        return "now"
    if left < 86400:
        h, m = divmod(int(left // 60), 60)
        return f"{h}h{m:02d}" if h else f"{m}m"
    return when.strftime("%a %H:%M")


class UsageRing(QWidget):
    """Frameless strip, transparent or black, docked on the taskbar or dragged anywhere."""

    def __init__(self, src, settings: Settings) -> None:
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.NoDropShadowWindowHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_AlwaysShowToolTips)
        self.src = src
        self.settings = settings
        self.light = win.light_taskbar()
        self.grab: QPoint | None = None      # cursor offset inside the widget while pressed
        self.press_at = QPoint()
        self.dragging = False
        self.shown: dict[str, float] = {}    # label -> value currently drawn (animated)
        self.target: dict[str, float] = {}
        self.start: dict[str, float] = {}
        self.hover = 0.0
        self.state = None                    # last drawn texts; repaint only on change

        self.value_font = self._font(VALUE_PX, QFont.DemiBold)
        self.note_font = self._font(NOTE_PX, QFont.Normal)

        self.value_anim = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=900)
        self.value_anim.setEasingCurve(QEasingCurve.OutCubic)
        self.value_anim.valueChanged.connect(self._on_value_step)
        self.hover_anim = QVariantAnimation(self, duration=160)
        self.hover_anim.valueChanged.connect(self._on_hover_step)

        self.login_process = None

        self.menu = QMenu()
        self.login_action = self.menu.addAction("Sign in to Claude…", self.sign_in)
        self.menu.addAction("Refresh now", self.src.poke)
        self.menu.addSeparator()
        backgrounds = self.menu.addMenu("Background")
        self.background_group = QActionGroup(self)  # exclusive
        for name in BACKGROUNDS:
            action = backgrounds.addAction(name.capitalize())
            action.setCheckable(True)
            action.setChecked(name == settings.background)
            action.triggered.connect(lambda _checked, name=name: self.set_background(name))
            self.background_group.addAction(action)
        self.drag_action = self.menu.addAction("Allow dragging")
        self.drag_action.setCheckable(True)
        self.drag_action.setChecked(settings.draggable)
        self.drag_action.toggled.connect(self.set_draggable)
        self.dock_action = self.menu.addAction("Back to taskbar", self.dock)
        self.startup_action = self.menu.addAction("Start with Windows")
        self.startup_action.setCheckable(True)
        self.startup_action.triggered.connect(self.set_autostart)
        self.menu.addSeparator()
        self.menu.addAction("Exit", QApplication.quit)
        self.set_cursor()

        self.timer = QTimer(self, interval=TICK_MS)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.tick()

    @staticmethod
    def _font(px: int, weight: QFont.Weight) -> QFont:
        font = QFont()
        font.setFamilies(["Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI"])
        font.setPixelSize(px)
        font.setWeight(weight)
        return font

    # --- data -> view -------------------------------------------------------------

    def cells(self) -> list[tuple[str, float | None, str, str]]:
        """(label, percent or None, value text, note text) for each gauge."""
        rows, _, error = self.src.snapshot()
        if self.src.login()[0]:
            return [("", None, "Sign in to Claude", error)]
        if not rows:
            return [("", None, "Claude usage", error)]
        return [(label, pct, f"{pct:.0f}%", " · ".join(filter(None, (label, fmt_reset(reset)))))
                for label, pct, reset in rows]

    def login_days_left(self) -> int | None:
        """Whole days until the login ends, when that is soon enough to warn about."""
        needed, end = self.src.login()
        if needed or end is None:
            return None
        days = int((end.timestamp() - time.time()) // 86400)
        return max(days, 0) if days < LOGIN_WARN_DAYS else None

    def stale(self) -> bool:
        if self.src.login()[0]:
            return False  # "Sign in" is a button, not old data
        _, fetched_at, error = self.src.snapshot()
        return bool(error) or time.time() - fetched_at > STALE_S

    def tooltip(self) -> str:
        rows, fetched_at, error = self.src.snapshot()
        needed, end = self.src.login()
        if needed:
            return "Your Claude login has ended or is missing.\nClick to run: claude auth login"
        lines = [f"{label}: {pct:.1f}%" + (f", resets {reset:%a %H:%M}" if reset else "")
                 for label, pct, reset in rows]
        if fetched_at:
            lines.append(f"Updated {datetime.fromtimestamp(fetched_at):%H:%M}")
        if error:
            lines.append(f"Status: {error}")
        if self.login_days_left() is not None:
            lines.append(f"Your Claude login ends by {end:%a %d %b}. Right-click to sign in again.")
        return "\n".join(lines)

    def cell_width(self, value: str, note: str) -> int:
        text = max(QFontMetricsF(self.value_font).horizontalAdvance(value),
                   QFontMetricsF(self.note_font).horizontalAdvance(note))
        return math.ceil(RING + TEXT_GAP + text)

    def tick(self) -> None:
        if self.menu.isVisible():
            return  # re-raising the strip now would cover the menu
        if self.login_process is not None and self.login_process.poll() is not None:
            self.login_process = None
            self.src.recheck()
        if win.fullscreen_app_over(int(self.winId())):
            self.grab, self.dragging = None, False  # a hidden window gets no release event
            self.hide()
            return
        cells, stale, light = self.cells(), self.stale(), win.light_taskbar()
        target = {label: pct for label, pct, _, _ in cells if pct is not None}
        if target != self.target:
            self.start = {label: self.shown.get(label, 0.0) for label in target}
            self.target = target
            self.value_anim.stop()
            self.value_anim.start()
        self.light = light
        self.setToolTip(self.tooltip())
        self.set_cursor()
        self.place(cells)
        state = (cells, stale, light, self.login_days_left())
        if state != self.state:
            self.state = state
            self.update()
        if not self.isVisible():
            self.show()
        # The taskbar takes the top of the z-order when clicked.
        win.keep_on_top(int(self.winId()))

    def place(self, cells) -> None:
        if self.dragging:
            return
        width = (2 * PAD_X + CELL_GAP * (len(cells) - 1)
                 + sum(self.cell_width(value, note) for _, _, value, note in cells))
        if self.settings.x is None or self.settings.y is None:
            rect = self.docked_rect(width)
        else:
            rect = on_screen(QRect(self.settings.x, self.settings.y, width, HEIGHT))
        if rect != self.geometry():
            self.setGeometry(rect)

    @staticmethod
    def docked_rect(width: int) -> QRect:
        screen = QApplication.primaryScreen()
        full, work = screen.geometry(), screen.availableGeometry()
        bar_h = full.bottom() - work.bottom()
        if bar_h <= 0:  # auto-hidden, or not at the bottom
            bar_h = 48
        return QRect(full.left() + LEFT_OFFSET, full.bottom() + 1 - (bar_h + HEIGHT) // 2, width, HEIGHT)

    # --- animation ------------------------------------------------------------------

    def _on_value_step(self, t: float) -> None:
        self.shown = {label: self.start.get(label, 0.0) + (end - self.start.get(label, 0.0)) * t
                      for label, end in self.target.items()}
        self.update()

    def _on_hover_step(self, value: float) -> None:
        self.hover = value
        self.update()

    def _hover_to(self, value: float) -> None:
        self.hover_anim.stop()
        self.hover_anim.setStartValue(self.hover)
        self.hover_anim.setEndValue(value)
        self.hover_anim.start()

    # --- painting -------------------------------------------------------------------

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        # Windows passes clicks through alpha 0, so keep an invisible alpha of 1.
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        black = self.settings.background == BLACK
        ink = QColor("#1b1b1b") if self.light and not black else QColor("#ffffff")
        if black:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#000000"))
            p.drawRoundedRect(QRectF(self.rect()), RADIUS, RADIUS)
        if self.hover:
            glow = QColor(ink)
            glow.setAlphaF(0.08 * self.hover)
            p.setPen(Qt.NoPen)
            p.setBrush(glow)
            p.drawRoundedRect(QRectF(self.rect()), RADIUS, RADIUS)

        stale = self.stale()
        x = float(PAD_X)
        for label, pct, value, note in self.cells():
            ring = QRectF(x, (self.height() - RING) / 2, RING, RING)
            self._paint_ring(p, ring, ink, pct, self.shown.get(label, 0.0), stale)
            width = self.cell_width(value, note)
            self._paint_text(p, ring.right() + TEXT_GAP, x + width, ink, value, note, stale)
            x += width + CELL_GAP
        if self.login_days_left() is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(YELLOW))
            p.drawEllipse(QRectF(self.width() - DOT - 2, 3, DOT, DOT))

    @staticmethod
    def _paint_ring(p: QPainter, ring: QRectF, ink: QColor, pct: float | None,
                    shown: float, stale: bool) -> None:
        arc = ring.adjusted(STROKE / 2, STROKE / 2, -STROKE / 2, -STROKE / 2)
        track = QColor(ink)
        track.setAlphaF(0.14)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(track, STROKE))
        p.drawEllipse(arc)
        if pct is None or shown <= 0:
            return
        color = QColor(ink) if stale else level_color(pct)
        if stale:
            color.setAlphaF(0.4)
        p.setPen(QPen(color, STROKE, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(arc, 90 * 16, -round(min(shown, 100) / 100 * 360 * 16))

    def _paint_text(self, p: QPainter, left: float, right: float, ink: QColor,
                    value: str, note: str, stale: bool) -> None:
        middle = self.height() / 2
        for font, text, top, alpha in ((self.value_font, value, middle - LINE_H, 0.55 if stale else 0.95),
                                       (self.note_font, note, middle, 0.45 if stale else 0.62)):
            color = QColor(ink)
            color.setAlphaF(alpha)
            p.setFont(font)
            p.setPen(color)
            p.drawText(QRectF(left, top, right - left + 2, LINE_H), Qt.AlignLeft | Qt.AlignVCenter, text)

    # --- input ----------------------------------------------------------------------

    def enterEvent(self, _event) -> None:
        self._hover_to(1.0)

    def leaveEvent(self, _event) -> None:
        self._hover_to(0.0)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.press_at = event.globalPosition().toPoint()
            self.grab = self.press_at - self.pos()

    def mouseMoveEvent(self, event) -> None:
        if self.grab is None or not self.settings.draggable:
            return
        at = event.globalPosition().toPoint()
        if not self.dragging:
            if (at - self.press_at).manhattanLength() < QApplication.startDragDistance():
                return
            self.dragging = True
        self.move(at - self.grab)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.LeftButton or self.grab is None:
            return
        self.grab = None
        if self.dragging:
            self.dragging = False
            spot = on_screen(self.geometry())
            self.settings.x, self.settings.y = spot.x(), spot.y()
            self.save_settings()
            self.tick()
        elif self.src.login()[0] and self.rect().contains(event.position().toPoint()):
            self.sign_in()

    def contextMenuEvent(self, event) -> None:
        days = self.login_days_left()
        self.login_action.setText("Sign in to Claude…" if days is None else
                                  f"Sign in again (login ends in {days} d)…" if days else
                                  "Sign in again (login ends today)…")
        self.dock_action.setEnabled(self.settings.x is not None)
        self.startup_action.setChecked(win.autostart_enabled())
        height = self.menu.sizeHint().height()
        top = self.geometry().top() - height - 4
        if top < self.screen().geometry().top():
            top = self.geometry().bottom() + 5
        self.menu.popup(QPoint(event.globalX(), top))
        # The strip never takes focus; without this a click elsewhere would not close the menu.
        win.focus(int(self.menu.winId()))

    # --- menu actions ---------------------------------------------------------------

    def set_cursor(self) -> None:
        shape = (Qt.PointingHandCursor if self.src.login()[0] else
                 Qt.SizeAllCursor if self.settings.draggable else Qt.ArrowCursor)
        if self.cursor().shape() != shape:
            self.setCursor(shape)

    def sign_in(self) -> None:
        if self.login_process is not None and self.login_process.poll() is None:
            return  # its console window is still open
        try:
            self.login_process = open_login()
        except OSError as e:
            self.warn("Could not start the login", e)
            return
        if self.login_process is None:
            self.warn("Could not start the login",
                      "The claude command was not found. Install Claude Code, or sign in from a terminal.")

    def set_draggable(self, enabled: bool) -> None:
        self.settings.draggable = enabled
        self.set_cursor()
        self.save_settings()

    def set_background(self, name: str) -> None:
        self.settings.background = name
        self.save_settings()
        self.update()

    def dock(self) -> None:
        self.settings.x = self.settings.y = None
        self.save_settings()
        self.tick()

    def set_autostart(self, enabled: bool) -> None:
        try:
            win.set_autostart(enabled)
        except OSError as e:
            self.warn("Could not change the startup setting", e)

    def save_settings(self) -> None:
        try:
            self.settings.save()
        except OSError as e:
            self.warn("Could not save the settings", e)

    @staticmethod
    def warn(what: str, error: OSError | str) -> None:
        QMessageBox.warning(None, "Claude Usage Ring", f"{what}:\n{error}")


def distance(area: QRect, point: QPoint) -> int:
    dx = max(area.left() - point.x(), 0, point.x() - area.right())
    dy = max(area.top() - point.y(), 0, point.y() - area.bottom())
    return dx + dy


def on_screen(rect: QRect) -> QRect:
    """rect moved fully onto the nearest screen. Screens with different scaling have gaps
    between them in logical pixels, so the centre may lie on none."""
    area = min((screen.geometry() for screen in QApplication.screens()),
               key=lambda geometry: distance(geometry, rect.center()))
    x = max(area.left(), min(rect.x(), area.right() + 1 - rect.width()))
    y = max(area.top(), min(rect.y(), area.bottom() + 1 - rect.height()))
    return QRect(x, y, rect.width(), rect.height())


def level_color(pct: float) -> QColor:
    return QColor(GREEN if pct < 60 else YELLOW if pct < 85 else RED)
