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

Google Play Games draws its own title bar and left sidebar *inside* the client
area, so the bot measures them (`winmath.detect_insets`) and works only with
the game picture inside. Coordinates are game-picture pixels; `resolution()`
returns its size. Screenshots are scaled to `game_size` (1600x900) and clicks
scaled back, so the window can be any size. The window is left at the size
it is, unless `resize_window: true`.

Play Games fixes the game's shape (aspect ratio) when the game starts, from
the main display: 16:9 on a 16:9 monitor, 3:2 on a 3:2 laptop screen, and
resizing the window afterwards only adds black bars. The bot's coordinates
and templates are for a 16:9 game, so it says so when the game isn't 16:9.

Everything here uses plain ctypes, so there's nothing extra to install. Timing
is fixed, and nothing is randomised.
"""
from __future__ import annotations

import ctypes
import json
import logging
import sys
import time
from ctypes import wintypes
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)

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
MOUSEEVENTF_WHEEL, WHEEL_DELTA = 0x0800, 120
VK_CONTROL, KEYEVENTF_KEYUP = 0x11, 0x0002
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
SRCCOPY, CAPTUREBLT, DIB_RGB_COLORS = 0x00CC0020, 0x40000000, 0
SW_RESTORE, SWP_NOMOVE, SWP_NOZORDER = 9, 0x0002, 0x0004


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


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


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
_sig(user32, "IsZoomed", BOOL, wintypes.HWND)
_sig(user32, "GetWindowTextLengthW", INT, wintypes.HWND)
_sig(user32, "GetWindowTextW", INT, wintypes.HWND, wintypes.LPWSTR, INT)
_sig(user32, "ShowWindow", BOOL, wintypes.HWND, INT)
_sig(user32, "GetForegroundWindow", wintypes.HWND)
_sig(user32, "SetForegroundWindow", BOOL, wintypes.HWND)
_sig(user32, "GetWindowRect", BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_sig(user32, "GetClientRect", BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_sig(user32, "ClientToScreen", BOOL, wintypes.HWND, ctypes.POINTER(wintypes.POINT))
_sig(user32, "SetWindowPos", BOOL, wintypes.HWND, wintypes.HWND, INT, INT, INT, INT, UINT)
_sig(user32, "MonitorFromWindow", H, wintypes.HWND, wintypes.DWORD)
_sig(user32, "GetMonitorInfoW", BOOL, H, ctypes.POINTER(MONITORINFO))
_sig(user32, "GetDC", wintypes.HDC, wintypes.HWND)
_sig(user32, "ReleaseDC", INT, wintypes.HWND, wintypes.HDC)
_sig(user32, "SendInput", UINT, UINT, ctypes.POINTER(INPUT), INT)
_sig(user32, "GetCursorPos", BOOL, ctypes.POINTER(wintypes.POINT))
_sig(user32, "GetSystemMetrics", INT, INT)
_sig(user32, "WindowFromPoint", wintypes.HWND, wintypes.POINT)
_sig(user32, "GetAncestor", wintypes.HWND, wintypes.HWND, UINT)
_sig(user32, "keybd_event", None, wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t)
_sig(gdi32, "CreateCompatibleDC", wintypes.HDC, wintypes.HDC)
_sig(gdi32, "CreateCompatibleBitmap", wintypes.HBITMAP, wintypes.HDC, INT, INT)
_sig(gdi32, "SelectObject", wintypes.HGDIOBJ, wintypes.HDC, wintypes.HGDIOBJ)
_sig(gdi32, "BitBlt", BOOL, wintypes.HDC, INT, INT, INT, INT, wintypes.HDC, INT, INT,
     wintypes.DWORD)
_sig(gdi32, "GetDIBits", INT, wintypes.HDC, wintypes.HBITMAP, UINT, UINT, LP,
     ctypes.POINTER(BITMAPINFOHEADER), UINT)
_sig(gdi32, "DeleteObject", BOOL, wintypes.HGDIOBJ)
_sig(gdi32, "DeleteDC", BOOL, wintypes.HDC)


NOT_16_9 = (
    "The game picture is %dx%d (%s), not 16:9, and the bot only works with a 16:9 game. "
    "Play Games picks the game's shape from your main display when the game starts and "
    "never changes it after, so resizing the window can't fix it. Set the main display to a "
    "16:9 resolution (Settings > System > Display, e.g. 1920x1080), quit Play Games fully "
    "(tray icon > Quit), start Clash of Clans again, then you can set the display back. "
    "If the game is on a dark screen, go to the home screen and run --capture --remeasure.")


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
    """Same interface as SimDevice: connect, resolution, screenshot, tap, tap_many, swipe.

    All coordinates are relative to the *game picture*: the client area minus
    the title bar and sidebar that Google Play Games draws inside it.
    """

    def __init__(self, title: str = "Clash of Clans", action_delay: float = 0.4,
                 game_size: tuple[int, int] | None = (1600, 900),
                 insets: tuple[int, int, int, int] | None = None,
                 cache_path: str | Path | None = None, resize: bool = False):
        self.title = title
        self.action_delay = action_delay
        self.game_size = tuple(game_size) if game_size else None
        self.fixed_insets = tuple(insets) if insets else None
        self.insets = self.fixed_insets or (0, 0, 0, 0)
        self.cache_path = Path(cache_path) if cache_path else None
        self.resize = bool(resize)
        self.hwnd: int | None = None
        self._last_cursor: tuple[int, int] | None = None

    # -- window ----------------------------------------------------------------------
    def connect(self, remeasure: bool = False) -> None:
        """Find the window, find the game picture inside it, and size it if needed.

        The game picture is measured fresh on every connect, because Play
        Games changes its chrome (the title bar shrinks, black bars appear)
        depending on the window's state. A measurement that isn't 16:9 is
        rejected and the last good one (window_insets.json) is used instead.
        Nothing here brings the window to the front, and it's never moved.

        The window is only resized with resize=True (connection.resize_window),
        and never while it's maximised or full screen. Screenshots are scaled
        to game_size anyway, so any 16:9 size works. Resizing doesn't change
        the game's shape: Play Games fixes that when the game starts.
        """
        self.hwnd = find_window(self.title)
        if user32.IsIconic(self.hwnd):
            user32.ShowWindow(self.hwnd, SW_RESTORE)
            time.sleep(0.5)
        if self.fixed_insets:
            self.insets = self.fixed_insets
            if self._wants_resize():
                self._fit_game()
            self._log_size()
            return
        ok = self._update_insets(use_cache=not remeasure)
        for _ in range(3):  # resizing can change the chrome, so measure again after each fit
            if not ok or not self._wants_resize():
                break
            self._fit_game()
            ok = self._update_insets(use_cache=False)
        self._log_size()

    def _wants_resize(self) -> bool:
        if not self.resize or not self.game_size or self.actual_size() == self.game_size:
            return False
        if self._maximised():
            log.info("The game window is maximised or full screen, so it isn't resized.")
            return False
        return True

    def _maximised(self) -> bool:
        """Maximised, or covering its whole monitor (Play Games' full screen mode)."""
        hwnd = self._hwnd()
        if user32.IsZoomed(hwnd):
            return True
        wr = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(wr))
        mon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFO(ctypes.sizeof(MONITORINFO))
        if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return False
        m = mi.rcMonitor
        return (wr.left <= m.left and wr.top <= m.top and wr.right >= m.right
                and wr.bottom >= m.bottom)

    def _log_size(self) -> None:
        w, h = self.actual_size()
        log.info("Game picture is %dx%d on screen (border %s), scaled to %s.", w, h,
                 self.insets, "x".join(map(str, self.game_size)) if self.game_size else "itself")

    def remeasure(self) -> None:
        """Measure the game picture again: on Start, and when a screen isn't recognised."""
        self.connect()

    def _fit_game(self) -> None:
        l, t, r, b = self.insets
        self.fit_client(self.game_size[0] + l + r, self.game_size[1] + t + b)

    def _update_insets(self, use_cache: bool) -> bool:
        """Measure the border; True if it leaves a 16:9 game picture (or a saved one was used)."""
        raw, ok = self._measure()
        if ok:
            self.insets = raw
            self._save_cache()
            return True
        if use_cache and self._load_cache():
            x, y, w, h = self.client_rect()
            log.warning("Measured border %s on a %dx%d window isn't a 16:9 game picture; using "
                        "the saved border %s.", raw, w, h, self.insets)
            return True
        else:
            # Not 16:9: usually the game itself isn't 16:9 (Play Games picked the shape of a
            # 3:2 or 16:10 main display when the game started), sometimes just a dark screen.
            self.insets = raw
            x, y, w, h = self.client_rect()
            l, t, r, b = raw
            gw, gh = w - l - r, h - t - b
            log.error(NOT_16_9, gw, gh, aspect_name(gw, gh))
            return False

    def _measure(self) -> tuple[tuple[int, int, int, int], bool]:
        """Chrome/black bars around the game, and whether what's left is a 16:9 picture."""
        x, y, w, h = self.client_rect()
        l, t, r, b = detect_insets(self._grab(x, y, w, h))
        gw, gh = w - l - r, h - t - b
        return (l, t, r, b), gh > 0 and 1.75 <= gw / gh <= 1.805

    def _load_cache(self) -> bool:
        if not self.cache_path or not self.cache_path.exists():
            return False
        try:
            data = json.loads(self.cache_path.read_text())
            self.insets = tuple(int(v) for v in data["insets"])
            return len(self.insets) == 4
        except (ValueError, KeyError, TypeError):
            return False

    def _save_cache(self) -> None:
        if self.cache_path:
            self.cache_path.write_text(json.dumps({"insets": list(self.insets)}))

    def _hwnd(self) -> int:
        if self.hwnd is None or not user32.IsWindow(self.hwnd):
            self.connect()
        return self.hwnd

    def covering_window(self) -> str | None:
        """Title of a window lying over the game picture, or None if nothing covers it.

        Screenshots are copied from the screen and clicks go to whatever is on
        top, so a window over the game (the cocbot dashboard, a notification)
        both hides buttons from the bot and swallows its clicks. Checked on a
        6x5 grid of points over the game picture.
        """
        hwnd = self._hwnd()
        left, top, w, h = self.game_rect()
        for i in range(6):
            for j in range(5):
                pt = wintypes.POINT(left + int(w * (i + 0.5) / 6), top + int(h * (j + 0.5) / 5))
                at = user32.WindowFromPoint(pt)
                root = user32.GetAncestor(at, 2) if at else None  # GA_ROOT
                if root and root != hwnd:
                    n = user32.GetWindowTextLengthW(root)
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(root, buf, n + 1)
                    return buf.value or "another window"
        return None

    def focus(self) -> None:
        hwnd = self._hwnd()
        if user32.GetForegroundWindow() != hwnd:
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.2)

    def client_rect(self) -> tuple[int, int, int, int]:
        """Whole client area as (left, top, width, height) in screen pixels."""
        hwnd = self._hwnd()
        r = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(r))
        pt = wintypes.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        return pt.x, pt.y, r.right - r.left, r.bottom - r.top

    def game_rect(self) -> tuple[int, int, int, int]:
        """The game picture only, as (left, top, width, height) in screen pixels."""
        x, y, w, h = self.client_rect()
        l, t, r, b = self.insets
        return x + l, y + t, w - l - r, h - t - b

    def actual_size(self) -> tuple[int, int]:
        """The game picture's real size on screen, in pixels."""
        _, _, w, h = self.game_rect()
        if w <= 0 or h <= 0:
            raise WindowError("Game window has no size (is it minimised?)")
        return w, h

    def resolution(self) -> tuple[int, int]:
        """The size the bot works in: always game_size (1600x900).

        Screenshots are scaled to it and clicks are scaled back, so templates
        and coordinates stay valid even when the window ends up a few pixels
        (or a lot) off. Templates cut from --capture are always 1600x900 too.
        """
        return self.game_size or self.actual_size()

    def fit_client(self, w: int, h: int) -> None:
        """Resize the window until its client area is w x h.

        The app draws its own frame, so the size Windows predicts is a few
        pixels off. Measure and correct instead.
        """
        hwnd = self._hwnd()
        for _ in range(3):
            _, _, cw, ch = self.client_rect()
            if (cw, ch) == (w, h):
                return
            wr = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(wr))
            user32.SetWindowPos(hwnd, 0, 0, 0, (wr.right - wr.left) + (w - cw),
                                (wr.bottom - wr.top) + (h - ch), SWP_NOMOVE | SWP_NOZORDER)
            time.sleep(1.0)  # let the game re-layout

    # -- screen ----------------------------------------------------------------------
    def screenshot(self) -> np.ndarray:
        """The game picture as a BGR numpy array, scaled to game_size."""
        img = self._grab(*self.game_rect())
        if self.game_size and (img.shape[1], img.shape[0]) != self.game_size:
            img = cv2.resize(img, self.game_size, interpolation=cv2.INTER_AREA
                             if img.shape[1] > self.game_size[0] else cv2.INTER_LINEAR)
        return img

    def _grab(self, x: int, y: int, w: int, h: int) -> np.ndarray:
        """Copy a screen rectangle into a BGR numpy array."""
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
        left, top, w, h = self.game_rect()
        if self.game_size:  # bot coordinates are in game_size space; scale to real pixels
            x, y = x * w / self.game_size[0], y * h / self.game_size[1]
        return client_to_screen(x, y, left, top, w, h)

    def _send(self, flags: int, sx: int, sy: int, data: int = 0) -> None:
        nx, ny = to_absolute(sx, sy, *virtual_screen())
        inp = INPUT(type=INPUT_MOUSE)
        inp.mi = MOUSEINPUT(nx, ny, data & 0xFFFFFFFF,
                            flags | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0, None)
        if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
            raise WindowError(f"SendInput failed (error {ctypes.get_last_error()}). "
                              "If the game runs as admin, run the bot as admin too.")

    def reset_failsafe(self) -> None:
        self._last_cursor = None

    def _cursor(self) -> tuple[int, int]:
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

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
        log.debug("tap %d,%d (screen %d,%d, foreground %s)", x, y, sx, sy,
                  user32.GetForegroundWindow() == self._hwnd())
        # Keep this timing. A longer settle/hold (50/80 ms) was tried and Play Games
        # then ignored taps on dialogs and menus (Okay, the Wall row, Battle).
        self._send(MOUSEEVENTF_MOVE, sx, sy)
        time.sleep(0.02)
        self._send(MOUSEEVENTF_LEFTDOWN, sx, sy)
        time.sleep(0.04)
        self._send(MOUSEEVENTF_LEFTUP, sx, sy)
        self._last_cursor = self._cursor()

    def tap(self, x: int, y: int, wait: float | None = None) -> None:
        self.focus()
        self._click(x, y)
        time.sleep(self.action_delay if wait is None else wait)

    def tap_many(self, x: int, y: int, count: int, gap: float = 0.08) -> None:
        self.focus()
        for _ in range(count):
            self._click(x, y)
            time.sleep(gap)

    def drag(self, path, hold: float, seconds: float, end_hold: float = 0.0) -> None:
        """Press on path[0], hold for `hold` s, move through every point of the path over
        `seconds`, hold `end_hold` s, let go. Used to drop troops: the game keeps
        dropping them while the button is down."""
        self.focus()
        self._check_user_mouse()
        pts = [self.to_screen(x, y) for x, y in path]
        self._send(MOUSEEVENTF_MOVE, *pts[0])
        time.sleep(0.02)
        self._send(MOUSEEVENTF_LEFTDOWN, *pts[0])
        try:
            time.sleep(hold)
            gap = seconds / max(1, len(pts) - 1)
            for p in pts[1:]:
                self._send(MOUSEEVENTF_MOVE, *p)
                time.sleep(gap)
            time.sleep(end_hold)
        finally:
            self._send(MOUSEEVENTF_LEFTUP, *pts[-1])
        self._last_cursor = self._cursor()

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
        self._last_cursor = self._cursor()
        time.sleep(self.action_delay if wait is None else wait)


    def zoom_out(self, ticks: int = 10, with_ctrl: bool = False) -> None:
        """Scroll the mouse wheel down over the middle of the game, which zooms out.

        Set connection.zoom_with_ctrl if your Play Games only zooms with Ctrl+wheel.
        """
        self.focus()
        self._check_user_mouse()
        w, h = self.game_size or self.actual_size()
        sx, sy = self.to_screen(w / 2, h / 2)
        self._send(MOUSEEVENTF_MOVE, sx, sy)
        time.sleep(0.05)
        if with_ctrl:
            user32.keybd_event(VK_CONTROL, 0, 0, 0)
        try:
            for _ in range(ticks):
                self._send(MOUSEEVENTF_WHEEL, sx, sy, -WHEEL_DELTA)
                time.sleep(0.05)
        finally:
            if with_ctrl:
                user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
        self._last_cursor = self._cursor()
        time.sleep(0.8)  # let the camera settle before reading the base


def virtual_screen() -> tuple[int, int, int, int]:
    return (user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))


# Pure helpers live in winmath.py so they can be unit tested on any OS.
from .winmath import aspect_name, client_to_screen, detect_insets, to_absolute  # noqa: E402
