"""Attack strategies: turn an army + scouted base into a list of drop actions.

Planning is pure (`plan_attack` returns DropStep objects) and execution
(`execute`) just replays the plan with ADB taps at fixed timing. That split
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


def nearest_on_segment(p: Point, a: Point, b: Point) -> tuple[Point, float]:
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy or 1
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    q = (round(ax + dx * t), round(ay + dy * t))
    return q, (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2


def nearest_edge_point(p: Point, coords: Coords, edges: list[str]) -> tuple[str, Point]:
    best = None
    for name in edges:
        q, d = nearest_on_segment(p, *coords.edge(name))
        if best is None or d < best[2]:
            best = (name, q, d)
    return best[0], best[1]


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


def plan_edge_spread(army: Army, coords: Coords, targets: list[Point]) -> list[DropStep]:
    """Every troop spread evenly around all four edges. Good for dead bases."""
    steps = []
    for t in sorted(army.troops, key=lambda t: ROLE_ORDER.get(t.role, 2)):
        pts = []
        per_edge = max(1, min(8, t.count // 4))
        for e in EDGE_NAMES:
            pts += points_on_edge(*coords.edge(e), per_edge)
        steps.append(DropStep(t.slot, _spread(t, pts), pause_after=0.5))
    return steps


def plan_one_side(army: Army, coords: Coords, targets: list[Point]) -> list[DropStep]:
    """Tanks first on one edge, then support and damage behind them.

    The edge is the one closest to the most full collectors, so the push goes
    through the loot.
    """
    votes = {e: 0 for e in EDGE_NAMES}
    for p in targets:
        votes[nearest_edge_point(p, coords, EDGE_NAMES)[0]] += 1
    edge = max(EDGE_NAMES, key=lambda e: votes[e])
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


def plan_collector_snipe(army: Army, coords: Coords, targets: list[Point]) -> list[DropStep]:
    """Drop small groups on the edge point nearest to each full collector.

    Goblins and barbarians go straight for the closest building, which is the
    collector when it sits on the outside of the base.
    """
    if not targets:
        return plan_edge_spread(army, coords, targets)
    snipe_pts = [nearest_edge_point(p, coords, EDGE_NAMES)[1] for p in targets]
    steps = []
    for t in sorted(army.troops, key=lambda t: ROLE_ORDER.get(t.role, 2)):
        if t.role == "cleanup":
            pts = [p for e in EDGE_NAMES for p in points_on_edge(*coords.edge(e), 2)]
        else:
            pts = snipe_pts
        steps.append(DropStep(t.slot, _spread(t, pts), pause_after=0.5))
    return steps


STRATEGIES = {
    "edge_spread": plan_edge_spread,
    "one_side": plan_one_side,
    "collector_snipe": plan_collector_snipe,
}


def plan_attack(army: Army, coords: Coords, targets: list[Point]) -> list[DropStep]:
    return STRATEGIES[army.strategy](army, coords, targets)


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
