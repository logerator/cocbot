"""Attack strategies: turn an army into a list of drop actions.

Planning is pure (`plan_attack` returns DropStep objects) and execution
(`execute`) just replays the plan with clicks at fixed timing. That split
lets you unit test a strategy and preview it without a device.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass

from .config import Army, TroopDrop
from .coords import Coords

log = logging.getLogger(__name__)
Point = tuple[int, int]
# Default wait after each drop tap, picked at random in this range (battle.tap_interval).
TAP_INTERVAL = (0.1, 0.2)
# Drop order. Heroes go in behind the troops, spells last (after their own delay, once
# the troops have walked in).
ROLE_ORDER = {"tank": 0, "siege": 1, "support": 2, "main": 3, "hero": 4, "cleanup": 5,
              "spell": 6}
SPELL_DELAY = 4.0      # s before each spell step: time for the troops to reach the base
# The first spell type lands a random depth in the army's spell_depth range (default
# 60-75% of the way from the edge to the centre). Each later type (freeze after rage)
# lands a random spell_depth_step deeper, so freezes are always past the rages.
SPELL_DEPTH_MAX = 0.92
# Each spell spot is nudged a little at random so they don't sit in a straight line:
# up to this share of the edge-to-centre distance deeper/shallower...
SPELL_JITTER_DEPTH = 0.03
# ...and up to this share of the edge's length sideways.
SPELL_JITTER_SIDE = 0.03
# One_side spells spread over this share of the edge's length, at whatever depth: deep in
# the base the edge pulled toward the centre gets short, and the spells bunched up there.
SPELL_SPREAD = 0.7
SPELL_SPREAD_STEP = 0.25  # each later spell type sits closer together (freezes: 0.45)
SPELL_SPREAD_MIN = 0.3
# side: rotate goes round the base, one edge per attack; side: random picks any edge.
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


def _pick(rng: random.Random, span: tuple[float, float]) -> float:
    lo, hi = span
    return lo if hi <= lo else rng.uniform(lo, hi)


def spaced_points(a: Point, b: Point, n: int, gap: tuple[float, float],
                  rng: random.Random, margin: float = 0.05) -> list[Point]:
    """Up to n spots along a-b around its middle, each a random `gap` share of the edge's
    length from the last. Stops once the row would pass the outer margin."""
    if n <= 0:
        return []
    ts = [0.0]
    for _ in range(n - 1):
        ts.append(ts[-1] + _pick(rng, gap))
    while len(ts) > 1 and ts[-1] - ts[0] > 1 - 2 * margin:
        ts.pop()
    start = 0.5 - (ts[-1] - ts[0]) / 2
    return [(round(a[0] + (b[0] - a[0]) * (start + t)), round(a[1] + (b[1] - a[1]) * (start + t)))
            for t in ts]


def _spell_steps(spells: list[TroopDrop], coords: Coords, edges: list[str],
                 depth_range: tuple[float, float], rng: random.Random,
                 depth_step: tuple[float, float] = (0.12, 0.18)) -> list[DropStep]:
    """Cast each spell type a little inside the base from the attacked edge(s), where the
    troops will be by then: rage/heal on them, freeze on what they're hitting. Without
    reading the base, "where the troops walk in" is the best place the bot knows."""
    steps, c = [], coords.centre()
    depth = None
    for k, t in enumerate(spells):
        if t.depth is not None:
            depth = t.depth
        elif depth is None:
            depth = _pick(rng, depth_range)
        else:
            depth = min(SPELL_DEPTH_MAX, depth + _pick(rng, depth_step))
        pts = []
        for e in edges:
            a, b = coords.edge(e)
            mid = ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2)
            m = _toward(mid, c, depth)
            if len(edges) > 1:   # edge_spread: one spot inside each edge
                pts.append(_jitter(coords, m, a, b, mid, c, rng))
                continue
            # one spot per spell along a line parallel to the edge, SPELL_SPREAD of its length
            spread = max(SPELL_SPREAD_MIN, SPELL_SPREAD - SPELL_SPREAD_STEP * k)
            hx, hy = (b[0] - a[0]) * spread / 2, (b[1] - a[1]) * spread / 2
            line = [_on_screen(coords, (round(m[0] - hx), round(m[1] - hy))),
                    _on_screen(coords, (round(m[0] + hx), round(m[1] + hy)))]
            pts += [_jitter(coords, p, a, b, mid, c, rng)
                    for p in points_on_edge(*line, max(1, t.count), margin=0.0)]
        steps.append(DropStep(t.slot, _spread(t, pts), pause_after=0.3,
                              pause_before=t.delay if t.delay is not None else SPELL_DELAY))
    return steps


def _jitter(coords: Coords, p: Point, a: Point, b: Point, mid: Point, c: Point,
            rng: random.Random) -> Point:
    """Nudge a spell spot a little toward/away from the centre and along the edge."""
    d = rng.uniform(-SPELL_JITTER_DEPTH, SPELL_JITTER_DEPTH)
    sd = rng.uniform(-SPELL_JITTER_SIDE, SPELL_JITTER_SIDE)
    x = p[0] + (c[0] - mid[0]) * d + (b[0] - a[0]) * sd
    y = p[1] + (c[1] - mid[1]) * d + (b[1] - a[1]) * sd
    return _on_screen(coords, (round(x), round(y)))


def _on_screen(coords: Coords, p: Point) -> Point:
    """Keep a spell spot on the battlefield: off the screen edges and above the troop bar."""
    x0, y0 = coords.scale(40, 60)
    x1, y1 = coords.scale(1560, 760)
    return min(max(p[0], x0), x1), min(max(p[1], y0), y1)


def side_for(army: Army, attack_no: int, rng: random.Random | None = None) -> str:
    """The edge one_side attacks from: the army's side, the next one round the base
    (rotate) or any of the four (random)."""
    if army.side == "rotate":
        return ROTATION[attack_no % len(ROTATION)]
    if army.side == "random":
        return (rng or random).choice(ROTATION)
    return army.side


# -- strategies --------------------------------------------------------------------
EDGE_NAMES = ["top_left", "top_right", "bottom_left", "bottom_right"]


def plan_edge_spread(army: Army, coords: Coords, side: str, rng: random.Random,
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
                                EDGE_NAMES, army.spell_depth, rng,
                                army.spell_depth_step)


def plan_one_side(army: Army, coords: Coords, side: str, rng: random.Random,
                  hero_ability_after: float = 1.0) -> list[DropStep]:
    """Tanks first on the given edge, then siege, support, damage and heroes behind them,
    cleanup on the other edges, and the spells a few seconds later on the way in. Damage
    troops get a spot each, a random `spacing` apart, so no two attacks line up the same."""
    edge = side
    a, b = coords.edge(edge)
    steps = []
    heroes = [t for t in army.troops if t.role == "hero"]
    # Heroes each get their own spot along the edge, a random hero_spacing apart.
    hero_spots = iter(spaced_points(a, b, len(heroes), army.hero_spacing, rng))
    for t in _ordered(army):
        if t.role == "spell":
            continue
        if t.role == "siege":
            steps.append(DropStep(t.slot, [(points_on_edge(a, b, 1)[0], t.count)],
                                  pause_after=1.0))
            continue
        if t.role == "hero":
            steps.append(DropStep(t.slot, [(next(hero_spots), t.count)], pause_after=0.3,
                                  ability_after=hero_ability_after))
            continue
        if t.role == "tank":
            pts, pause = points_on_edge(a, b, 3, margin=0.35), 3.0
        elif t.role == "support":
            pts, pause = points_on_edge(a, b, 2, margin=0.4), 1.0
        elif t.role == "cleanup":
            pts, pause = [p for e in EDGE_NAMES if e != edge
                          for p in points_on_edge(*coords.edge(e), 2)], 0.5
        else:
            pts, pause = spaced_points(a, b, t.count, army.spacing, rng), 0.5
        steps.append(DropStep(t.slot, _spread(t, pts), pause_after=pause))
    return steps + _spell_steps([t for t in _ordered(army) if t.role == "spell"], coords,
                                [edge], army.spell_depth, rng,
                                army.spell_depth_step)


STRATEGIES = {
    "edge_spread": plan_edge_spread,
    "one_side": plan_one_side,
}


def plan_attack(army: Army, coords: Coords, attack_no: int = 0,
                hero_ability_after: float = 1.0, side: str | None = None,
                rng: random.Random | None = None) -> list[DropStep]:
    """attack_no counts this army's attacks (side: rotate picks the edge from it). Pass
    `side` to use an edge already picked (side: random), and `rng` for repeatable plans."""
    rng = rng or random.Random()
    side = side or side_for(army, attack_no, rng)
    return STRATEGIES[army.strategy](army, coords, side, rng, hero_ability_after)


def execute(device, coords: Coords, steps: list[DropStep], stop=None,
            tap_interval: tuple[float, float] = TAP_INTERVAL,
            rng: random.Random | None = None) -> int:
    """Replay a plan. Each drop tap is followed by a wait picked at random in
    tap_interval. Returns how many units were dropped."""
    rng = rng or random.Random()
    dropped = 0
    for step in steps:
        if stop is not None and stop.is_set():
            break
        time.sleep(step.pause_before)
        device.tap(*coords.troop_slot(step.slot), wait=0.2)
        for point, n in step.drops:
            log.debug("drop %d at %d,%d", n, point[0], point[1])
            for _ in range(n):
                device.tap_many(point[0], point[1], 1, gap=_pick(rng, tap_interval))
            dropped += n
        if step.ability_after is not None:
            # Tapping a deployed hero's card again fires its ability.
            time.sleep(step.ability_after)
            device.tap(*coords.troop_slot(step.slot), wait=0.2)
        time.sleep(step.pause_after)
    return dropped
