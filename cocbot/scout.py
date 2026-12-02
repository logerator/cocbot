"""Base evaluation: is this base worth attacking with the current army?

The decision is a pure function (`evaluate`) so it can be unit tested and
tuned without a game running. `read_base` does the computer-vision part.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .config import Army
from .coords import Coords
from .vision import Templates, find_all, read_number

COLLECTOR_TEMPLATES = ("collector_gold_full", "collector_elixir_full", "drill_full")


@dataclass
class BaseInfo:
    gold: int
    elixir: int
    dark: int
    # (x, y, kind) of every collector that looks full
    full_collectors: list[tuple[int, int, str]] = field(default_factory=list)

    @property
    def collector_count(self) -> int:
        return len(self.full_collectors)


@dataclass
class Verdict:
    attack: bool
    score: float
    reason: str


def army_cost_value(army: Army, dark_weight: float) -> float:
    return army.cost_elixir + army.cost_dark * dark_weight


def evaluate(base: BaseInfo, army: Army, s: dict) -> Verdict:
    """Decide whether to attack.

    score = loot value / army cost, where loot value = gold + elixir +
    dark * dark_weight. A base must pass every minimum to be attacked;
    the score is reported so the dashboard log shows why bases are skipped.
    """
    dw = float(s.get("dark_weight", 100))
    value = base.gold + base.elixir + base.dark * dw
    cost = max(army_cost_value(army, dw), 1.0)
    score = value / cost

    if base.gold < s.get("min_gold", 0):
        return Verdict(False, score, f"gold {base.gold:,} < {s['min_gold']:,}")
    if base.elixir < s.get("min_elixir", 0):
        return Verdict(False, score, f"elixir {base.elixir:,} < {s['min_elixir']:,}")
    if base.dark < s.get("min_dark", 0):
        return Verdict(False, score, f"dark {base.dark:,} < {s['min_dark']:,}")
    if base.collector_count < s.get("min_full_collectors", 0):
        return Verdict(False, score,
                       f"{base.collector_count} full collectors < {s['min_full_collectors']}")
    if score < s.get("min_loot_to_cost", 0):
        return Verdict(False, score, f"loot/cost {score:.1f} < {s['min_loot_to_cost']}")
    return Verdict(True, score, f"loot/cost {score:.1f}, {base.collector_count} full collectors")


def read_base(screen: np.ndarray, coords: Coords, templates: Templates,
              threshold: float, tesseract_cmd: str | None = None) -> BaseInfo:
    """Read available loot (OCR) and find full collectors (template matching)."""
    def num(region: str) -> int:
        return read_number(screen, coords.r(region), tesseract_cmd, templates) or 0

    collectors: list[tuple[int, int, str]] = []
    # Ignore the loot panel at the top-left and the button bar at the bottom.
    h, w = screen.shape[:2]
    bottom = int(h * 0.86)
    panel_x, panel_y = int(w * 0.19), int(h * 0.29)
    hits = []
    for name in COLLECTOR_TEMPLATES:
        for x, y, score in find_all(screen[:bottom], templates.get(name), threshold):
            if not (x < panel_x and y < panel_y):
                hits.append((score, x, y, name))
    # One building can weakly match several collector types: keep the best per spot.
    for score, x, y, name in sorted(hits, reverse=True):
        if all((x - cx) ** 2 + (y - cy) ** 2 >= 30 ** 2 for cx, cy, _ in collectors):
            collectors.append((x, y, name))
    return BaseInfo(num("scout_gold"), num("scout_elixir"), num("scout_dark"), collectors)
