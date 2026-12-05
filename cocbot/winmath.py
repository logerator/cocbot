"""Coordinate maths for the Windows backend, kept free of Windows APIs so it can be tested."""
from __future__ import annotations


def client_to_screen(x: float, y: float, left: int, top: int, w: int, h: int) -> tuple[int, int]:
    """Client-area pixel -> screen pixel, clamped so a click never lands outside the game."""
    cx = min(max(round(x), 0), w - 1)
    cy = min(max(round(y), 0), h - 1)
    return left + cx, top + cy


def aspect_name(w: int, h: int) -> str:
    """'16:9', '3:2', '16:10'... for a picture size, or '1.62:1' if it's none of the usual ones."""
    if w <= 0 or h <= 0:
        return "?"
    r = w / h
    for name, v in (("16:9", 16 / 9), ("3:2", 1.5), ("16:10", 1.6), ("4:3", 4 / 3),
                    ("21:9", 21 / 9), ("2:1", 2.0)):
        if abs(r - v) < 0.02:
            return name
    return f"{r:.2f}:1"


def to_absolute(sx: int, sy: int, vx: int, vy: int, vw: int, vh: int) -> tuple[int, int]:
    """Screen pixel -> SendInput absolute units (0..65535 across the whole virtual desktop).

    Multi-monitor setups can have negative screen coordinates, hence the
    virtual-desktop origin (vx, vy).
    """
    nx = round((sx - vx) * 65535 / max(vw - 1, 1))
    ny = round((sy - vy) * 65535 / max(vh - 1, 1))
    return nx, ny


def detect_insets(img, dark: int = 45, frac: float = 0.5, max_frac: float = 0.25,
                  border: int = 4) -> tuple[int, int, int, int]:
    """Find the app's own chrome around the game picture: (left, top, right, bottom) pixels.

    Google Play Games draws its title bar and sidebar *inside* the window's
    client area, so Windows can't tell them apart from the game. They are
    near-black (inside a thin grey border), while the game picture isn't, so a row or column counts as
    chrome while at least `frac` of its pixels are darker than `dark`
    (icons and the title text leave plenty of dark pixels). Scans stop at
    `max_frac` of the size so a dark game screen can't swallow everything.
    """
    mx, mn = img.max(axis=2), img.min(axis=2)
    # chrome and letterbox bars are flat neutral black/grey; dark game areas
    # (the battle troop bar, dimmed menus) are tinted, so they don't count
    d = (mx < dark) & ((mx.astype(int) - mn) <= 3)
    h, w = d.shape
    cols, rows = d.mean(axis=0), d.mean(axis=1)

    def run(values, limit):
        start = 0
        # the window's own grey border (1px, 2-3px with display scaling) sits outside
        # the chrome: step over it
        while start < border and values[start] < frac:
            start += 1
        if values[start] < frac:
            return 0
        n = start
        while n < limit and values[n] >= frac:
            n += 1
        return n if n > start else 0

    left = run(cols, int(w * max_frac))
    right = run(cols[::-1], int(w * max_frac))
    top = run(rows, int(h * max_frac))
    bottom = run(rows[::-1], int(h * max_frac))
    # Recompute rows/cols inside the found area so a sidebar can't hide a title bar and vice versa.
    inner = d[:, left:w - right]
    rows = inner.mean(axis=1)
    top, bottom = run(rows, int(h * max_frac)), run(rows[::-1], int(h * max_frac))
    inner = d[top:h - bottom, :]
    cols = inner.mean(axis=0)
    left, right = run(cols, int(w * max_frac)), run(cols[::-1], int(w * max_frac))
    return int(left), int(top), int(right), int(bottom)
