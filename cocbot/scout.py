"""Base evaluation: is this base worth attacking?

The decision is a pure function (`evaluate`) so it can be unit tested and
tuned without a game running. `read_base` does the computer-vision part.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .coords import Coords
from .vision import Templates, read_number


@dataclass
class BaseInfo:
    gold: int
    elixir: int
    dark: int


@dataclass
class Verdict:
    attack: bool
    reason: str


def evaluate(base: BaseInfo, s: dict) -> Verdict:
    """Attack when the available loot passes every minimum in config.yaml."""
    if base.gold < s.get("min_gold", 0):
        return Verdict(False, f"gold {base.gold:,} < {s['min_gold']:,}")
    if base.elixir < s.get("min_elixir", 0):
        return Verdict(False, f"elixir {base.elixir:,} < {s['min_elixir']:,}")
    if base.dark < s.get("min_dark", 0):
        return Verdict(False, f"dark {base.dark:,} < {s['min_dark']:,}")
    return Verdict(True, "loot is above every minimum")


def read_base(screen: np.ndarray, coords: Coords, templates: Templates,
              tesseract_cmd: str | None = None) -> BaseInfo:
    """Read the available loot shown while scouting.

    Uses scout_digit_* (cut from real scouting screens, shipped in templates/) before
    any general digit_* set or Tesseract, which misread these small, often grey numbers.
    """
    def num(region: str) -> int:
        return read_number(screen, coords.r(region), tesseract_cmd, templates,
                           prefixes=("scout_digit", "digit")) or 0

    return BaseInfo(num("scout_gold"), num("scout_elixir"), num("scout_dark"))
