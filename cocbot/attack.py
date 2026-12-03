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
# Drop order. Heroes go in behind the troops, spells last (after their own delay, once
# the troops have walked in).
ROLE_ORDER = {"tank": 0, "siege": 1, "support": 2, "main": 3, "hero": 4, "cleanup": 5,
              "spell": 6}
SPELL_DELAY = 4.0      # s before each spell step: time for the troops to reach the base
# logan's first real run: spells at 0.3 landed too close to the edge and too bunched up.
SPELL_DEPTH = 0.6      # first spell: 60% of the way from the edge to the centre
SPELL_DEPTH_STEP = 0.25  # each later spell type (freeze after rage) lands deeper
SPELL_DEPTH_MAX = 0.9
# One_side spells spread over this share of the edge's length, at whatever depth: deep in
# the base the edge pulled toward the centre gets short, and the spells bunched up there.
SPELL_SPREAD = 0.7
SPELL_SPREAD_STEP = 0.25  # each later spell type sits closer together (freezes: 0.45)
SPELL_SPREAD_MIN = 0.3
# side: rotate goes round the base, one edge per attack.
ROTATION = ["bottom_left", "top_left", "top_right", "bottom_right"]


@dataclass
class DropStep:
    slot: int                       # troop bar slot to select
    drops: list[tuple[Point, int]]  # (point, how many units to drop there)
    pause_after: float = 0.0        # fixed wait before the next step
    pause_before: float = 0.0       # fixed wait before this step (spells)
    ability_after: float | None = None  # heroes: tap the card again this long after dropping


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


def _toward(p: Point, c: Point, t: float) -> Point:
    return round(p[0] + (c[0] - p[0]) * t), round(p[1] + (c[1] - p[1]) * t)


def _ordered(army: Army) -> list[TroopDrop]:
    return sorted(army.troops, key=lambda t: ROLE_ORDER.get(t.role, 3))


def _spell_steps(spells: list[TroopDrop], coords: Coords, edges: list[str]) -> list[DropStep]:
    """Cast each spell type a little inside the base from the attacked edge(s), where the
    troops will be by then: rage/heal on them, freeze on what they're hitting. Without
    reading the base, "where the troops walk in" is the best place the bot knows."""
    steps, c = [], coords.centre()
    for k, t in enumerate(spells):
        depth = (t.depth if t.depth is not None
                 else min(SPELL_DEPTH_MAX, SPELL_DEPTH + SPELL_DEPTH_STEP * k))
        pts = []
        for e in edges:
            a, b = coords.edge(e)
            m = _toward(((a[0] + b[0]) // 2, (a[1] + b[1]) // 2), c, depth)
            if len(edges) > 1:   # edge_spread: one spot inside each edge
                pts.append(m)
                continue
            # one spot per spell along a line parallel to the edge, SPELL_SPREAD of its length
            spread = max(SPELL_SPREAD_MIN, SPELL_SPREAD - SPELL_SPREAD_STEP * k)
            hx, hy = (b[0] - a[0]) * spread / 2, (b[1] - a[1]) * spread / 2
            line = [_on_screen(coords, (round(m[0] - hx), round(m[1] - hy))),
                    _on_screen(coords, (round(m[0] + hx), round(m[1] + hy)))]
            pts += points_on_edge(*line, max(1, t.count), margin=0.0)
        steps.append(DropStep(t.slot, _spread(t, pts), pause_after=0.3,
                              pause_before=t.delay if t.delay is not None else SPELL_DELAY))
    return steps


def _on_screen(coords: Coords, p: Point) -> Point:
    """Keep a spell spot on the battlefield: off the screen edges and above the troop bar."""
    x0, y0 = coords.scale(40, 60)
    x1, y1 = coords.scale(1560, 760)
    return min(max(p[0], x0), x1), min(max(p[1], y0), y1)


def side_for(army: Army, attack_no: int) -> str:
    """The edge one_side attacks from: the army's side, or the next one round the base."""
    return ROTATION[attack_no % len(ROTATION)] if army.side == "rotate" else army.side


# -- strategies --------------------------------------------------------------------
EDGE_NAMES = ["top_left", "top_right", "bottom_left", "bottom_right"]


def plan_edge_spread(army: Army, coords: Coords, attack_no: int = 0,
                     hero_ability_after: float = 1.0) -> list[DropStep]:
    """Every troop spread evenly around all four edges. Good for dead bases. Each hero gets
    its own edge; spells go just inside every edge."""
    steps, heroes = [], 0
    for t in _ordered(army):
        if t.role == "spell":
            continue
        if t.role == "hero":
            a, b = coords.edge(EDGE_NAMES[heroes % len(EDGE_NAMES)])
            heroes += 1
            steps.append(DropStep(t.slot, [(points_on_edge(a, b, 1)[0], t.count)],
                                  pause_after=0.3, ability_after=hero_ability_after))
            continue
        pts = []
        per_edge = max(1, min(8, t.count // 4))
        for e in EDGE_NAMES:
            pts += points_on_edge(*coords.edge(e), per_edge)
        steps.append(DropStep(t.slot, _spread(t, pts), pause_after=0.5))
    return steps + _spell_steps([t for t in _ordered(army) if t.role == "spell"], coords,
                                EDGE_NAMES)


def plan_one_side(army: Army, coords: Coords, attack_no: int = 0,
                  hero_ability_after: float = 1.0) -> list[DropStep]:
    """Tanks first on one edge (the army's `side`, or a new one each attack with rotate),
    then siege, support, damage and heroes behind them, cleanup on the other edges, and
    the spells a few seconds later on the way in."""
    edge = side_for(army, attack_no)
    a, b = coords.edge(edge)
    steps = []
    for t in _ordered(army):
        if t.role == "spell":
            continue
        if t.role in ("siege", "hero"):
            steps.append(DropStep(t.slot, [(points_on_edge(a, b, 1)[0], t.count)],
                                  pause_after=1.0 if t.role == "siege" else 0.3,
                                  ability_after=hero_ability_after if t.role == "hero" else None))
            continue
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
    return steps + _spell_steps([t for t in _ordered(army) if t.role == "spell"], coords,
                                [edge])


STRATEGIES = {
    "edge_spread": plan_edge_spread,
    "one_side": plan_one_side,
}


def plan_attack(army: Army, coords: Coords, attack_no: int = 0,
                hero_ability_after: float = 1.0) -> list[DropStep]:
    """attack_no counts this army's attacks (side: rotate picks the edge from it)."""
    return STRATEGIES[army.strategy](army, coords, attack_no, hero_ability_after)


def execute(device, coords: Coords, steps: list[DropStep], stop=None) -> int:
    """Replay a plan. Returns how many units were dropped."""
    dropped = 0
    for step in steps:
        if stop is not None and stop.is_set():
            break
        time.sleep(step.pause_before)
        device.tap(*coords.troop_slot(step.slot), wait=0.2)
        for point, n in step.drops:
            device.tap_many(point[0], point[1], n)
            dropped += n
        if step.ability_after is not None:
            # Tapping a deployed hero's card again fires its ability.
            time.sleep(step.ability_after)
            device.tap(*coords.troop_slot(step.slot), wait=0.2)
        time.sleep(step.pause_after)
    return dropped
