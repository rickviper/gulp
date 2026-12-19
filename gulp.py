#!/usr/bin/env python3
"""Gulp for Windows 11.

An hourly hydration reminder that runs in the notification area and shows a
real, always-on-top overlay window (not a toast), so Windows Focus Assist /
"Do Not Disturb" and maximized apps cannot suppress it. The overlay stays on
screen until you click "I have drunk" (or snooze, if enabled).

No third-party packages required.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import ctypes.wintypes as wt
import io
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import tkinter as tk
import tkinter.font as tkfont
import wave
import winsound
from array import array
from datetime import date, datetime
from functools import cache
from pathlib import Path
from tkinter import ttk

APP_NAME = "Gulp"
APP_ID = "Gulp"
MUTEX_NAME = "Local\\Gulp.SingleInstance"
SHOW_NOW_MSG = "Gulp.ShowNow.7f3c"

APP_DIR = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_ID
CONFIG_PATH = APP_DIR / "config.json"
LOG_PATH = APP_DIR / "gulp.log"
STARTUP_DIR = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / (
    "Microsoft/Windows/Start Menu/Programs/Startup"
)
SHORTCUT_PATH = STARTUP_DIR / "Gulp.lnk"


def resource_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) / "assets" if base else Path(__file__).resolve().parent / "assets"


ICON_PATH = resource_dir() / "water.ico"

# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #

def log(message: str) -> None:
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > 400_000:
            LOG_PATH.write_text("", encoding="utf-8")
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except Exception:
        pass


def fmt_clock(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%I:%M %p").lstrip("0")


def fmt_remaining(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "under a minute"
    minutes = (seconds + 59) // 60
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def launch_command() -> tuple[str, str, str]:
    """(target, arguments, working directory) used for the startup shortcut."""
    if is_frozen():
        exe = Path(sys.executable)
        return str(exe), "", str(exe.parent)
    script = Path(__file__).resolve()
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    target = pythonw if pythonw.exists() else Path(sys.executable)
    return str(target), f'"{script}"', str(script.parent)


def run_powershell(script: str, timeout: float = 30.0) -> tuple[int, str]:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=flags,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def startup_enabled() -> bool:
    return SHORTCUT_PATH.exists()


def set_startup(enabled: bool) -> None:
    if not enabled:
        try:
            SHORTCUT_PATH.unlink()
        except FileNotFoundError:
            pass
        return
    target, args, workdir = launch_command()
    icon = str(ICON_PATH) if ICON_PATH.exists() else target

    def q(value: str) -> str:
        return value.replace("'", "''")

    script = (
        "$ErrorActionPreference = 'Stop';"
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{q(str(SHORTCUT_PATH))}');"
        f"$s.TargetPath = '{q(target)}';"
        f"$s.Arguments = '{q(args)}';"
        f"$s.WorkingDirectory = '{q(workdir)}';"
        f"$s.IconLocation = '{q(icon)}';"
        "$s.Description = 'Hourly water reminders';"
        "$s.Save();"
    )
    code, output = run_powershell(script)
    if code != 0:
        raise RuntimeError(output.strip() or f"PowerShell exited with {code}")


# --------------------------------------------------------------------------- #
# Win32 plumbing
# --------------------------------------------------------------------------- #

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
shell32 = ctypes.windll.shell32

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SM_CXSMICON = 49
MONITOR_DEFAULTTONEAREST = 2


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


def enable_dpi_awareness() -> None:
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def native_hwnd(widget) -> int:
    widget.update_idletasks()
    parent = user32.GetParent(widget.winfo_id())
    return parent or widget.winfo_id()


def make_click_through(widget) -> None:
    hwnd = native_hwnd(widget)
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT)


def topmost(hwnd: int, activate: bool = False) -> None:
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
    if not activate:
        flags |= SWP_NOACTIVATE
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)


def force_foreground(hwnd: int) -> None:
    try:
        user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
    except Exception:
        pass
    try:
        fg = user32.GetForegroundWindow()
        target_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = kernel32.GetCurrentThreadId()
        attached = False
        if target_tid and target_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.SetFocus(hwnd)
            user32.SetActiveWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, target_tid, False)
    except Exception:
        log("force_foreground failed: " + traceback.format_exc().strip())


def monitor_work_area_at_cursor() -> tuple[int, int, int, int, int]:
    """(left, top, width, height, dpi) of the monitor under the mouse."""
    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    hmon = user32.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST)
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1), 96
    rc = info.rcWork
    dpi = 96
    try:
        dx, dy = wt.UINT(), wt.UINT()
        ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy))
        if dx.value:
            dpi = dx.value
    except Exception:
        pass
    return rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top, dpi


def virtual_screen() -> tuple[int, int, int, int]:
    x = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    y = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    w = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    h = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return x, y, w, h


def acquire_single_instance():
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return False
    return handle


def notify_running_instance() -> None:
    msg = user32.RegisterWindowMessageW(SHOW_NOW_MSG)
    if msg:
        user32.PostMessageW(0xFFFF, msg, 0, 0)  # HWND_BROADCAST


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

class Config:
    DEFAULTS = {
        "interval_minutes": 60,
        "snooze_minutes": 10,
        "allow_snooze": True,
        "sound": True,
        "steal_focus": True,
        "dim_opacity": 0.55,
        "glasses_date": "",
        "glasses_count": 0,
    }

    def __init__(self, values: dict):
        for key, default in self.DEFAULTS.items():
            setattr(self, key, values.get(key, default))
        self._normalize()

    @classmethod
    def load(cls) -> "Config":
        values = {}
        try:
            if CONFIG_PATH.exists():
                values = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if not isinstance(values, dict):
                    values = {}
        except Exception:
            log("config read failed: " + traceback.format_exc().strip())
        return cls(values)

    def _normalize(self) -> None:
        try:
            self.interval_minutes = max(1, min(720, float(self.interval_minutes)))
        except Exception:
            self.interval_minutes = 60.0
        try:
            self.snooze_minutes = max(1, min(120, float(self.snooze_minutes)))
        except Exception:
            self.snooze_minutes = 10.0
        try:
            self.dim_opacity = max(0.0, min(0.9, float(self.dim_opacity)))
        except Exception:
            self.dim_opacity = 0.55
        self.allow_snooze = bool(self.allow_snooze)
        self.sound = bool(self.sound)
        self.steal_focus = bool(self.steal_focus)
        try:
            self.glasses_count = max(0, int(self.glasses_count))
        except Exception:
            self.glasses_count = 0

    def save(self) -> None:
        try:
            APP_DIR.mkdir(parents=True, exist_ok=True)
            CONFIG_PATH.write_text(json.dumps(self.as_dict(), indent=2), encoding="utf-8")
        except Exception:
            log("config save failed: " + traceback.format_exc().strip())

    def as_dict(self) -> dict:
        return {key: getattr(self, key) for key in self.DEFAULTS}

    def glasses_today(self) -> int:
        return self.glasses_count if self.glasses_date == date.today().isoformat() else 0

    def register_glass(self) -> int:
        today = date.today().isoformat()
        if self.glasses_date != today:
            self.glasses_date = today
            self.glasses_count = 0
        self.glasses_count += 1
        return self.glasses_count


# --------------------------------------------------------------------------- #
# Sound
# --------------------------------------------------------------------------- #

@cache
def _water_chime() -> bytes:
    """Render a short C major arpeggio once, on the playback thread."""
    rate = 24_000
    samples = [0.0] * int(1.25 * rate)
    for start, frequency, gain in ((0, 523.25, 1.0), (0.16, 659.25, 0.9), (0.36, 783.99, 0.8)):
        offset = round(start * rate)
        for i in range(len(samples) - offset):
            t = i / rate
            # A brief upward pitch glide gives each note a water-drop attack.
            phase = math.tau * frequency * (t - 0.004 * (1 - math.exp(-t / 0.016)))
            envelope = (1 - math.exp(-t / 0.004)) * math.exp(-t / 0.13)
            tone = math.sin(phase) + 0.22 * math.exp(-t / 0.06) * math.sin(2.01 * phase)
            samples[offset + i] += gain * envelope * tone

    # Leave headroom for the overlapping notes and fade the last 10 ms to silence.
    for i in range(rate // 100):
        samples[-1 - i] *= i / (rate // 100)
    pcm = array("h", (round(sample * 18_000) for sample in samples))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())
    return buffer.getvalue()


def play_chime() -> None:
    try:
        winsound.PlaySound(_water_chime(), winsound.SND_MEMORY)
    except Exception:
        try:
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Tray icon (pure ctypes, own thread + message pump)
# --------------------------------------------------------------------------- #

WM_TRAY = 0x0400 + 20  # WM_USER + 20
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x01, 0x02, 0x04, 0x10
NIIF_INFO = 0x01
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IDI_APPLICATION = 32512
TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
MF_CHECKED = 0x0008
MF_GRAYED = 0x0001


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wt.HICON),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


def _setup_win32() -> None:
    """Explicit signatures: without these, ctypes truncates 64-bit handles."""
    u = user32
    u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wt.UINT]
    u.SetWindowPos.restype = wt.BOOL
    u.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetParent.argtypes = [wt.HWND]
    u.GetParent.restype = wt.HWND
    u.IsWindow.argtypes = [wt.HWND]
    u.IsWindow.restype = wt.BOOL
    u.IsWindowVisible.argtypes = [wt.HWND]
    u.IsWindowVisible.restype = wt.BOOL
    u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u.GetWindowRect.restype = wt.BOOL
    u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    u.GetCursorPos.restype = wt.BOOL
    u.MonitorFromPoint.argtypes = [POINT, wt.DWORD]
    u.MonitorFromPoint.restype = wt.HANDLE
    u.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(MONITORINFO)]
    u.GetMonitorInfoW.restype = wt.BOOL
    u.GetSystemMetrics.argtypes = [ctypes.c_int]
    u.GetSystemMetrics.restype = ctypes.c_int
    u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    u.SetProcessDpiAwarenessContext.restype = wt.BOOL
    u.GetForegroundWindow.restype = wt.HWND
    u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    u.GetWindowThreadProcessId.restype = wt.DWORD
    u.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
    u.AttachThreadInput.restype = wt.BOOL
    u.BringWindowToTop.argtypes = [wt.HWND]
    u.BringWindowToTop.restype = wt.BOOL
    u.SetForegroundWindow.argtypes = [wt.HWND]
    u.SetForegroundWindow.restype = wt.BOOL
    u.SetFocus.argtypes = [wt.HWND]
    u.SetFocus.restype = wt.HWND
    u.SetActiveWindow.argtypes = [wt.HWND]
    u.SetActiveWindow.restype = wt.HWND
    u.AllowSetForegroundWindow.argtypes = [wt.DWORD]
    u.AllowSetForegroundWindow.restype = wt.BOOL
    u.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
    u.RegisterWindowMessageW.restype = wt.UINT
    u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u.PostMessageW.restype = wt.BOOL
    u.DestroyWindow.argtypes = [wt.HWND]
    u.DestroyWindow.restype = wt.BOOL
    u.PostQuitMessage.argtypes = [ctypes.c_int]
    u.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    u.RegisterClassExW.restype = wt.ATOM
    u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
    u.CreateWindowExW.restype = wt.HWND
    u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u.DefWindowProcW.restype = ctypes.c_ssize_t
    u.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
    u.PeekMessageW.restype = wt.BOOL
    u.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    u.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    u.DispatchMessageW.restype = ctypes.c_ssize_t
    u.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
    u.LoadImageW.restype = wt.HANDLE
    u.LoadIconW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
    u.LoadIconW.restype = wt.HICON
    u.CreatePopupMenu.restype = wt.HMENU
    u.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
    u.AppendMenuW.restype = wt.BOOL
    u.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, wt.HWND, ctypes.c_void_p]
    u.TrackPopupMenu.restype = ctypes.c_int
    u.DestroyMenu.argtypes = [wt.HMENU]
    u.DestroyMenu.restype = wt.BOOL
    u.MessageBoxW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
    u.MessageBoxW.restype = ctypes.c_int

    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
    kernel32.CreateMutexW.restype = wt.HANDLE
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL
    kernel32.GetLastError.restype = wt.DWORD
    kernel32.GetCurrentThreadId.restype = wt.DWORD
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE

    shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wt.BOOL

    try:
        shcore = ctypes.windll.shcore
        shcore.GetDpiForMonitor.argtypes = [wt.HANDLE, ctypes.c_int,
                                            ctypes.POINTER(wt.UINT), ctypes.POINTER(wt.UINT)]
        shcore.GetDpiForMonitor.restype = ctypes.c_long
    except Exception:
        pass


_setup_win32()


class TrayIcon:
    """Notification-area icon with a right-click menu and balloon messages."""

    def __init__(self, commands: queue.Queue):
        self.commands = commands
        self.state = {"paused": False, "next_due": 0.0, "glasses": 0, "alert": False}
        self.hwnd = 0
        self._icon = None
        self._wndproc = WNDPROC(self._wnd_proc)
        self._class_name = f"GulpTray{os.getpid()}"
        self._started = threading.Event()
        self._stop = threading.Event()
        self._nid = None
        self._last_tip = ""
        self.thread = threading.Thread(target=self._run, name="tray", daemon=True)

    # -- public API ---------------------------------------------------------

    def start(self, timeout: float = 4.0) -> bool:
        self.thread.start()
        self._started.wait(timeout)
        return bool(self.hwnd)

    def update_state(self, **kwargs) -> None:
        self.state.update(kwargs)
        self._refresh_tip()

    def balloon(self, title: str, text: str) -> None:
        if not self.hwnd:
            return
        nid = self._base_nid()
        nid.uFlags = NIF_INFO
        nid.szInfo = text[:255]
        nid.szInfoTitle = title[:63]
        nid.dwInfoFlags = NIIF_INFO
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def stop(self) -> None:
        self._stop.set()
        if self.hwnd:
            user32.PostMessageW(self.hwnd, 0x0010, 0, 0)  # WM_CLOSE
        self.thread.join(timeout=2.0)

    # -- internals ----------------------------------------------------------

    def _base_nid(self) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        return nid

    def _load_icon(self):
        size = user32.GetSystemMetrics(SM_CXSMICON) or 16
        if ICON_PATH.exists():
            handle = user32.LoadImageW(None, str(ICON_PATH), IMAGE_ICON, size, size, LR_LOADFROMFILE)
            if handle:
                return handle
        return user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

    def _tip_text(self) -> str:
        state = self.state
        glasses = state.get("glasses", 0)
        suffix = f" - {glasses} glass{'es' if glasses != 1 else ''} today" if glasses else ""
        if state.get("alert"):
            return "Drink water now!"[:127]
        if state.get("paused"):
            return f"Reminders paused{suffix}"[:127]
        remaining = state.get("next_due", 0) - time.time()
        if remaining <= 0:
            return f"Reminder due{suffix}"[:127]
        return f"Next water in {fmt_remaining(remaining)}{suffix}"[:127]

    def _refresh_tip(self) -> None:
        if not self.hwnd:
            return
        tip = self._tip_text()
        if tip == self._last_tip:
            return
        self._last_tip = tip
        nid = self._base_nid()
        nid.uFlags = NIF_TIP
        nid.szTip = tip
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _run(self) -> None:
        try:
            self._create_window()
            self._add_icon()
            self._started.set()
            self._pump()
        except Exception:
            log("tray failed: " + traceback.format_exc().strip())
            self._started.set()
        finally:
            self._remove_icon()

    def _create_window(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = self._class_name
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            err = kernel32.GetLastError()
            if err not in (1410,):  # ERROR_CLASS_ALREADY_EXISTS
                raise OSError(f"RegisterClassExW failed: {err}")
        self.hwnd = user32.CreateWindowExW(
            0, self._class_name, APP_NAME, 0, 0, 0, 0, 0, None, None, hinst, None
        )
        if not self.hwnd:
            raise OSError(f"CreateWindowExW failed: {kernel32.GetLastError()}")

    def _add_icon(self) -> None:
        self._icon = self._load_icon()
        nid = self._base_nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._icon
        nid.szTip = self._tip_text()
        self._last_tip = nid.szTip
        self._nid = nid
        if shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            log("tray icon added")
        else:
            log("Shell_NotifyIcon NIM_ADD failed")

    def _remove_icon(self) -> None:
        if self.hwnd:
            nid = self._base_nid()
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))

    def _pump(self) -> None:
        msg = wt.MSG()
        while not self._stop.is_set():
            if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE
                if msg.message == 0x0012:  # WM_QUIT
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            else:
                self._refresh_tip()
                time.sleep(0.25)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                if event in (0x0202, 0x0205, 0x0400, 0x0401):  # LUP / RUP / NIN_SELECT / NIN_KEYSELECT
                    if event == 0x0205:
                        self._show_menu()
                    else:
                        self.commands.put("status")
                return 0
            if msg == self._show_now_msg():
                self.commands.put("remind_now")
                return 0
            if msg == 0x0010:  # WM_CLOSE
                self._remove_icon()
                user32.DestroyWindow(hwnd)
                return 0
            if msg == 0x0002:  # WM_DESTROY
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log("tray wndproc: " + traceback.format_exc().strip())
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_now_msg(self) -> int:
        if not hasattr(self, "_show_now"):
            self._show_now = user32.RegisterWindowMessageW(SHOW_NOW_MSG)
        return self._show_now

    def _show_menu(self) -> None:
        state = self.state
        pause_label = "Resume reminders" if state.get("paused") else "Pause reminders"

        items: list[tuple[int, str, str]] = []
        if state.get("alert"):
            items.append((1, "I have drunk", "drink"))
            if state.get("allow_snooze", True):
                items.append((2, f"Snooze {int(state.get('snooze', 10))} min", "snooze"))
        else:
            items.append((1, "Remind me now", "remind_now"))
        items.append((0, "", ""))
        items.append((3, pause_label, "toggle_pause"))
        items.append((4, "Settings...", "settings"))
        items.append((0, "", ""))
        items.append((5, f"{state.get('glasses', 0)} glass(es) today", "noop"))
        items.append((0, "", ""))
        startup_flag = MF_CHECKED if startup_enabled() else 0
        items.append((6, "Start with Windows", "toggle_startup", startup_flag))
        items.append((0, "", ""))
        items.append((7, "Quit", "quit"))

        menu = user32.CreatePopupMenu()
        ids: dict[int, str] = {}
        for item in items:
            if item[0] == 0:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                continue
            cmd_id, label, command = item[0], item[1], item[2]
            flags = MF_STRING | (item[3] if len(item) > 3 else 0)
            if command == "noop":
                flags |= MF_GRAYED
            user32.AppendMenuW(menu, flags, cmd_id, label)
            ids[cmd_id] = command

        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        choice = user32.TrackPopupMenu(
            menu, TPM_RETURNCMD | TPM_RIGHTBUTTON | 0x0080, pt.x, pt.y, 0, self.hwnd, None
        )
        user32.DestroyMenu(menu)
        user32.PostMessageW(self.hwnd, 0, 0, 0)

        if choice in ids:
            self.commands.put(ids[choice])


# --------------------------------------------------------------------------- #
# Reminder overlay
# --------------------------------------------------------------------------- #

CARD_W, CARD_H = 780, 520
KEY_COLOR = "#010203"  # punched out by -transparentcolor
DIM_COLOR = "#000000"

INK = "#161D30"
AQUA = "#00EBD4"
TEAL = "#08C4B8"
MINT = "#DDFBF5"
LILAC = "#E2E6FF"
GOLD = "#FFB400"
WHITE = "#FFFFFF"


def rounded_rect(canvas: tk.Canvas, x1, y1, x2, y2, r, **kwargs):
    r = min(r, (x2 - x1) / 2, (y2 - y1) / 2)
    pts: list[float] = []
    corners = (
        (x2 - r, y1 + r, -90),
        (x2 - r, y2 - r, 0),
        (x1 + r, y2 - r, 90),
        (x1 + r, y1 + r, 180),
    )
    for cx, cy, start in corners:
        for i in range(13):
            angle = math.radians(start + 90 * i / 12)
            pts.extend((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    return canvas.create_polygon(pts, **kwargs)


def draw_glass(canvas: tk.Canvas, stroke: int):
    """Illustration in the card's unscaled coordinates."""
    border = dict(outline=INK, width=stroke)
    canvas.create_oval(504, 92, 720, 308, fill=GOLD, **border)

    # The water follows the taper of the glass, with a wave across the top.
    glass = (536, 149, 689, 149, 666, 311, 559, 311)
    canvas.create_polygon(*(v + 8 for v in glass), fill=INK, **border)
    canvas.create_polygon(*glass, fill=WHITE)
    wave = [(x, 189 + 6 * math.sin((x - 605) / 20)) for x in range(542, 684, 3)]
    canvas.create_polygon(*wave, (666, 311), (559, 311), fill=AQUA)
    canvas.create_line(*wave, fill=INK, width=stroke)
    canvas.create_polygon(*glass, fill="", **border)
    rounded_rect(canvas, 530, 137, 695, 152, 6, fill=WHITE, **border)
    canvas.create_line(556, 176, 567, 253, fill=WHITE, width=stroke * 2, capstyle="round")
    canvas.create_line(569, 268, 570, 275, fill=WHITE, width=stroke * 2, capstyle="round")
    for x in (591, 634):
        canvas.create_oval(x - 5, 222, x + 5, 241, fill=INK, outline="")
    canvas.create_arc(598, 233, 627, 261, start=200, extent=140, style="arc", **border)

    # Splash above the rim and two four-point glints.
    for x, y, dx in ((579, 96, 11), (613, 80, 0), (647, 96, -11)):
        canvas.create_line(x, y, x + dx, 118, width=stroke * 3, fill=INK, capstyle="round")
        canvas.create_line(x, y, x + dx, 118, width=stroke * 1.5, fill=AQUA, capstyle="round")
    for x, y, r in ((514, 243, 22), (712, 128, 17)):
        d = r * 0.28
        canvas.create_polygon(
            x, y - r, x + d, y - d, x + r, y, x + d, y + d,
            x, y + r, x - d, y + d, x - r, y, x - d, y - d,
            fill=WHITE, **border,
        )


class ReminderOverlay:
    def __init__(self, app: "GulpApp"):
        self.app = app
        self.dim: tk.Toplevel | None = None
        self.card: tk.Toplevel | None = None
        self.hwnd = 0
        self._jobs: list[str] = []
        self._closed = False
        self._beeps = 1
        self._hover_items: dict[str, tuple] = {}
        self._previous_hwnd = 0

    # -- lifecycle ----------------------------------------------------------

    def show(self) -> None:
        cfg = self.app.cfg
        previous = user32.GetForegroundWindow()
        self._previous_hwnd = previous if (previous and user32.IsWindowVisible(previous)) else 0
        mon_x, mon_y, mon_w, mon_h, dpi = monitor_work_area_at_cursor()
        scale = dpi / 96.0
        scale = min(scale, mon_w * 0.92 / CARD_W, mon_h * 0.92 / CARD_H)
        scale = max(0.6, scale)
        w, h = int(CARD_W * scale), int(CARD_H * scale)
        cx = mon_x + mon_w // 2
        cy = mon_y + mon_h // 2

        self.dim = tk.Toplevel(self.app.root)
        self.dim.overrideredirect(True)
        self.dim.attributes("-topmost", True)
        try:
            self.dim.attributes("-alpha", cfg.dim_opacity)
        except Exception:
            pass
        self.dim.configure(bg=DIM_COLOR)
        vx, vy, vw, vh = virtual_screen()
        self.dim.geometry(f"{vw}x{vh}+{vx}+{vy}")
        self.dim.update_idletasks()
        make_click_through(self.dim)

        self.card = tk.Toplevel(self.app.root)
        self.card.overrideredirect(True)
        self.card.attributes("-topmost", True)
        self.card.configure(bg=KEY_COLOR)
        try:
            self.card.attributes("-transparentcolor", KEY_COLOR)
        except Exception:
            self.card.configure(bg=INK)
        self.card.geometry(f"{w}x{h}+{cx - w // 2}+{cy - h // 2}")
        self.card.update_idletasks()
        self.hwnd = native_hwnd(self.card)
        topmost(native_hwnd(self.dim))
        topmost(self.hwnd, activate=True)
        self.card.lift()
        self.card.protocol("WM_DELETE_WINDOW", lambda: None)
        self.card.bind("<Return>", lambda e: self._drink())
        self.card.bind("<KP_Enter>", lambda e: self._drink())
        self.card.bind("<space>", lambda e: self._drink())
        self.card.bind("<Key-s>", lambda e: self._snooze())
        self.card.bind("<Key-S>", lambda e: self._snooze())
        self.card.bind("<Escape>", lambda e: "break")

        self._draw(w, h, scale)
        rect = wt.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(rect))
        log(
            f"overlay at ({rect.left},{rect.top}) {rect.right - rect.left}x{rect.bottom - rect.top} "
            f"monitor=({mon_x},{mon_y},{mon_w},{mon_h}) dpi={dpi} scale={scale:.2f}"
        )
        if cfg.steal_focus:
            self.card.focus_force()
            for delay in (60, 700, 2200):
                self._later(delay, self._grab_front)
        self._keep_on_top()
        self._schedule_beep()

        log("reminder shown")

    def dismiss(self, drunk: bool) -> None:
        if self._closed:
            return
        self._closed = True
        for job in self._jobs:
            try:
                self.card.after_cancel(job)
            except Exception:
                pass
        self._jobs.clear()
        for win in (self.card, self.dim):
            try:
                if win is not None and win.winfo_exists():
                    win.destroy()
            except Exception:
                pass
        self.card = self.dim = None
        tray_hwnd = self.app.tray.hwnd if self.app.tray else 0
        if (
            self._previous_hwnd
            and self._previous_hwnd != tray_hwnd
            and user32.IsWindow(self._previous_hwnd)
            and user32.IsWindowVisible(self._previous_hwnd)
        ):
            force_foreground(self._previous_hwnd)
        self.app.on_reminder_closed(drunk)

    # -- drawing ------------------------------------------------------------

    def _draw(self, w: int, h: int, scale: float) -> None:
        family = self.app.font_family
        canvas = tk.Canvas(self.card, width=w, height=h, bg=KEY_COLOR, highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        self._hit: dict[str, tuple[float, float, float, float]] = {}

        # Scale the geometry together at the end. Tk keeps font and stroke sizes in pixels.
        stroke = round(4 * scale)
        fine = round(3 * scale)
        border = dict(outline=INK, width=stroke)
        display = "Arial Black" if "Arial Black" in tkfont.families(canvas) else family

        def text(x, y, value, size, face=family, anchor="center", tags=()):
            return canvas.create_text(
                x, y, text=value, fill=INK, anchor=anchor, tags=tags,
                font=(face, -round(size * scale), "bold"),
            )

        # Window frame, title bar and clock.
        rounded_rect(canvas, 11, 11, 778, 518, 18, fill=INK)
        rounded_rect(canvas, 3, 3, 769, 509, 18, fill=MINT)
        rounded_rect(canvas, 3, 3, 769, 100, 18, fill=AQUA)
        for x, color in zip((35, 60, 85), (GOLD, WHITE, TEAL)):
            canvas.create_oval(x - 7, 23, x + 7, 37, fill=color, outline=INK, width=fine)
        text(110, 30, "TIME TO HYDRATE", 17, display, "w")
        canvas.create_oval(620, 19, 642, 41, outline=INK, width=fine)
        canvas.create_line(631, 23, 631, 30, 636, 33, fill=INK, width=fine)
        text(653, 29, fmt_clock(time.time()), 18, anchor="w")

        # Split the reminder and illustration across two blocks of colour.
        canvas.create_rectangle(3, 57, 453, 360, fill=TEAL, **border)
        canvas.create_rectangle(453, 57, 769, 360, fill=LILAC, outline="")
        for x in range(485, 769, 32):
            canvas.create_line(x, 57, x, 360, fill="#B9C4EF", width=scale)
        for y in range(88, 360, 32):
            canvas.create_line(453, y, 769, y, fill="#B9C4EF", width=scale)
        canvas.create_rectangle(453, 57, 769, 360, outline=INK, width=stroke)
        draw_glass(canvas, stroke)
        rounded_rect(canvas, 3, 3, 769, 509, 18, fill="", **border)

        text(33, 137, "DRINK", 94, display, "w")
        text(40, 222, "WATER", 94, display, "w")
        glasses = self.app.cfg.glasses_today()
        glass_word = "glass" if glasses == 1 else "glasses"
        canvas.create_polygon(41, 296, 63, 296, 60, 320, 44, 320, fill=WHITE, outline=INK, width=fine)
        canvas.create_line(43, 305, 61, 305, fill=INK, width=fine)
        text(77, 307, f"{glasses} {glass_word} today", 21, anchor="w")
        for x in range(336, 402, 16):
            canvas.create_line(x, 320, x + 16, 296, fill=INK, width=stroke)

        snooze = self.app.cfg.allow_snooze

        def button(name, left, right, label, key, color, hover):
            tags = (name,)
            rounded_rect(canvas, left + 5, 390, right + 5, 459, 9, fill=INK)
            btn = rounded_rect(canvas, left, 385, right, 454, 9, fill=color, tags=tags, **border)
            primary = name == "drink"
            key_width = 65 if primary else 32
            key_x = right - 21 - key_width
            label_x = (left + (key_x if snooze else right)) / 2
            text(label_x, 418, label, 23 if primary else 18,
                 display if primary else family, tags=tags)
            rounded_rect(canvas, key_x, 404, right - 21, 435, 5,
                         fill=WHITE, outline=INK, width=fine, tags=tags)
            text(key_x + key_width / 2, 419, key, 15, tags=tags)
            self._hover_items[name] = (canvas, btn, color, hover)
            self._hit[name] = (left * scale, 385 * scale, right * scale, 454 * scale)
            canvas.tag_bind(name, "<Enter>", lambda e: self._set_hover(name, True))
            canvas.tag_bind(name, "<Leave>", lambda e: self._set_hover(name, False))

        button("drink", 35, 423 if snooze else 732, "I HAVE DRUNK", "Enter", GOLD, "#FFD34D")
        if snooze:
            minutes = int(self.app.cfg.snooze_minutes)
            unit = "minute" if minutes == 1 else "minutes"
            button("snooze", 446, 732, f"Snooze {minutes} {unit}", "S", LILAC, WHITE)
        text(386, 483, "This reminder stays on top until you confirm.", 15)

        canvas.scale("all", 0, 0, scale, scale)
        canvas.bind("<Button-1>", self._on_canvas_click)

    def _on_canvas_click(self, event) -> None:
        """Include the rounded corners in each button's hit area."""
        for name, (x1, y1, x2, y2) in getattr(self, "_hit", {}).items():
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                if name == "drink":
                    self._drink()
                else:
                    self._snooze()
                return

    def _set_hover(self, name: str, active: bool) -> None:
        entry = self._hover_items.get(name)
        if not entry:
            return
        canvas, item, normal, hover = entry
        canvas.itemconfigure(item, fill=hover if active else normal)
        canvas.configure(cursor="hand2" if active else "")

    # -- actions ------------------------------------------------------------

    def _drink(self) -> None:
        self.dismiss(True)

    def _snooze(self) -> None:
        if self.app.cfg.allow_snooze:
            self.dismiss(False)

    # -- timers -------------------------------------------------------------

    def _later(self, delay_ms: int, func) -> None:
        pending: list[str] = []

        def run() -> None:
            if pending and pending[0] in self._jobs:
                self._jobs.remove(pending[0])
            func()

        pending.append(self.card.after(delay_ms, run))
        self._jobs.append(pending[0])

    def _keep_on_top(self) -> None:
        if self._closed or not self.card:
            return
        try:
            if self.dim and self.dim.winfo_exists():
                topmost(native_hwnd(self.dim))
            if self.card.winfo_exists():
                topmost(self.hwnd)
                self.card.lift()
        except Exception:
            pass
        self._later(500, self._keep_on_top)

    def _grab_front(self) -> None:
        if self._closed or not self.card:
            return
        try:
            topmost(self.hwnd, activate=True)
            if self.app.cfg.steal_focus:
                force_foreground(self.hwnd)
                self.card.focus_force()
        except Exception:
            pass

    def _schedule_beep(self) -> None:
        if not self.app.cfg.sound:
            return
        if self._beeps >= 3:
            return
        self._beeps += 1
        self._later(180_000, self._rebeep)

    def _rebeep(self) -> None:
        if self._closed:
            return
        threading.Thread(target=play_chime, daemon=True).start()
        self._schedule_beep()


# --------------------------------------------------------------------------- #
# Application
# --------------------------------------------------------------------------- #

class GulpApp:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.cfg = Config.load()
        if args.every:
            self.cfg.interval_minutes = float(args.every)

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_NAME)
        self.root.report_callback_exception = (
            lambda exc, val, tb: log("tk error: " + "".join(traceback.format_exception(exc, val, tb)))
        )
        try:
            self.root.iconbitmap(default=str(ICON_PATH))
        except Exception:
            pass
        families = set(tkfont.families(self.root))
        self.font_family = next(
            (f for f in ("Segoe UI Variable Display", "Segoe UI", "Tahoma") if f in families), "Segoe UI"
        )

        self.overlay: ReminderOverlay | None = None
        self.settings_win: tk.Toplevel | None = None
        self.paused = False
        self.paused_remaining = 0.0
        self.next_due = time.time() + self.cfg.interval_minutes * 60
        self.commands: queue.Queue = queue.Queue()

        self.tray: TrayIcon | None = None
        if not args.no_tray:
            self.tray = TrayIcon(self.commands)
            if not self.tray.start():
                log("tray icon unavailable; continuing without it")
                self.tray = None

        self._sync_tray()
        self.root.after(120, self._poll_commands)
        self.root.after(200, self._tick)
        log(f"started (interval={self.cfg.interval_minutes} min, frozen={is_frozen()})")
        if self.tray and not (APP_DIR / ".welcomed").exists():
            self.root.after(900, self._welcome)

    # -- main loop ----------------------------------------------------------

    def run(self) -> None:
        if self.args.demo:
            self.root.after(1200, self.show_reminder)
        self.root.mainloop()

    def _welcome(self) -> None:
        try:
            (APP_DIR / ".welcomed").write_text("", encoding="utf-8")
        except Exception:
            pass
        if self.tray:
            self.tray.balloon(
                APP_NAME,
                "Running in the system tray. Right-click the droplet to change settings or quit. "
                "Tip: pin the icon so you always see it.",
            )

    def _tick(self) -> None:
        now = time.time()
        if not self.paused and self.overlay is None and now >= self.next_due:
            self.show_reminder()
        if int(now) % 15 == 0:
            self._sync_tray()
        self.root.after(500, self._tick)

    def _poll_commands(self) -> None:
        while True:
            try:
                command = self.commands.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle_command(command)
            except Exception:
                log(f"command {command} failed: " + traceback.format_exc().strip())
        self.root.after(120, self._poll_commands)

    def _handle_command(self, command: str) -> None:
        if command == "remind_now":
            if self.overlay is None:
                self.show_reminder()
        elif command == "drink":
            if self.overlay:
                self.overlay.dismiss(True)
        elif command == "snooze":
            if self.overlay:
                self.overlay.dismiss(False)
        elif command == "toggle_pause":
            self.toggle_pause()
        elif command == "settings":
            self.open_settings()
        elif command == "toggle_startup":
            self.toggle_startup()
        elif command == "status":
            self._show_status()
        elif command == "quit":
            self.quit()

    # -- reminders ----------------------------------------------------------

    def show_reminder(self) -> None:
        if self.overlay is not None:
            return
        overlay = ReminderOverlay(self)
        try:
            overlay.show()
        except Exception:
            log("reminder overlay failed: " + traceback.format_exc().strip())
            self.overlay = None
            return
        self.overlay = overlay
        self._sync_tray()
        if self.cfg.sound:
            threading.Thread(target=play_chime, daemon=True).start()

    def on_reminder_closed(self, drunk: bool) -> None:
        self.overlay = None
        now = time.time()
        if drunk:
            self.cfg.register_glass()
            self.next_due = now + self.cfg.interval_minutes * 60
        else:
            self.next_due = now + self.cfg.snooze_minutes * 60
        self.cfg.save()
        self._sync_tray()
        log(f"reminder closed (drunk={drunk}, next={fmt_clock(self.next_due)})")

    def toggle_pause(self) -> None:
        if not self.paused:
            self.paused_remaining = max(60.0, self.next_due - time.time())
            self.paused = True
        else:
            self.paused = False
            self.next_due = time.time() + max(60.0, self.paused_remaining)
        self._sync_tray()

    def _sync_tray(self) -> None:
        if not self.tray:
            return
        self.tray.update_state(
            paused=self.paused,
            next_due=self.next_due,
            glasses=self.cfg.glasses_today(),
            alert=self.overlay is not None,
            allow_snooze=self.cfg.allow_snooze,
            snooze=int(self.cfg.snooze_minutes),
        )

    def _show_status(self) -> None:
        if self.tray is None:
            return
        if self.paused:
            text = f"Reminders are paused - {self.cfg.glasses_today()} glass(es) today."
        elif self.overlay:
            text = "Waiting for you to confirm. Click 'I have drunk'."
        else:
            text = (
                f"Next reminder at {fmt_clock(self.next_due)} "
                f"(in {fmt_remaining(self.next_due - time.time())}) - "
                f"{self.cfg.glasses_today()} glass(es) today."
            )
        self.tray.balloon(APP_NAME, text)

    # -- tray actions -------------------------------------------------------

    def toggle_startup(self) -> None:
        try:
            set_startup(not startup_enabled())
            message = (
                "Gulp will now start with Windows."
                if startup_enabled()
                else "Gulp will no longer start with Windows."
            )
            if self.tray:
                self.tray.balloon(APP_NAME, message)
        except Exception:
            log("toggle_startup failed: " + traceback.format_exc().strip())
            if self.tray:
                self.tray.balloon(APP_NAME, "Could not update the startup shortcut. See the log file.")

    # -- settings -----------------------------------------------------------

    def open_settings(self) -> None:
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return

        try:
            dpi_scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        except Exception:
            dpi_scale = 1.0
        pad = int(18 * dpi_scale)

        win = tk.Toplevel(self.root)
        self.settings_win = win
        win.title(f"{APP_NAME} - Settings")
        win.resizable(False, False)
        try:
            win.iconbitmap(default=str(ICON_PATH))
        except Exception:
            pass
        win.configure(padx=pad, pady=pad)
        self._center_window(win, int(470 * dpi_scale), int(400 * dpi_scale))

        style = ttk.Style(win)
        if "vista" in style.theme_names():
            style.theme_use("vista")

        ttk.Label(win, text="Reminders", font=(self.font_family, 12, "bold")).pack(anchor="w")

        interval = tk.StringVar(value=str(int(self.cfg.interval_minutes)))
        snooze = tk.StringVar(value=str(int(self.cfg.snooze_minutes)))
        sound = tk.BooleanVar(value=self.cfg.sound)
        allow_snooze = tk.BooleanVar(value=self.cfg.allow_snooze)
        steal = tk.BooleanVar(value=self.cfg.steal_focus)
        startup = tk.BooleanVar(value=startup_enabled())

        form = ttk.Frame(win)
        form.pack(fill="x", pady=(int(10 * dpi_scale), int(6 * dpi_scale)))
        form.columnconfigure(3, weight=1)

        def form_row(row: int, label: str, var: tk.StringVar, lo: int, hi: int, inc: int):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=int(7 * dpi_scale))
            ttk.Spinbox(form, from_=lo, to=hi, increment=inc, width=6, textvariable=var).grid(
                row=row, column=1, sticky="w", padx=(int(14 * dpi_scale), int(6 * dpi_scale))
            )
            ttk.Label(form, text="minutes").grid(row=row, column=2, sticky="w")

        form_row(0, "Remind me every", interval, 1, 720, 5)
        form_row(1, "Snooze duration", snooze, 1, 120, 5)

        opts = ttk.Frame(win)
        opts.pack(fill="x", pady=(int(8 * dpi_scale), 0))
        ttk.Checkbutton(opts, text="Play a sound with each reminder", variable=sound).pack(anchor="w", pady=int(3 * dpi_scale))
        ttk.Checkbutton(opts, text="Allow snoozing", variable=allow_snooze).pack(anchor="w", pady=int(3 * dpi_scale))
        ttk.Checkbutton(opts, text="Take over the screen (needed over fullscreen apps)",
                        variable=steal).pack(anchor="w", pady=int(3 * dpi_scale))
        ttk.Checkbutton(opts, text="Start with Windows", variable=startup).pack(anchor="w", pady=int(3 * dpi_scale))

        ttk.Separator(win).pack(fill="x", pady=int(14 * dpi_scale))
        ttk.Label(
            win,
            text=("The reminder is a topmost window, so Focus Assist and maximized\n"
                  "apps cannot hide it. It stays until you press \"I have drunk\"."),
            foreground="#555555",
            justify="left",
        ).pack(anchor="w")

        buttons = ttk.Frame(win)
        buttons.pack(fill="x", side="bottom")

        def save():
            try:
                new_interval = max(1, min(720, float(interval.get())))
            except ValueError:
                new_interval = self.cfg.interval_minutes
            try:
                new_snooze = max(1, min(120, float(snooze.get())))
            except ValueError:
                new_snooze = self.cfg.snooze_minutes
            self.cfg.interval_minutes = new_interval
            self.cfg.snooze_minutes = new_snooze
            self.cfg.sound = bool(sound.get())
            self.cfg.allow_snooze = bool(allow_snooze.get())
            self.cfg.steal_focus = bool(steal.get())
            self.cfg.save()
            try:
                if bool(startup.get()) != startup_enabled():
                    set_startup(bool(startup.get()))
            except Exception:
                log("startup change failed: " + traceback.format_exc().strip())
            if not self.paused:
                self.next_due = time.time() + new_interval * 60
            self._sync_tray()
            win.destroy()

        ttk.Button(buttons, text="Test reminder", command=self.show_reminder).pack(side="left")
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(buttons, text="Save", command=save).pack(side="right", padx=(0, int(8 * dpi_scale)))

        win.lift()
        win.deiconify()
        win.attributes("-topmost", True)
        win.focus_force()
        win.protocol("WM_DELETE_WINDOW", win.destroy)

    def _center_window(self, win: tk.Toplevel, w: int, h: int) -> None:
        x, y, mw, mh, _ = monitor_work_area_at_cursor()
        win.geometry(f"{w}x{h}+{x + (mw - w) // 2}+{y + max(20, (mh - h) // 3)}")

    # -- shutdown -----------------------------------------------------------

    def quit(self) -> None:
        log("quitting")
        try:
            if self.tray:
                self.tray.stop()
        except Exception:
            pass
        self.cfg.save()
        try:
            self.root.destroy()
        except Exception:
            pass


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Hourly water reminders for Windows 11")
    parser.add_argument("--every", type=float, default=None, metavar="MINUTES", help="override the reminder interval")
    parser.add_argument("--demo", action="store_true", help="show a reminder immediately (for testing)")
    parser.add_argument("--no-tray", action="store_true", help="run without a tray icon (testing only)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    enable_dpi_awareness()
    args = parse_args(sys.argv[1:] if argv is None else argv)

    mutex = acquire_single_instance()
    if mutex is False:
        notify_running_instance()
        return 0

    try:
        app = GulpApp(args)
    except Exception:
        log("startup failed:\n" + traceback.format_exc())
        try:
            ctypes.windll.user32.MessageBoxW(
                None,
                "Gulp could not start.\n\n" + traceback.format_exc(limit=3),
                APP_NAME,
                0x10,
            )
        except Exception:
            pass
        return 1

    try:
        app.run()
    except KeyboardInterrupt:
        app.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
