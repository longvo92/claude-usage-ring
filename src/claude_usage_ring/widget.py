"""The widget: rings with percentages and reset times, for Claude and Codex."""
from __future__ import annotations

import math
import time
from datetime import datetime
from typing import NamedTuple

from PySide6.QtCore import QEasingCurve, QPoint, QRect, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QActionGroup, QColor, QCursor, QFont, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QWidget

from . import win
from .settings import BACKGROUNDS, BLACK, LEFT, USED, WINDOWS, Settings
from .usage import LOGIN_WARN_DAYS, STALE_S, open_login

TICK_MS = 1000

# Logical pixels; Qt applies the display scale.
LEFT_OFFSET = 8
HEIGHT, PAD_X, RADIUS = 36, 8, 6
RING, STROKE = 14, 2  # same size as the usage ring in Claude Code
TEXT_GAP, CELL_GAP, GROUP_GAP = 7, 14, 22
VALUE_PX, NOTE_PX, LINE_H = 11, 10, 14
DOT = 5               # "login ends soon" mark

GREEN, YELLOW, RED = "#6fcf97", "#f2b94b", "#f2766b"


CLAUDE, CODEX = "Claude", "Codex"


class Cell(NamedTuple):
    key: str            # unique per ring; also keys the animation
    pct: float | None
    value: str
    note: str
    stale: bool
    group: str          # CLAUDE or CODEX
    level: float | None = None  # how much is used: sets the colour, whatever the ring shows


def usage_line(label: str, used: float, reset: datetime | None) -> str:
    left = 100 - min(max(used, 0.0), 100.0)
    return f"{label}: {used:.1f}% used, {left:.1f}% left" + (f", resets {reset:%a %H:%M}" if reset else "")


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

    def __init__(self, src, settings: Settings, codex=None) -> None:
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.NoDropShadowWindowHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_AlwaysShowToolTips)
        self.src = src
        self.codex = codex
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
        self.menu.addAction("Refresh now", self.refresh)
        self.menu.addSeparator()
        self.options = {name: self._provider_menu(name) for name in (CLAUDE, CODEX)}
        self.claude_action, self.codex_action = (self.options[name]["show"] for name in (CLAUDE, CODEX))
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
        self.setMouseTracking(True)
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

    def providers(self) -> list[str]:
        """What is on the strip: what the user left ticked, minus Codex when it is not installed."""
        names = []
        if self.settings.show_claude:
            names.append(CLAUDE)
        if self.codex is not None and self.settings.show_codex and self.codex.available():
            names.append(CODEX)
        return names or [CLAUDE]  # never an empty strip

    def cells(self) -> list[Cell]:
        names = self.providers()
        tag = len(names) > 1
        cells: list[Cell] = []
        if CLAUDE in names:
            cells += self._cells(CLAUDE, self.src, tag, self.claude_login_needed(), self.claude_stale())
        if CODEX in names:
            cells += self._cells(CODEX, self.codex, tag, False, bool(self.codex.snapshot()[2]))
        return cells

    def _cells(self, group: str, src, tag: bool, sign_in: bool, stale: bool) -> list[Cell]:
        rows, _, error = src.snapshot()
        key = group.lower()
        if sign_in:
            return [Cell(key, None, f"Sign in to {group}", error, False, group)]
        chosen = getattr(self.settings, f"{key}_windows")
        # A limit the user cannot switch off (e.g. a 1-hour one) always shows; so does everything
        # when none of the chosen ones exists.
        rows = [row for row in rows if row[0] in chosen or row[0] not in WINDOWS] or rows
        if not rows:
            return [Cell(key, None, f"{group} usage", error, stale, group)]
        left = getattr(self.settings, f"{key}_view") == LEFT
        cells = []
        for label, used, reset in rows:
            shown = 100 - min(max(used, 0.0), 100.0) if left else used
            note = " · ".join(filter(None, (f"{group} {label}" if tag else label, fmt_reset(reset))))
            cells.append(Cell(f"{key}:{label}", shown, f"{shown:.0f}% left" if left else f"{shown:.0f}%",
                              note, stale, group, used))
        return cells

    def claude_login_needed(self) -> bool:
        return CLAUDE in self.providers() and self.src.login()[0]

    def login_days_left(self) -> int | None:
        """Whole days until the login ends, when that is soon enough to warn about."""
        needed, end = self.src.login()
        if CLAUDE not in self.providers() or needed or end is None:
            return None
        days = int((end.timestamp() - time.time()) // 86400)
        return max(days, 0) if days < LOGIN_WARN_DAYS else None

    def claude_stale(self) -> bool:
        if self.src.login()[0]:
            return False  # "Sign in" is a button, not old data
        _, fetched_at, error = self.src.snapshot()
        return bool(error) or time.time() - fetched_at > STALE_S

    def tooltip(self) -> str:
        names = self.providers()
        sections = []
        if CLAUDE in names:
            sections.append(self._claude_tooltip(len(names) > 1))
        if CODEX in names:
            sections.append(self._codex_tooltip(len(names) > 1))
        return "\n\n".join(sections)

    def _claude_tooltip(self, title: bool) -> str:
        rows, fetched_at, error = self.src.snapshot()
        needed, end = self.src.login()
        if needed:
            return "Your Claude login has ended or is missing.\nClick to run: claude auth login"
        lines = ["Claude"] if title else []
        lines += [usage_line(label, pct, reset)
                  for label, pct, reset in rows]
        if fetched_at:
            lines.append(f"Updated {datetime.fromtimestamp(fetched_at):%H:%M}")
        if error:
            lines.append(f"Status: {error}")
        if self.src.history_error():
            lines.append(f"History not saved: {self.src.history_error()}")
        if self.login_days_left() is not None:
            lines.append(f"Your Claude login ends by {end:%a %d %b}. Right-click to sign in again.")
        return "\n".join(lines)

    def _codex_tooltip(self, title: bool) -> str:
        rows, written_at, error = self.codex.snapshot()
        lines = ["Codex"] if title else []
        lines += [usage_line(label, pct, reset)
                  for label, pct, reset in rows]
        if written_at:
            lines.append(f"Last Codex activity {datetime.fromtimestamp(written_at):%a %H:%M}")
        if error:
            lines.append(f"Status: {error}")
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
        cells, light = self.cells(), win.light_taskbar()
        target = {cell.key: cell.pct for cell in cells if cell.pct is not None}
        if target != self.target:
            self.start = {key: self.shown.get(key, 0.0) for key in target}
            self.target = target
            self.value_anim.stop()
            self.value_anim.start()
        self.light = light
        self.setToolTip(self.tooltip())
        self.set_cursor()
        self.place(cells)
        state = (cells, light, self.login_days_left())
        if state != self.state:
            self.state = state
            self.update()
        if not self.isVisible():
            self.show()
        # The taskbar takes the top of the z-order when clicked.
        win.keep_on_top(int(self.winId()))

    def layout(self, cells: list[Cell]) -> tuple[list[tuple[Cell, int, int]], int]:
        """Each cell with its left edge and width, and the width of the whole strip."""
        out, x = [], PAD_X
        for i, cell in enumerate(cells):
            if i:
                x += GROUP_GAP if cell.group != cells[i - 1].group else CELL_GAP
            width = self.cell_width(cell.value, cell.note)
            out.append((cell, x, width))
            x += width
        return out, x + PAD_X

    def place(self, cells: list[Cell]) -> None:
        if self.dragging:
            return
        width = self.layout(cells)[1]
        if self.settings.x is None or self.settings.y is None:
            rect = self.docked_rect(width)
        else:
            rect = on_screen(QRect(self.settings.x, self.settings.y, width, HEIGHT))
        if rect != self.geometry():
            self.setGeometry(rect)

    def sign_in_hit(self, at: QPoint) -> bool:
        """Is at over the Claude 'Sign in' button? Its edges run out to the strip's edges."""
        if not self.claude_login_needed():
            return False
        cells = self.layout(self.cells())[0]
        for i, (cell, x, width) in enumerate(cells):
            if cell.group == CLAUDE:
                left = 0 if i == 0 else x - GROUP_GAP // 2
                right = self.width() if i == len(cells) - 1 else x + width + GROUP_GAP // 2
                return left <= at.x() < right and 0 <= at.y() < self.height()
        return False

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
        self.shown = {key: self.start.get(key, 0.0) + (end - self.start.get(key, 0.0)) * t
                      for key, end in self.target.items()}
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

        for cell, x, width in self.layout(self.cells())[0]:
            ring = QRectF(x, (self.height() - RING) / 2, RING, RING)
            self._paint_ring(p, ring, ink, cell.level, self.shown.get(cell.key, 0.0), cell.stale)
            self._paint_text(p, ring.right() + TEXT_GAP, x + width, ink, cell.value, cell.note, cell.stale)
        if self.login_days_left() is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(YELLOW))
            p.drawEllipse(QRectF(self.width() - DOT - 2, 3, DOT, DOT))

    @staticmethod
    def _paint_ring(p: QPainter, ring: QRectF, ink: QColor, level: float | None,
                    shown: float, stale: bool) -> None:
        arc = ring.adjusted(STROKE / 2, STROKE / 2, -STROKE / 2, -STROKE / 2)
        track = QColor(ink)
        track.setAlphaF(0.14)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(track, STROKE))
        p.drawEllipse(arc)
        if level is None or shown <= 0:
            return
        color = QColor(ink) if stale else level_color(level)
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
        self.set_cursor()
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
        elif self.sign_in_hit(event.position().toPoint()):
            self.sign_in()

    def contextMenuEvent(self, event) -> None:
        days = self.login_days_left()
        self.login_action.setText("Sign in to Claude…" if days is None else
                                  f"Sign in again (login ends in {days} d)…" if days else
                                  "Sign in again (login ends today)…")
        self.sync_show_actions()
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

    def _provider_menu(self, name: str) -> dict:
        """Submenu of one provider: show it, used or left, which limits."""
        menu = self.menu.addMenu(name)
        parts: dict = {"show": menu.addAction("Show")}
        menu.addSeparator()
        parts["views"], parts["windows"] = {}, {}
        group = QActionGroup(self)  # exclusive
        for view, text in ((USED, "Used"), (LEFT, "Left")):
            action = parts["views"][view] = menu.addAction(text)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked, view=view: self.set_view(name, view))
            group.addAction(action)
        menu.addSeparator()
        for window in WINDOWS:
            action = parts["windows"][window] = menu.addAction(window)
            action.setCheckable(True)
            action.triggered.connect(lambda checked, window=window: self.set_window(name, window, checked))
        parts["show"].setCheckable(True)
        parts["show"].triggered.connect(lambda checked: self.set_shown(name, checked))
        return parts

    def sync_show_actions(self) -> None:
        names = self.providers()
        available = self.codex is not None and self.codex.available()
        for name in (CLAUDE, CODEX):
            parts, key = self.options[name], name.lower()
            show = parts["show"]
            show.setChecked(name in names)
            if name == CLAUDE:
                show.setEnabled(names != [CLAUDE])  # one ring group always stays
            else:
                show.setEnabled(available and names != [CODEX])
                show.setText("Show" if available else "Not found")
            for view, action in parts["views"].items():
                action.setChecked(getattr(self.settings, f"{key}_view") == view)
            chosen = getattr(self.settings, f"{key}_windows")
            for window, action in parts["windows"].items():
                action.setChecked(window in chosen)
                action.setEnabled(not (window in chosen and len(chosen) == 1))  # one limit always stays

    def set_cursor(self) -> None:
        shape = (Qt.PointingHandCursor if self.sign_in_hit(self.mapFromGlobal(QCursor.pos())) else
                 Qt.SizeAllCursor if self.settings.draggable else Qt.ArrowCursor)
        if self.cursor().shape() != shape:
            self.setCursor(shape)

    def refresh(self) -> None:
        self.src.poke()
        if self.codex is not None:
            self.codex.poke()

    def set_view(self, name: str, view: str) -> None:
        setattr(self.settings, f"{name.lower()}_view", view)
        self.save_settings()
        self.tick()

    def set_window(self, name: str, window: str, enabled: bool) -> None:
        attr = f"{name.lower()}_windows"
        chosen = {*getattr(self.settings, attr)} - {window} | ({window} if enabled else set())
        if chosen:
            setattr(self.settings, attr, [w for w in WINDOWS if w in chosen])
            self.save_settings()
        self.tick()

    def set_shown(self, name: str, enabled: bool) -> None:
        if name == CLAUDE:
            self.settings.show_claude = enabled
        else:
            self.settings.show_codex = enabled
        self.save_settings()
        self.tick()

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
