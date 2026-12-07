"""Reading the village's Buildings & Heroes panel (and the lab's Army Upgrades panel).

What logan's screenshots (2026-12-07, 1600x900) show:
- Upgrades under way sit at the top of the list as green rows: the name on the left, the
  time left on the right ("2H 14M", "3d 4H", "1d"), a stopwatch at the far right.
- The other rows show the upgrade's duration and price; the price is red when there isn't
  enough loot.
- Tabs along the bottom: builders "free/total" (4/6), the lab "free/1", forge, pets.

Times are read glyph by glyph (white text) against masks cut from those screenshots
(templates/timer/: 0-9, d, h, m, s). Pure functions on a screenshot, so the tests run on
the screenshots themselves.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
GLYPH_DIR = ROOT / "templates" / "timer"

PANEL_LEFT = 1175          # the panel's left edge (1600x900)
GREEN_X = 1192             # a green (under way) row is green here, at its left end
LIST_TOP, LIST_BOTTOM = 55, 810
ROW_MIN_HEIGHT = 15        # px of green that make a row (the bar is ~35 tall)
TIME_X = (1480, 1572)      # the time left, between the name and the stopwatch
TIME_HALF_HEIGHT = 11
GAP_SPACE = 5              # px between glyphs that mean a space ("15H 15M")
# The builders tab's "4/6" (the first tab along the bottom).
BUILDERS_TAB = (1190, 852, 80, 30)   # x, y, w, h
LAB_TAB = (1296, 852, 80, 30)
UNIT_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def white_mask(region) -> np.ndarray:
    """The game's white text (bright, colourless) as 0/1."""
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    return ((hsv[..., 2] > 200) & (hsv[..., 1] < 60)).astype(np.uint8)


def split_glyphs(mask: np.ndarray, min_pixels: int = 10) -> list[tuple[int, int]]:
    """Column runs that have any text in them: (start, end) per glyph. Runs with fewer
    than min_pixels white pixels are specks (an icon's edge), not glyphs."""
    cols = mask.sum(0) > 0
    out, x, w = [], 0, len(cols)
    while x < w:
        if cols[x]:
            s = x
            while x < w and cols[x]:
                x += 1
            if mask[:, s:x].sum() >= min_pixels:
                out.append((s, x))
        else:
            x += 1
    return out


def _trim(g: np.ndarray) -> np.ndarray:
    rows = np.where(g.sum(1) > 0)[0]
    return g[rows[0]:rows[-1] + 1] if len(rows) else g


def _feature(g: np.ndarray):
    h, w = g.shape
    return cv2.resize(g.astype(np.float32), (10, 12), interpolation=cv2.INTER_AREA).ravel(), h, w


class Glyphs:
    """Glyph masks from templates/timer/<char>_<n>.png."""

    def __init__(self, folder: Path = GLYPH_DIR):
        self.samples: list[tuple[str, np.ndarray, int, int]] = []
        for p in sorted(Path(folder).glob("*.png")):
            img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
            if img is None:
                continue
            f, h, w = _feature((img > 127).astype(np.uint8))
            self.samples.append((p.stem.split("_")[0], f, h, w))

    def classify(self, g: np.ndarray) -> tuple[str, float]:
        f, h, w = _feature(_trim(g))
        best = (None, 1e9)
        for ch, fs, hs, ws in self.samples:
            d = float(np.abs(f - fs).mean()) + 0.05 * abs(h - hs) + 0.05 * abs(w - ws)
            if d < best[1]:
                best = (ch, d)
        return best

    def read(self, region, max_distance: float = 0.45) -> str | None:
        """The text in a region, with spaces where glyphs stand apart; None if any glyph
        doesn't look like one the bot knows."""
        mask = white_mask(region)
        runs = split_glyphs(mask)
        out, last = "", None
        for a, b in runs:
            ch, d = self.classify(mask[:, a:b])
            if ch is None or d > max_distance:
                return None
            if last is not None and a - last >= GAP_SPACE:
                out += " "
            out += ch
            last = b
        return out


def parse_duration(text: str | None) -> int | None:
    """'2d 15h' -> seconds. Each part is digits then a unit; a part's last character read
    as 5 where a unit should be is the small s ("0s")."""
    if not text:
        return None
    total = 0
    for part in text.split():
        if part[-1].isdigit():
            if len(part) >= 2 and part[-1] == "5":
                part = part[:-1] + "s"
            else:
                return None
        num, unit = part[:-1], part[-1]
        if not num.isdigit() or unit not in UNIT_SECONDS:
            return None
        total += int(num) * UNIT_SECONDS[unit]
    return total


@dataclass
class Busy:
    """An upgrade under way: the row's middle y and the seconds left (None if unread)."""
    y: int
    seconds: int | None


def busy_rows(img, left: int = PANEL_LEFT) -> list[Busy]:
    """Green rows at the top of the list. `left` is where the panel starts in `img`:
    PANEL_LEFT in a full screenshot, 0 in one cropped to the panel."""
    x = GREEN_X - PANEL_LEFT + left
    hsv = cv2.cvtColor(img[:, x:x + 1], cv2.COLOR_BGR2HSV)[:, 0]
    green = [(35 <= h <= 85 and s > 120 and v > 120) for h, s, v in hsv]
    rows, start = [], None
    for y in range(LIST_TOP, min(LIST_BOTTOM, len(green))):
        if green[y] and start is None:
            start = y
        elif not green[y] and start is not None:
            if y - start >= ROW_MIN_HEIGHT:
                rows.append((start + y) // 2)
            start = None
    return [Busy(y, None) for y in rows]


def read_busy(img, glyphs: Glyphs, left: int = PANEL_LEFT) -> list[Busy]:
    """The upgrades under way and the time left on each, top of the list first."""
    out = []
    x0, x1 = TIME_X[0] - PANEL_LEFT + left, TIME_X[1] - PANEL_LEFT + left
    for row in busy_rows(img, left):
        region = img[row.y - TIME_HALF_HEIGHT:row.y + TIME_HALF_HEIGHT, x0:x1]
        text = glyphs.read(_drop_icon(region))
        out.append(Busy(row.y, parse_duration(text)))
    return out


def _drop_icon(region):
    """The builder's face sits left of the time on some rows ("Town Hall  (face) 2H 14M"):
    keep only the glyphs after the last wide gap."""
    mask = white_mask(region)
    runs = split_glyphs(mask)
    if not runs:
        return region
    keep = runs[0][0]
    for (a, b), (c, _) in zip(runs, runs[1:]):
        if c - b > 12 or (b - a) > 14:   # a gap wider than a space, or something too wide
            keep = c
    return region[:, keep:]


def free_count(img, glyphs: Glyphs, tab=BUILDERS_TAB, left: int = PANEL_LEFT) -> int | None:
    """Free builders from the tab's "4/6": 0 when it reads 0/..., else the number before
    the slash if it reads, else 1 (some are free). None if nothing readable is there."""
    x, y, w, h = tab
    region = img[y:y + h, x - PANEL_LEFT + left:x - PANEL_LEFT + left + w]
    mask = white_mask(region)
    runs = split_glyphs(mask)
    if not runs:
        return None
    ch, d = glyphs.classify(mask[:, runs[0][0]:runs[0][1]])
    if ch == "0" and d < 0.45:
        return 0
    if ch is not None and ch.isdigit() and d < 0.45:
        return int(ch)
    return 1
