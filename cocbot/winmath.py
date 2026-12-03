"""Coordinate maths for the Windows backend, kept free of Windows APIs so it can be tested."""
from __future__ import annotations


def client_to_screen(x: float, y: float, left: int, top: int, w: int, h: int) -> tuple[int, int]:
    """Client-area pixel -> screen pixel, clamped so a click never lands outside the game."""
    cx = min(max(round(x), 0), w - 1)
    cy = min(max(round(y), 0), h - 1)
    return left + cx, top + cy


def to_absolute(sx: int, sy: int, vx: int, vy: int, vw: int, vh: int) -> tuple[int, int]:
    """Screen pixel -> SendInput absolute units (0..65535 across the whole virtual desktop).

    Multi-monitor setups can have negative screen coordinates, hence the
    virtual-desktop origin (vx, vy).
    """
    nx = round((sx - vx) * 65535 / max(vw - 1, 1))
    ny = round((sy - vy) * 65535 / max(vh - 1, 1))
    return nx, ny
