"""Drive a game running in the Google Play Games for PC app.

Google Play Games doesn't expose ADB, so this backend works at the Windows level:

* **Find the window** by title (the game window is titled after the game,
  for example "Clash of Clans").
* **Capture the screen** by copying the window's client area (the game
  picture, without the title bar) from the desktop with GDI BitBlt. The window
  has to be visible on screen, not minimised or covered.
* **Click** with SendInput: move the cursor to the point, press, release. Input
  only reaches the foreground window, so the window gets brought to the front
  first, and the real mouse cursor moves while the bot runs.

Coordinates are in client-area pixels. `resolution()` returns the client size,
and `Coords` scales the 1600x900 layout to it, so the window should stay 16:9.
`fit_client()` can resize the window to an exact client size such as 1600x900.

Everything here uses plain ctypes, so there's nothing extra to install. Timing
is fixed, and nothing is randomised.
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

import numpy as np

if sys.platform != "win32":  # importable elsewhere for tests; unusable at runtime
    raise ImportError("cocbot.window only works on Windows")

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

# Physical pixels everywhere, regardless of Windows display scaling (125%, 150%...).
try:
    ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # per-monitor aware
except (OSError, AttributeError):
    user32.SetProcessDPIAware()

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x8000, 0x4000
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
SRCCOPY, CAPTUREBLT, DIB_RGB_COLORS = 0x00CC0020, 0x40000000, 0
SW_RESTORE, SWP_NOMOVE, SWP_NOZORDER = 9, 0x0002, 0x0004
GWL_STYLE, GWL_EXSTYLE = -16, -20


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        # the union must be as large as its biggest member (KEYBDINPUT/HARDWAREINPUT are smaller)
        _fields_ = [("mi", MOUSEINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


# -- Win32 signatures ----------------------------------------------------------------
# ctypes assumes every argument and return value is a 32-bit C int unless told
# otherwise. On 64-bit Windows, handles (HWND, HDC, HBITMAP) and pointers are
# 64 bits, so without these declarations they get truncated or overflow.
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
LP = ctypes.c_void_p


def _sig(dll, name, restype, *argtypes):
    f = getattr(dll, name)
    f.restype = restype
    f.argtypes = list(argtypes)


H, BOOL, INT, UINT = wintypes.HANDLE, wintypes.BOOL, ctypes.c_int, wintypes.UINT
_sig(user32, "EnumWindows", BOOL, WNDENUMPROC, wintypes.LPARAM)
_sig(user32, "IsWindowVisible", BOOL, wintypes.HWND)
_sig(user32, "IsWindow", BOOL, wintypes.HWND)
_sig(user32, "IsIconic", BOOL, wintypes.HWND)
_sig(user32, "GetWindowTextLengthW", INT, wintypes.HWND)
_sig(user32, "GetWindowTextW", INT, wintypes.HWND, wintypes.LPWSTR, INT)
_sig(user32, "ShowWindow", BOOL, wintypes.HWND, INT)
_sig(user32, "GetForegroundWindow", wintypes.HWND)
_sig(user32, "SetForegroundWindow", BOOL, wintypes.HWND)
_sig(user32, "GetClientRect", BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_sig(user32, "ClientToScreen", BOOL, wintypes.HWND, ctypes.POINTER(wintypes.POINT))
_sig(user32, "GetWindowLongW", wintypes.LONG, wintypes.HWND, INT)
_sig(user32, "AdjustWindowRectEx", BOOL, ctypes.POINTER(wintypes.RECT), wintypes.DWORD, BOOL,
     wintypes.DWORD)
_sig(user32, "SetWindowPos", BOOL, wintypes.HWND, wintypes.HWND, INT, INT, INT, INT, UINT)
_sig(user32, "GetDC", wintypes.HDC, wintypes.HWND)
_sig(user32, "ReleaseDC", INT, wintypes.HWND, wintypes.HDC)
_sig(user32, "SendInput", UINT, UINT, ctypes.POINTER(INPUT), INT)
_sig(user32, "GetCursorPos", BOOL, ctypes.POINTER(wintypes.POINT))
_sig(user32, "GetSystemMetrics", INT, INT)
_sig(gdi32, "CreateCompatibleDC", wintypes.HDC, wintypes.HDC)
_sig(gdi32, "CreateCompatibleBitmap", wintypes.HBITMAP, wintypes.HDC, INT, INT)
_sig(gdi32, "SelectObject", wintypes.HGDIOBJ, wintypes.HDC, wintypes.HGDIOBJ)
_sig(gdi32, "BitBlt", BOOL, wintypes.HDC, INT, INT, INT, INT, wintypes.HDC, INT, INT,
     wintypes.DWORD)
_sig(gdi32, "GetDIBits", INT, wintypes.HDC, wintypes.HBITMAP, UINT, UINT, LP,
     ctypes.POINTER(BITMAPINFOHEADER), UINT)
_sig(gdi32, "DeleteObject", BOOL, wintypes.HGDIOBJ)
_sig(gdi32, "DeleteDC", BOOL, wintypes.HDC)


class WindowError(RuntimeError):
    pass


class UserInterrupt(WindowError):
    pass


def find_window(title: str) -> int:
    """Return the handle of the first visible top-level window whose title contains `title`."""
    found: list[int] = []
    want = title.lower()

    @WNDENUMPROC
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if want in buf.value.lower():
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(cb, 0)
    if not found:
        raise WindowError(f"No window titled '{title}'. Start the game in Google Play Games "
                          "first, or fix window.title in config.yaml.")
    return found[0]


class WindowDevice:
    """Same interface as SimDevice: connect, resolution, screenshot, tap, tap_many, swipe."""

    def __init__(self, title: str = "Clash of Clans", action_delay: float = 0.4,
                 client_size: tuple[int, int] | None = (1600, 900)):
        self.title = title
        self.action_delay = action_delay
        self.client_size = tuple(client_size) if client_size else None
        self.hwnd: int | None = None
        self._last_cursor: tuple[int, int] | None = None

    # -- window ----------------------------------------------------------------------
    def connect(self) -> None:
        self.hwnd = find_window(self.title)
        if user32.IsIconic(self.hwnd):
            user32.ShowWindow(self.hwnd, SW_RESTORE)
            time.sleep(0.5)
        if self.client_size and self.resolution() != self.client_size:
            self.fit_client(*self.client_size)
        self.focus()

    def _hwnd(self) -> int:
        if self.hwnd is None or not user32.IsWindow(self.hwnd):
            self.connect()
        return self.hwnd

    def focus(self) -> None:
        hwnd = self._hwnd()
        if user32.GetForegroundWindow() != hwnd:
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.2)

    def client_rect(self) -> tuple[int, int, int, int]:
        """Client area as (left, top, width, height) in screen pixels."""
        hwnd = self._hwnd()
        r = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(r))
        pt = wintypes.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        return pt.x, pt.y, r.right - r.left, r.bottom - r.top

    def resolution(self) -> tuple[int, int]:
        _, _, w, h = self.client_rect()
        if w <= 0 or h <= 0:
            raise WindowError("Game window has no size (is it minimised?)")
        return w, h

    def fit_client(self, w: int, h: int) -> None:
        """Resize the window so its client area is exactly w x h."""
        hwnd = self._hwnd()
        r = wintypes.RECT(0, 0, w, h)
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.AdjustWindowRectEx(ctypes.byref(r), style, False, exstyle)
        user32.SetWindowPos(hwnd, 0, 0, 0, r.right - r.left, r.bottom - r.top,
                            SWP_NOMOVE | SWP_NOZORDER)
        time.sleep(1.0)  # let the game re-layout

    # -- screen ----------------------------------------------------------------------
    def screenshot(self) -> np.ndarray:
        """Copy the client area from the screen into a BGR numpy array."""
        x, y, w, h = self.client_rect()
        if w <= 0 or h <= 0:
            raise WindowError("Game window has no size (is it minimised?)")
        src = user32.GetDC(0)  # whole desktop: works for GPU-rendered windows
        mem = gdi32.CreateCompatibleDC(src)
        bmp = gdi32.CreateCompatibleBitmap(src, w, h)
        old = gdi32.SelectObject(mem, bmp)
        try:
            if not gdi32.BitBlt(mem, 0, 0, w, h, src, x, y, SRCCOPY | CAPTUREBLT):
                raise WindowError("Screen capture failed")
            bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0,
                                   0, 0, 0, 0, 0)  # negative height = top-down rows
            buf = np.empty((h, w, 4), np.uint8)
            lines = gdi32.GetDIBits(mem, bmp, 0, h, buf.ctypes.data_as(LP), ctypes.byref(bmi),
                                    DIB_RGB_COLORS)
            if lines != h:
                raise WindowError("Screen capture failed (GetDIBits)")
        finally:
            gdi32.SelectObject(mem, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(0, src)
        return np.ascontiguousarray(buf[:, :, :3])  # BGRA -> BGR

    # -- input -------------------------------------------------------------------------
    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        left, top, w, h = self.client_rect()
        return client_to_screen(x, y, left, top, w, h)

    def _send(self, flags: int, sx: int, sy: int) -> None:
        nx, ny = to_absolute(sx, sy, *virtual_screen())
        inp = INPUT(type=INPUT_MOUSE)
        inp.mi = MOUSEINPUT(nx, ny, 0, flags | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                            0, None)
        if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
            raise WindowError(f"SendInput failed (error {ctypes.get_last_error()}). "
                              "If the game runs as admin, run the bot as admin too.")

    def reset_failsafe(self) -> None:
        self._last_cursor = None

    def _check_user_mouse(self) -> None:
        """Failsafe: if you move the mouse while the bot runs, stop.

        The bot moves the real cursor, which makes the Stop button hard to
        reach. Moving the mouse yourself is the emergency brake.
        """
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        last = self._last_cursor
        if last is not None and (abs(pt.x - last[0]) > 30 or abs(pt.y - last[1]) > 30):
            self._last_cursor = None
            raise UserInterrupt("Mouse moved by hand, so the bot stopped. Press Start to resume.")

    def _click(self, x: float, y: float) -> None:
        self._check_user_mouse()
        sx, sy = self.to_screen(x, y)
        self._send(MOUSEEVENTF_MOVE, sx, sy)
        time.sleep(0.02)
        self._send(MOUSEEVENTF_LEFTDOWN, sx, sy)
        time.sleep(0.04)
        self._send(MOUSEEVENTF_LEFTUP, sx, sy)
        self._last_cursor = (sx, sy)

    def tap(self, x: int, y: int, wait: float | None = None) -> None:
        self.focus()
        self._click(x, y)
        time.sleep(self.action_delay if wait is None else wait)

    def tap_many(self, x: int, y: int, count: int, gap: float = 0.08) -> None:
        self.focus()
        for _ in range(count):
            self._click(x, y)
            time.sleep(gap)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 400,
              wait: float | None = None) -> None:
        """Press, drag in a straight line with evenly spaced steps, release."""
        self.focus()
        self._check_user_mouse()
        steps = max(5, ms // 20)
        a, b = self.to_screen(x1, y1), self.to_screen(x2, y2)
        self._send(MOUSEEVENTF_MOVE, *a)
        self._send(MOUSEEVENTF_LEFTDOWN, *a)
        for i in range(1, steps + 1):
            t = i / steps
            self._send(MOUSEEVENTF_MOVE, round(a[0] + (b[0] - a[0]) * t),
                       round(a[1] + (b[1] - a[1]) * t))
            time.sleep(ms / 1000 / steps)
        self._send(MOUSEEVENTF_LEFTUP, *b)
        self._last_cursor = b
        time.sleep(self.action_delay if wait is None else wait)


def virtual_screen() -> tuple[int, int, int, int]:
    return (user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))


# Pure helpers live in winmath.py so they can be unit tested on any OS.
from .winmath import client_to_screen, to_absolute  # noqa: E402
