"""Windows calls: z-order, fullscreen detection, theme, autostart, single instance."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import subprocess
import sys
import winreg
from pathlib import Path

THEME_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Task Manager keeps its own on/off switch here; an odd first byte means off.
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
RUN_VALUE = "ClaudeUsageRing"

HWND_TOPMOST = -1
SWP_KEEP = 0x0001 | 0x0002 | 0x0010  # NOSIZE | NOMOVE | NOACTIVATE
MONITOR_DEFAULTTONEAREST = 2
GWL_STYLE, WS_CAPTION = -16, 0x00C00000
ERROR_ALREADY_EXISTS = 183


class MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


class LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


user32 = ctypes.WinDLL("user32")
for _name in ("GetForegroundWindow", "GetShellWindow", "GetDesktopWindow"):
    getattr(user32, _name).restype = wt.HWND
user32.GetClassNameW.argtypes = (wt.HWND, wt.LPWSTR, ctypes.c_int)
user32.GetWindowRect.argtypes = (wt.HWND, ctypes.POINTER(wt.RECT))
user32.SetForegroundWindow.argtypes = (wt.HWND,)
user32.SetWindowPos.argtypes = (wt.HWND, wt.HWND, *(ctypes.c_int,) * 4, wt.UINT)
user32.MonitorFromWindow.argtypes = (wt.HWND, wt.DWORD)
user32.MonitorFromWindow.restype = wt.HMONITOR
user32.GetMonitorInfoW.argtypes = (wt.HMONITOR, ctypes.POINTER(MonitorInfo))
user32.IsZoomed.argtypes = (wt.HWND,)
user32.GetWindowLongW.argtypes = (wt.HWND, ctypes.c_int)
user32.GetLastInputInfo.argtypes = (ctypes.POINTER(LastInputInfo),)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW.argtypes = (wt.LPVOID, wt.BOOL, wt.LPCWSTR)
kernel32.CreateMutexW.restype = wt.HANDLE
kernel32.GetTickCount.restype = wt.DWORD


def claim_single_instance() -> bool:
    """False when another copy already runs. The handle lives as long as the process."""
    claim_single_instance.handle = kernel32.CreateMutexW(None, False, "Local\\ClaudeUsageRing")
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


def keep_on_top(hwnd: int) -> None:
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_KEEP)


def focus(hwnd: int) -> None:
    user32.SetForegroundWindow(hwnd)


def idle_seconds() -> float:
    """Time since the last mouse or keyboard input."""
    info = LastInputInfo(cbSize=ctypes.sizeof(LastInputInfo))
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000


def is_maximized(hwnd: int) -> bool:
    """A normal maximized window. Where no taskbar takes space it also covers the monitor."""
    return bool(user32.IsZoomed(hwnd)) and user32.GetWindowLongW(hwnd, GWL_STYLE) & WS_CAPTION == WS_CAPTION


def fullscreen_app_over(hwnd: int) -> bool:
    """True when the foreground window covers the whole monitor that hwnd is on."""
    front = user32.GetForegroundWindow()
    if not front or front in (user32.GetShellWindow(), user32.GetDesktopWindow()):
        return False
    name = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(front, name, 64)
    if name.value in ("WorkerW", "Progman", "Shell_TrayWnd", "Shell_SecondaryTrayWnd") or is_maximized(front):
        return False
    info = MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
    rect = wt.RECT()
    monitor = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if not (user32.GetMonitorInfoW(monitor, ctypes.byref(info))
            and user32.GetWindowRect(front, ctypes.byref(rect))):
        return False
    screen = info.rcMonitor
    return (rect.left <= screen.left and rect.top <= screen.top
            and rect.right >= screen.right and rect.bottom >= screen.bottom)


def light_taskbar() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, THEME_KEY) as key:
            return bool(winreg.QueryValueEx(key, "SystemUsesLightTheme")[0])
    except OSError:
        return False


def autostart_command() -> str:
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else Path(sys.executable)
    return subprocess.list2cmdline([str(exe), "-m", "claude_usage_ring"])


def autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_VALUE)
    except FileNotFoundError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY) as key:
            state = winreg.QueryValueEx(key, RUN_VALUE)[0]
    except FileNotFoundError:
        return True
    return not (state and state[0] & 1)


def set_autostart(enabled: bool) -> None:
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, autostart_command())
        else:
            _delete_value(key)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as key:
            _delete_value(key)  # forget an earlier "Disabled" in Task Manager
    except FileNotFoundError:
        pass


def _delete_value(key) -> None:
    try:
        winreg.DeleteValue(key, RUN_VALUE)
    except FileNotFoundError:
        pass
