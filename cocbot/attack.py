"""Attack strategies: turn an army into a list of drop actions.

Planning is pure (`plan_attack` returns DropStep objects) and execution
(`execute`) just replays the plan with clicks at fixed timing. That split
lets you unit test a strategy and preview it without a device.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from .config import Army, TroopDrop
from .coords import Coords

Point = tuple[int, int]
ROLE_ORDER = {"tank": 0, "support": 1, "main": 2, "cleanup": 3}


@dataclass
class DropStep:
    slot: int                       # troop bar slot to select
    drops: list[tuple[Point, int]]  # (point, how many units to drop there)
    pause_after: float = 0.0        # fixed wait before the next step


# -- geometry ------------------------------------------------------------------
def points_on_edge(a: Point, b: Point, n: int, margin: float = 0.1) -> list[Point]:
    """n evenly spaced points along segment a-b, skipping the outer margin."""
    if n <= 0:
        return []
    if n == 1:
        return [((a[0] + b[0]) // 2, (a[1] + b[1]) // 2)]
    out = []
    for i in range(n):
        t = margin + (1 - 2 * margin) * i / (n - 1)
        out.append((round(a[0] + (b[0] - a[0]) * t), round(a[1] + (b[1] - a[1]) * t)))
    return out


def split(count: int, parts: int) -> list[int]:
    """Split count into `parts` near-equal integers (largest first)."""
    if parts <= 0:
        return []
    base, extra = divmod(count, parts)
    return [base + (1 if i < extra else 0) for i in range(parts)]


def _spread(troop: TroopDrop, points: list[Point]) -> list[tuple[Point, int]]:
    return [(p, n) for p, n in zip(points, split(troop.count, len(points))) if n > 0]


# -- strategies --------------------------------------------------------------------
EDGE_NAMES = ["top_left", "top_right", "bottom_left", "bottom_right"]


def plan_edge_spread(army: Army, coords: Coords) -> list[DropStep]:
    """Every troop spread evenly around all four edges. Good for dead bases."""
    steps = []
    for t in sorted(army.troops, key=lambda t: ROLE_ORDER.get(t.role, 2)):
        pts = []
        per_edge = max(1, min(8, t.count // 4))
        for e in EDGE_NAMES:
            pts += points_on_edge(*coords.edge(e), per_edge)
        steps.append(DropStep(t.slot, _spread(t, pts), pause_after=0.5))
    return steps


def plan_one_side(army: Army, coords: Coords) -> list[DropStep]:
    """Tanks first on one edge (the army's `side`), then support and damage behind them."""
    edge = army.side
    a, b = coords.edge(edge)
    steps = []
    for t in sorted(army.troops, key=lambda t: ROLE_ORDER.get(t.role, 2)):
        if t.role == "tank":
            pts, pause = points_on_edge(a, b, 3, margin=0.35), 3.0
        elif t.role == "support":
            pts, pause = points_on_edge(a, b, 2, margin=0.4), 1.0
        elif t.role == "cleanup":
            pts, pause = [p for e in EDGE_NAMES if e != edge
                          for p in points_on_edge(*coords.edge(e), 2)], 0.5
        else:
            pts, pause = points_on_edge(a, b, 6, margin=0.2), 0.5
        steps.append(DropStep(t.slot, _spread(t, pts), pause_after=pause))
    return steps


STRATEGIES = {
    "edge_spread": plan_edge_spread,
    "one_side": plan_one_side,
}


def plan_attack(army: Army, coords: Coords) -> list[DropStep]:
    return STRATEGIES[army.strategy](army, coords)


def execute(device, coords: Coords, steps: list[DropStep], stop=None) -> int:
    """Replay a plan. Returns how many units were dropped."""
    dropped = 0
    for step in steps:
        if stop is not None and stop.is_set():
            break
        device.tap(*coords.troop_slot(step.slot), wait=0.2)
        for point, n in step.drops:
            device.tap_many(point[0], point[1], n)
            dropped += n
        time.sleep(step.pause_after)
    return dropped
