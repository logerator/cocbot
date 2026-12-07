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


GLYPH_CANVAS = (16, 14)    # h, w: every glyph sits bottom-left on one of these to compare


def _canvas(g: np.ndarray) -> np.ndarray:
    """The glyph on a fixed canvas, bottom aligned (the text's baseline)."""
    c = np.zeros(GLYPH_CANVAS, np.float32)
    h, w = min(g.shape[0], GLYPH_CANVAS[0] - 2), min(g.shape[1], GLYPH_CANVAS[1] - 1)
    top = GLYPH_CANVAS[0] - h - 2
    c[top:top + h, 1:1 + w] = g[g.shape[0] - h:, :w]
    return c


class Glyphs:
    """Glyph masks from templates/timer/<char>_<n>.png. A glyph is the sample it lines up
    with best (normalised correlation, up to 2 px off): no wrong guess left out of 155
    samples, where a shrunk-picture comparison mixed up 5, 6 and 9."""

    def __init__(self, folder: Path = GLYPH_DIR):
        self.samples: list[tuple[str, np.ndarray]] = []
        for p in sorted(Path(folder).glob("*.png")):
            img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
            if img is None:
                continue
            self.samples.append((p.stem.split("_")[0], _canvas(_trim((img > 127).astype(np.uint8)))))

    def classify(self, g: np.ndarray) -> tuple[str | None, float]:
        """(character, distance): distance is 1 - the correlation, 0 = a perfect match."""
        a = np.pad(_canvas(_trim(g)), 2)
        best = (None, 1e9)
        for ch, c in self.samples:
            d = 1.0 - float(cv2.matchTemplate(a, c, cv2.TM_CCOEFF_NORMED).max())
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


# -- rows by name ---------------------------------------------------------------------
NAME_DIR = ROOT / "templates" / "names"
NAME_X = (1188, 1440)      # where row names are (green rows start at ~1195, others ~1250)
NAME_LEFTS = (1195, 1251)  # a name starts at one of these (green row, other row)
NAME_LEFT_TOL = 6
WORD_GAP = 6               # px between letters that start a new word
NAME_MIN_SCORE = 0.85       # right names scored 0.89+, the best wrong one 0.71
COUNT_WORD_WIDTH = 16      # "x" and the digits of "x 4": no name word is this narrow
PRICE_X = (1430, 1572)     # the row's price, on the line under the name


# Which list each name shows in. Names in the other list are never compared (Skeleton Trap
# and Skeleton Spell look alike: 0.85).
HERO_SLUGS = ("barbarian_king", "archer_queen", "grand_warden", "royal_champion",
              "minion_prince", "dragon_duke")
LAB_SLUGS = (
    "angry_spell", "apprentice_warden", "archer", "baby_dragon", "bat_spell", "battle_blimp",
    "battle_drill", "bowler", "clone_spell", "dragon_rider", "druid", "earthquake_spell",
    "electro_dragon", "electro_titan", "freeze_spell", "furnace", "giant", "goblin", "golem",
    "haste_spell", "headhunter", "healer", "healing_spell", "heroic_spell", "hog_rider",
    "ice_block_spell", "ice_golem", "lava_hound", "lightning_spell", "log_launcher",
    "meteor_golem", "miner", "minion", "overgrowth_spell", "pekka", "poison_spell",
    "rage_spell", "recall_spell", "revive_spell", "ruin_witch", "siege_barracks",
    "skeleton_spell", "sky_wagon", "stone_slammer", "thrower", "totem_spell",
    "troop_launcher", "valkyrie", "wall_breaker", "wall_wrecker", "witch", "wizard", "yeti")


def panel_of(slug: str) -> str:
    """"lab" for Army Upgrades names, else "builders" (buildings and heroes)."""
    return "lab" if slug in LAB_SLUGS else "builders"


def name_slug(name: str) -> str:
    return name.lower().replace("'", "").replace(" ", "_").replace("-", "_")


def _words(mask: np.ndarray) -> list[list[int]]:
    cols = mask.sum(0) > 0
    runs, x, w = [], 0, len(cols)
    while x < w:
        if cols[x]:
            s = x
            while x < w and cols[x]:
                x += 1
            if runs and s - runs[-1][1] < WORD_GAP:
                runs[-1][1] = x
            else:
                runs.append([s, x])
        else:
            x += 1
    return runs


class Names:
    """Row names cut from logan's screenshots (templates/names/<slug>.png, white text)."""

    def __init__(self, folder: Path = NAME_DIR):
        self.masks: dict[str, np.ndarray] = {}
        for p in sorted(Path(folder).glob("*.png")):
            img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
            if img is not None:
                self.masks[p.stem] = (img > 127).astype(np.uint8)

    def known(self, panel: str | None = None) -> list[str]:
        """Slugs the bot can find, optionally only those of one panel ("builders"/"lab")."""
        out = sorted({s.split("__")[0] for s in self.masks})
        return [s for s in out if panel is None or panel_of(s) == panel]

    def best(self, mask: np.ndarray, only=None) -> tuple[str | None, float]:
        """The name whose template matches `mask` (one row's name, trimmed) best."""
        h, w = mask.shape
        pad = 3
        row = cv2.GaussianBlur(np.pad(mask, pad).astype(np.float32), (3, 3), 0)
        best = (None, 0.0)
        for slug, tpl in self.masks.items():
            if only is not None and slug.split("__")[0] not in only:
                continue
            th, tw = tpl.shape
            if abs(tw - w) > 4 or abs(th - h) > 4:
                continue  # a different length of name ("Bomb" against "Bomb Tower")
            t = cv2.GaussianBlur(tpl.astype(np.float32), (3, 3), 0)
            if t.shape[0] > row.shape[0] or t.shape[1] > row.shape[1]:
                t = cv2.resize(t, (min(tw, row.shape[1]), min(th, row.shape[0])))
            score = float(cv2.matchTemplate(row, t, cv2.TM_CCOEFF_NORMED).max())
            if score > best[1]:
                best = (slug.split("__")[0], score)
        return best


@dataclass
class Row:
    slug: str
    y: int            # the name line's middle (full-screenshot px)
    busy: bool        # a green row: under way
    red: bool         # its price is red: not enough loot
    score: float


def _name_lines(mask: np.ndarray, min_height: int = 9) -> list[tuple[int, int]]:
    rows = mask.sum(1) > 0
    out, y, h = [], 0, len(rows)
    while y < h:
        if rows[y]:
            s = y
            while y < h and rows[y]:
                y += 1
            if y - s >= min_height:
                out.append((s, y))
        else:
            y += 1
    return out


def _red_price(img, y: int, left: int) -> bool:
    x0, x1 = PRICE_X[0] - PANEL_LEFT + left, PRICE_X[1] - PANEL_LEFT + left
    roi = img[y + 8:y + 32, x0:x1].astype(np.int16)
    b, g, r = roi[..., 0], roi[..., 1], roi[..., 2]
    red = ((r > 170) & (r - g > 70) & (r - b > 70)).mean()
    return red > 0.04


def read_rows(img, names: Names, left: int = PANEL_LEFT, only=None) -> list[Row]:
    """Every row whose name is one the bot knows, top to bottom."""
    x0, x1 = NAME_X[0] - PANEL_LEFT + left, NAME_X[1] - PANEL_LEFT + left
    region = img[LIST_TOP:LIST_BOTTOM, x0:x1]
    mask = white_mask(region)
    busy = busy_rows(img, left)
    busy_ys = [b.y for b in busy]
    # The row pictures (left of the names) have white bits that would join the name
    # lines: blank them out, except on green rows, whose names start further left.
    keep = np.zeros(mask.shape[0], bool)
    for by in busy_ys:
        keep[max(0, by - 18 - LIST_TOP):by + 18 - LIST_TOP] = True
    icon_w = NAME_LEFTS[1] - NAME_LEFT_TOL - NAME_X[0]
    mask[~keep, :icon_w] = 0
    out = []
    for a, b in _name_lines(mask):
        line = mask[a:b]
        words = _words(line)
        if not words:
            continue
        start = words[0][0] + NAME_X[0]
        if not any(abs(start - n) <= NAME_LEFT_TOL for n in NAME_LEFTS):
            continue
        # drop a trailing count: "x" then a number ("Wall x 274", "Mortar x 4")
        while len(words) > 1 and (words[-1][1] - words[-1][0]) <= COUNT_WORD_WIDTH:
            words = words[:-1]
        part = line[:, words[0][0]:words[-1][1]]
        rows = np.where(part.sum(1) > 0)[0]
        part = part[rows[0]:rows[-1] + 1]
        slug, score = names.best(part, only)
        if slug is None or score < NAME_MIN_SCORE:
            continue
        y = LIST_TOP + (a + b) // 2
        busy = any(abs(y - by) <= 18 for by in busy_ys)
        out.append(Row(slug, y, busy, (not busy) and _red_price(img, y, left), score))
    return out


# -- "New" rows: buildings a Town Hall upgrade unlocked, waiting to be placed -------------
NEW_SUB = (1243, 1300)     # the green "New" under the name
ICON_X = (1572, 1594)      # the price's coin / elixir drop / gem


def green_mask(region) -> np.ndarray:
    """The yellow-green text of a New row's name and its "New" (H~40, strong colour)."""
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    return ((h >= 33) & (h <= 52) & (s > 110) & (v > 170)).astype(np.uint8)


def price_currency(img, y: int, left: int = PANEL_LEFT) -> str | None:
    """What the row's price is paid in, from its icon right of the number: "gold",
    "elixir", "dark", "gems" or None when it can't tell."""
    x0, x1 = ICON_X[0] - PANEL_LEFT + left, ICON_X[1] - PANEL_LEFT + left
    hsv = cv2.cvtColor(img[y + 10:y + 32, x0:x1], cv2.COLOR_BGR2HSV).reshape(-1, 3)
    h, sat, v = hsv[:, 0], hsv[:, 1], hsv[:, 2]
    bright = (sat > 90) & (v > 170)          # the row's brown is darker than any icon
    counts = {"gold": int((bright & (h >= 18) & (h <= 30)).sum()),
              "elixir": int((bright & (h >= 135) & (h <= 170)).sum()),
              "gems": int((bright & (h >= 33) & (h <= 80)).sum())}
    best = max(counts, key=counts.get)
    if counts[best] >= 0.12 * len(hsv):
        return best
    if (v < 70).sum() > 0.25 * len(hsv):
        return "dark"                         # the dark elixir drop is nearly black
    return None


@dataclass
class NewRow:
    slug: str | None   # the name, if it's one the bot knows
    y: int             # the name line's middle
    currency: str | None
    red: bool          # not enough loot
    score: float

    @property
    def placeable(self) -> bool:
        """Only gold or elixir, never gems (Builder's Hut is New for gems)."""
        return (self.currency in ("gold", "elixir") and not self.red
                and self.slug != "builders_hut")


def read_new_rows(img, names: Names | None = None, left: int = PANEL_LEFT) -> list[NewRow]:
    """Rows with a green name and a green "New" under it, top to bottom."""
    x0, x1 = NAME_X[0] - PANEL_LEFT + left, NAME_X[1] - PANEL_LEFT + left
    mask = green_mask(img[LIST_TOP:LIST_BOTTOM, x0:x1])
    # green rows (upgrades under way) are green from their left end: leave them out
    for b in busy_rows(img, left):
        mask[max(0, b.y - 22 - LIST_TOP):b.y + 22 - LIST_TOP] = 0
    mask[:, :NAME_LEFTS[1] - NAME_LEFT_TOL - NAME_X[0]] = 0
    out = []
    lines = _name_lines(mask, 6)
    for i, (a, b) in enumerate(lines):
        if b - a < 9:
            continue                     # too short for a name ("New" lines are ~11)
        line = mask[a:b]
        words = _words(line)
        if not words or abs(words[0][0] + NAME_X[0] - NAME_LEFTS[1]) > NAME_LEFT_TOL:
            continue
        # the "New" line right under it, starting at the same place
        sub = next(((c, d) for c, d in lines[i + 1:i + 2] if 6 <= c - b <= 20), None)
        if sub is None:
            continue
        sw = _words(mask[sub[0]:sub[1]])
        if not sw or abs(sw[0][0] - words[0][0]) > NAME_LEFT_TOL \
                or not 18 <= sw[0][1] - sw[0][0] <= 45:
            continue
        while len(words) > 1 and (words[-1][1] - words[-1][0]) <= COUNT_WORD_WIDTH:
            words = words[:-1]
        part = line[:, words[0][0]:words[-1][1]]
        rows = np.where(part.sum(1) > 0)[0]
        part = part[rows[0]:rows[-1] + 1]
        slug, score = (None, 0.0)
        if names is not None:
            slug, score = names.best(part, [s for s in names.known("builders")])
            if score < NAME_MIN_SCORE:
                slug = None
        y = LIST_TOP + (a + b) // 2
        out.append(NewRow(slug, y, price_currency(img, y, left), _red_price(img, y, left),
                          score))
    return out
