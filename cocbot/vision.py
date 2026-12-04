"""Template matching and number reading."""
from __future__ import annotations

import logging
import re
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)

try:
    import pytesseract
except ImportError:  # OCR is optional until you actually run the bot
    pytesseract = None


class Templates:
    """Loads PNG templates from the templates/ folder by name.

    A name may have several variants: btn_okay.png,
    btn_okay_2.png, ... are all used for "btn_okay".
    Missing templates are reported once and treated as "not found".
    """

    def __init__(self, folder: str | Path, scale: float = 1.0):
        self.folder = Path(folder)
        self.scale = scale
        self._cache: dict[str, list[np.ndarray]] = {}
        self._warned: set[str] = set()

    def get(self, name: str, warn: bool = True) -> list[np.ndarray]:
        if name not in self._cache:
            imgs = []
            for path in sorted(self.folder.glob(f"{name}*.png")):
                stem = path.stem
                if stem != name and not re.fullmatch(rf"{re.escape(name)}_\d+", stem):
                    continue
                img = cv2.imread(str(path), cv2.IMREAD_COLOR)
                if img is None:
                    continue
                if self.scale != 1.0:
                    img = cv2.resize(img, None, fx=self.scale, fy=self.scale)
                imgs.append(img)
            self._cache[name] = imgs
        if not self._cache[name] and warn and name not in self._warned:
            log.warning("Template '%s' missing in %s (see templates/README.md)", name, self.folder)
            self._warned.add(name)
        return self._cache[name]

    def has(self, name: str) -> bool:
        return bool(self.get(name, warn=False))


def find_all(screen: np.ndarray, templates: list[np.ndarray], threshold: float = 0.8,
             min_dist: int = 20) -> list[tuple[int, int, float]]:
    """Return centre points (x, y, score) of every match above threshold."""
    hits: list[tuple[int, int, float]] = []
    for tpl in templates:
        th, tw = tpl.shape[:2]
        if th > screen.shape[0] or tw > screen.shape[1]:
            continue
        res = cv2.matchTemplate(screen, tpl, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(res >= threshold)
        for x, y in zip(xs, ys):
            hits.append((int(x + tw // 2), int(y + th // 2), float(res[y, x])))
    # simple non-maximum suppression: keep best, drop neighbours
    hits.sort(key=lambda h: -h[2])
    kept: list[tuple[int, int, float]] = []
    for h in hits:
        if all((h[0] - k[0]) ** 2 + (h[1] - k[1]) ** 2 >= min_dist ** 2 for k in kept):
            kept.append(h)
    return kept


def find_one(screen: np.ndarray, templates: list[np.ndarray],
             threshold: float = 0.8) -> tuple[int, int] | None:
    hits = find_all(screen, templates, threshold)
    return (hits[0][0], hits[0][1]) if hits else None


def find_one_scaled(screen: np.ndarray, templates: list[np.ndarray], threshold: float = 0.8,
                    scales=(1.0, 0.95, 1.05, 0.9, 1.1, 0.85, 1.15)) -> tuple[int, int] | None:
    """find_one that also tries the templates a little smaller and bigger.

    For buttons the game draws at more than one size, like a wall's Upgrade
    button (smaller while the builder panel is open). Slower, so only used there.
    """
    for s in scales:
        tpls = templates if s == 1.0 else [
            cv2.resize(t, None, fx=s, fy=s, interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
            for t in templates]
        hit = find_one(screen, tpls, threshold)
        if hit:
            return hit
    return None


def crop(screen: np.ndarray, region: tuple[int, int, int, int]) -> np.ndarray:
    x, y, w, h = region
    return screen[y:y + h, x:x + w]


def parse_number(text: str) -> int | None:
    digits = re.sub(r"[^0-9]", "", text)
    return int(digits) if digits else None


def _gray(img: np.ndarray) -> np.ndarray:
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def read_digits(img: np.ndarray, templates: "Templates", threshold: float = 0.75,
                scales=(1.0, 0.9, 1.1, 0.8, 1.25, 1.5, 1.75, 2.0),
                prefix: str = "digit") -> int | None:
    """Template-matching OCR: find every digit_0..digit_9 match, sort left to right.

    Faster and more predictable than Tesseract on a fixed game font, but it
    needs one small crop per digit (templates/digit_0.png ... digit_9.png).
    Matching is done in grayscale, since the game tints the same digits gold,
    pink or grey depending on where they are. The digits are drawn at different
    sizes on different screens (results are bigger), so the region is also tried
    shrunk by a few factors; the size whose matches score best wins.
    """
    gray = _gray(img)
    best = None
    for s in scales:
        g = gray if s == 1.0 else cv2.resize(gray, None, fx=1 / s, fy=1 / s,
                                             interpolation=cv2.INTER_AREA)
        got = _read_digits_once(g, templates, threshold, prefix)
        if got and (best is None or got[1] > best[1]):
            best = got
        if best and s == 1.0 and best[1] > 0.9:
            break  # clean read at the native size: don't look further
    return best[0] if best else None


def _read_digits_once(gray: np.ndarray, templates: "Templates", threshold: float,
                      prefix: str = "digit"):
    kept = _digit_hits(gray, templates, threshold, prefix, same_row_only=False)
    if not kept:
        return None
    kept.sort(key=lambda h: h[0])
    return int("".join(h[3] for h in kept)), sum(h[2] for h in kept) / len(kept)


def read_groups(img: np.ndarray, templates: "Templates", prefix: str = "digit",
                threshold: float = 0.75,
                scales=(1.0, 1.25, 1.4, 1.5, 1.55, 1.6, 1.65, 1.7, 1.75, 1.8, 2.0, 0.8)
                ) -> list[int]:
    """The numbers on one line, left to right, split where the digits leave a wide gap
    (a "/" or a space): "511000 / 1600000" reads [511000, 1600000]."""
    gray = _gray(img)
    best = None
    for s in scales:
        g = gray if s == 1.0 else cv2.resize(gray, None, fx=1 / s, fy=1 / s,
                                             interpolation=cv2.INTER_AREA)
        hits = _digit_hits(g, templates, threshold, prefix)
        if hits and (best is None or sum(h[2] for h in hits) > best[0]):
            best = (sum(h[2] for h in hits), hits)
    if not best:
        return []
    hits = sorted(best[1], key=lambda h: h[0])
    steps = [b[0] - a[0] for a, b in zip(hits, hits[1:])]
    if not steps:
        return [int(hits[0][3])]
    usual = sorted(steps)[len(steps) // 2]
    groups = [[hits[0]]]
    for step, h in zip(steps, hits[1:]):
        if step > usual * 1.8:
            groups.append([])
        groups[-1].append(h)
    return [int("".join(h[3] for h in g)) for g in groups]


def read_rows(img: np.ndarray, templates: "Templates", prefix: str = "digit",
              threshold: float = 0.75,
              scales=(1.0, 1.25, 1.4, 1.5, 1.55, 1.6, 1.65, 1.7, 1.75, 1.8, 2.0, 0.8)
              ) -> list[int]:
    """Every number in `img`, one per text row, top to bottom.

    For places where the rows move around: the results screen lists gold and elixir,
    plus dark elixir once it's unlocked, and the rows sit at different heights then.
    The scale whose digit matches add up to the most wins. The results digits are about
    1.6x the scouting ones, so the scales are fine around there: at 1.75 a 6 in "304 062"
    scored 0.74, just under the threshold, and the gold read 30,402.
    """
    gray = _gray(img)
    best = None
    for s in scales:
        g = gray if s == 1.0 else cv2.resize(gray, None, fx=1 / s, fy=1 / s,
                                             interpolation=cv2.INTER_AREA)
        hits = _digit_hits(g, templates, threshold, prefix)
        # Most digit-score in total, not the best average: at a small scale the "x30" on
        # a troop card matched cleanly on its own and won over the real numbers.
        if hits and (best is None or sum(h[2] for h in hits) > best[0]):
            best = (sum(h[2] for h in hits), hits)
    if not best:
        return []
    hits = sorted(best[1], key=lambda h: h[1])
    height = max(t.shape[0] for d in "0123456789" for t in templates.get(f"{prefix}_{d}"))
    rows: list[list] = []
    for h in hits:
        if rows and abs(h[1] - rows[-1][-1][1]) < height * 0.6:
            rows[-1].append(h)
        else:
            rows.append([h])
    return [int("".join(h[3] for h in sorted(r, key=lambda h: h[0]))) for r in rows
            if len(r) >= 1]


def _digit_hits(gray: np.ndarray, templates: "Templates", threshold: float, prefix: str,
                same_row_only: bool = True):
    """Digit matches (x, y, score, digit), with weaker matches on top of a better one dropped.

    "On top of" is judged by the narrower of the two digits: one gap for all digits
    (60% of the median width) was wider than the step between two 1s, so "540 116"
    lost a 1 and read 54,016.
    """
    hits = []
    for d in "0123456789":
        for t in templates.get(f"{prefix}_{d}"):
            t = _gray(t)
            for x, y, s in find_all(gray, [t], threshold, min_dist=3):
                hits.append((x, y, s, d, t.shape[1], t.shape[0]))
    hits.sort(key=lambda h: -h[2])
    kept = []
    for h in hits:
        clash = False
        for k in kept:
            gap = max(3, 0.6 * min(h[4], k[4]))
            if abs(h[0] - k[0]) < gap and (not same_row_only
                                            or abs(h[1] - k[1]) < 0.6 * min(h[5], k[5])):
                clash = True
                break
        if not clash:
            kept.append(h)
    return [h[:4] for h in kept]


def has_digit_templates(templates: "Templates", prefix: str = "digit") -> bool:
    return all(templates.has(f"{prefix}_{d}") for d in "0123456789")


def read_number(screen: np.ndarray, region: tuple[int, int, int, int],
                tesseract_cmd: str | None = None,
                templates: "Templates | None" = None,
                prefixes: tuple[str, ...] = ("digit",)) -> int | None:
    """Read a number such as '1 234 567' from a screen region. None if unreadable.

    Uses the first set of digit templates (prefix_0 .. prefix_9) that is complete,
    otherwise Tesseract.
    """
    for prefix in prefixes if templates is not None else ():
        if has_digit_templates(templates, prefix):
            return read_digits(crop(screen, region), templates, prefix=prefix)
    if pytesseract is None:
        raise RuntimeError("pytesseract is not installed (pip install pytesseract)")
    if tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
    img = crop(screen, region)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    # CoC numbers are bright with a dark outline: keep only the bright core.
    _, bw = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)
    text = pytesseract.image_to_string(
        bw, config="--psm 7 -c tessedit_char_whitelist=0123456789")
    return parse_number(text)
