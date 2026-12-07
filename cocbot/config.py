"""Load and save config.yaml."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"
VALID_STRATEGIES = {"edge_spread", "one_side"}
VALID_SIDES = {"top_left", "top_right", "bottom_left", "bottom_right", "rotate", "random"}
VALID_ROLES = {"tank", "siege", "support", "main", "hero", "spell", "cleanup"}
# Settings from older versions that no longer do anything (army costs and full-collector
# scouting were removed). Dropped on load so the next save leaves them out too.
OLD_SCOUTING_KEYS = ("min_full_collectors", "min_loot_to_cost", "dark_weight")
OLD_ARMY_KEYS = ("cost_elixir", "cost_dark")
BUILDER_DEFAULTS = {
    # The builder base army is whatever is set in the game: every card in the troop bar is
    # dropped, on a random edge, a random spacing apart (share of the edge's length).
    "spacing": [0.06, 0.14],
    "wait_after_deploy": 200,  # end the battle after this long at the latest (it ends by
                               # itself once every troop is down)
    "max_seconds": 240,        # wait this long at most for the results screen
    # End the battle once the Overall Damage % hasn't gone up for this long. 0 = never.
    "stall_seconds": 10,
    # Builder base walls, upgraded with builder base gold/elixir above the keep amounts,
    # between attacks (like the village's walls block).
    "walls": {"enabled": True, "resource": "both", "keep_gold": 1_000_000,
              "keep_elixir": 1_000_000, "max_per_cycle": 5},
    # Open the Elixir Cart (defense rewards, paid into the village's elixir) this often and
    # press Collect when it has something. 0 = never.
    "cart_every_minutes": 30,
    # When each troop bar card's ability fires (tapping its card again once deployed),
    # by card position: 0 = the hero card, 1.. = troop cards left to right. Each is
    # {when: never | deploy | after | every | star, seconds: N}. Cards not listed: never.
    "abilities": {0: {"when": "every", "seconds": 6}},
    # Where each card drops, by card position: edge (the map edge, fully zoomed out) or
    # red_line (just outside the red no-deploy line, when it shows). Cards not listed: edge.
    "placement": {},
}
# Building, hero and lab upgrades (cocbot/upgrades.py). The lists hold names the bot can
# find (templates/names/), best first; the dashboard's Upgrades tab edits them.
UPGRADE_DEFAULTS = {
    "enabled": False,
    "builders": [],          # buildings and heroes, best first
    "lab": [],               # troops and spells, best first
    "check_minutes": 30,     # look at the builder menu at least this often
    "place_new": True,       # place New buildings a Town Hall upgrade unlocks (gold or
                             # elixir only, never gems), where the game puts them
    "save_loot": True,       # no walls while a builder is free but the wanted upgrade costs
                             # more than there is (unless the storages are full)
    "rest_when_full": True,  # rest while the gold and elixir storages are full (an attack
                             # brings nothing home): until a builder is free, or
                             # max_rest_minutes
    "max_rest_minutes": 180,
}
PLACEMENT = {"edge": "Map edge", "red_line": "Red line"}
ABILITY_WHEN = {"never": "Never", "deploy": "On deploy", "after": "After N s",
                "every": "Every N s", "star": "At first star"}

@dataclass
class TroopDrop:
    slot: int
    count: int
    role: str = "main"   # tank | siege | support | main | hero | spell | cleanup
    delay: float | None = None   # spells: seconds to wait before casting (default 4)
    depth: float | None = None   # spells: 0 = at the edge, 1 = base centre


@dataclass
class Army:
    name: str
    quick_train_slot: int
    strategy: str
    side: str = "bottom_left"   # the edge one_side attacks from, rotate, or random
    troops: list[TroopDrop] = field(default_factory=list)
    # one_side damage troops: gap between spots, as a share of the edge (random in range)
    spacing: tuple[float, float] = (0.02, 0.05)
    # spells: 0 = at the edge, 1 = base centre (random in range, per spell type)
    spell_depth: tuple[float, float] = (0.60, 0.75)
    # one_side heroes: gap between their spots, as a share of the edge (random in range)
    hero_spacing: tuple[float, float] = (0.05, 0.10)
    # spells: how much deeper each later spell type lands than the one before (random)
    spell_depth_step: tuple[float, float] = (0.12, 0.18)
    # one_side: the stretch of the attacked edge each role drops on, 0 = one end, 1 = the
    # other (defaults in DROP_AREAS; an army's drop_areas overrides any of them)
    drop_areas: dict = field(default_factory=dict)

    def area(self, role: str) -> tuple[float, float]:
        return self.drop_areas.get(role, DROP_AREAS.get(role, (0.15, 0.85)))

    @classmethod
    def from_dict(cls, d: dict) -> "Army":
        strategy = d.get("strategy", "edge_spread")
        if strategy == "collector_snipe":  # removed along with full-collector scouting
            strategy = "edge_spread"
        if strategy not in VALID_STRATEGIES:
            raise ValueError(f"Army '{d.get('name')}': unknown strategy '{strategy}'. "
                             f"Use one of {sorted(VALID_STRATEGIES)}")
        return cls(
            name=d["name"],
            quick_train_slot=int(d.get("quick_train_slot", 1)),
            strategy=strategy,
            side=_side(d),
            troops=[_troop(d, t) for t in d.get("troops", [])],
            spacing=range_setting(d, "spacing", (0.02, 0.05)),
            spell_depth=range_setting(d, "spell_depth", (0.60, 0.75)),
            hero_spacing=range_setting(d, "hero_spacing", (0.05, 0.10)),
            spell_depth_step=range_setting(d, "spell_depth_step", (0.12, 0.18)),
            drop_areas=_drop_areas(d),
        )


# Where on the attacked edge each role drops (one_side), as a share of the edge's length.
# Tanks and the siege go in the middle where the troops behind them follow; damage troops
# get the widest stretch but stop short of the ends: the bottom-right edge ends inside the
# Shop button's no-tap zone, and a row of 30 Ice Golems reached it.
DROP_AREAS = {
    "tank": (0.35, 0.65),
    "siege": (0.45, 0.55),
    "support": (0.40, 0.60),
    "main": (0.15, 0.85),
    "hero": (0.30, 0.70),
}


def _drop_areas(d: dict) -> dict:
    out = {}
    for role, v in (d.get("drop_areas") or {}).items():
        if role not in DROP_AREAS:
            raise ValueError(f"Army '{d.get('name')}': drop_areas has '{role}'; use any of "
                             f"{sorted(DROP_AREAS)}")
        out[role] = range_setting({"name": d.get("name"), role: v}, role, (0.15, 0.85))
    return out


def range_setting(d: dict, key: str, default: tuple[float, float],
           top: float = 1.0) -> tuple[float, float]:
    """A number (fixed) or [low, high] (a random value in between each attack)."""
    v = d.get(key)
    if v is None:
        return default
    lo, hi = (v, v) if isinstance(v, (int, float)) else v
    lo, hi = float(lo), float(hi)
    if not (0 <= lo <= hi <= top):
        raise ValueError(f"'{d.get('name', key)}': {key} must be a number or [low, high] "
                         f"between 0 and {top:g}, low first")
    return lo, hi


def _troop(d: dict, t: dict) -> TroopDrop:
    role = t.get("role", "main")
    if role not in VALID_ROLES:
        raise ValueError(f"Army '{d.get('name')}': unknown role '{role}'. "
                         f"Use one of {sorted(VALID_ROLES)}")
    opt = lambda k: float(t[k]) if t.get(k) is not None else None  # noqa: E731
    return TroopDrop(int(t["slot"]), int(t.get("count", 1)), role, opt("delay"), opt("depth"))


def _side(d: dict) -> str:
    side = d.get("side", "bottom_left")
    if side not in VALID_SIDES:
        raise ValueError(f"Army '{d.get('name')}': unknown side '{side}'. "
                         f"Use one of {sorted(VALID_SIDES)}")
    return side


def _drop_old_keys(cfg: dict) -> None:
    for k in OLD_SCOUTING_KEYS:
        cfg.get("scouting", {}).pop(k, None)
    for a in cfg.get("armies", []):
        for k in OLD_ARMY_KEYS:
            a.pop(k, None)
        if a.get("strategy") == "collector_snipe":
            a["strategy"] = "edge_spread"


def load(path: Path = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg.setdefault("coords", {})
    cfg.setdefault("stop_after", {"walls": 0, "minutes": 0})  # 0 = keep going
    from .schedule import DEFAULTS as SCHEDULE_DEFAULTS, parse_clock
    sch = cfg.get("schedule") or {}
    cfg["schedule"] = sch
    for k, v in SCHEDULE_DEFAULTS.items():
        sch.setdefault(k, v)
    parse_clock(sch["stop_at"])      # refuse a bad time at load, not mid-run
    up = cfg.get("upgrades") or {}
    cfg["upgrades"] = up
    if "rest_when_busy" in up:          # renamed: resting now goes by full storages only
        up.setdefault("rest_when_full", up.pop("rest_when_busy"))
    for k, v in UPGRADE_DEFAULTS.items():
        up.setdefault(k, copy.deepcopy(v))
    cfg.pop("mode", None)   # an early builder base build had a mode switch: the bot now
                            # farms whichever village it is started in
    bb = cfg.setdefault("builder_base", {})
    for k, v in BUILDER_DEFAULTS.items():
        bb.setdefault(k, copy.deepcopy(v))
    for k, v in BUILDER_DEFAULTS["walls"].items():
        bb["walls"].setdefault(k, v)
    for card in list(bb["abilities"] or {}):
        ability_for(bb["abilities"], card)   # refuse a bad "when" at load, not mid-battle
    for card in list(bb["placement"] or {}):
        placement_for(bb["placement"], card)
    _drop_old_keys(cfg)
    cfg["_armies"] = [Army.from_dict(a) for a in cfg.get("armies", [])]
    if not cfg["_armies"]:
        raise ValueError("config.yaml needs at least one army under 'armies'")
    return cfg


def save(cfg: dict, path: Path = CONFIG_PATH) -> None:
    out = {k: v for k, v in cfg.items() if not k.startswith("_")}
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(out, f, sort_keys=False, allow_unicode=True)


def ability_for(abilities: dict, card: int) -> tuple[str, float]:
    """(when, seconds) for a builder base card; keys may be ints or strings (YAML)."""
    a = abilities.get(card, abilities.get(str(card))) or {}
    when = a.get("when", "never") if isinstance(a, dict) else str(a)
    if when not in ABILITY_WHEN:
        raise ValueError(f"builder_base.abilities card {card}: unknown when '{when}'. "
                         f"Use one of {list(ABILITY_WHEN)}")
    secs = float(a.get("seconds", 0) or 0) if isinstance(a, dict) else 0.0
    return when, max(0.0, secs)


def placement_for(placement: dict, card: int) -> str:
    """edge | red_line for a builder base card; keys may be ints or strings (YAML)."""
    where = str((placement or {}).get(card, (placement or {}).get(str(card))) or "edge")
    if where not in PLACEMENT:
        raise ValueError(f"builder_base.placement card {card}: unknown '{where}'. "
                         f"Use one of {list(PLACEMENT)}")
    return where


# The army choice that reads the troop bar instead of using a preset: every card is
# dropped (troops as main, siege machine as siege, heroes, spells) until it goes grey, so
# it keeps working when army camps grow. Strategy and side: detect_army in config.yaml.
DETECT = "Detect (troop bar)"


def detect_army(cfg: dict) -> Army:
    d = cfg.get("detect_army") or {}
    strategy = d.get("strategy", "one_side")
    if strategy not in VALID_STRATEGIES:
        strategy = "one_side"
    return Army(DETECT, 1, strategy, side=d.get("side", "random"), troops=[])


def army_names(cfg: dict) -> list[str]:
    """Every army to pick from: Detect, then the presets."""
    return [DETECT] + [a.name for a in cfg["_armies"]]


def active_army(cfg: dict) -> Army:
    name = cfg.get("active_army")
    if name == DETECT:
        return detect_army(cfg)
    for a in cfg["_armies"]:
        if a.name == name:
            return a
    return cfg["_armies"][0]


# -- army editing (the dashboard's army maker) --------------------------------------------
def save_army(cfg: dict, old_name: str | None, army: dict) -> Army:
    """Add an army, or replace the one called `old_name`, in cfg (call under the cfg lock).

    Keys the editor doesn't show (spacing, spell_depth, a spell's delay...) are kept from
    the army being replaced. Raises ValueError for anything Army.from_dict refuses or a
    name that's taken, and then leaves cfg alone."""
    name = str(army.get("name", "")).strip()
    if not name:
        raise ValueError("Give the army a name")
    if name == DETECT:
        raise ValueError(f"'{DETECT}' is the troop bar choice; give the army another name")
    if name != old_name and any(a.get("name") == name for a in cfg.get("armies", [])):
        raise ValueError(f"There is already an army called '{name}'")
    armies = cfg.setdefault("armies", [])
    idx = next((i for i, a in enumerate(armies) if a.get("name") == old_name), None)
    merged = dict(armies[idx]) if idx is not None else {"quick_train_slot": 1}
    merged.update({k: v for k, v in army.items() if k != "troops"}, name=name)
    if merged.get("strategy") != "one_side":
        merged.pop("side", None)
    old_troops = {t.get("slot"): t for t in (armies[idx].get("troops", []) if idx is not None else [])}
    troops = []
    for t in army.get("troops", []):
        keep = {k: v for k, v in old_troops.get(t.get("slot"), {}).items()
                if k in ("delay", "depth") and t.get("role") == "spell"}
        row = {"slot": int(t["slot"]), "count": int(t["count"]), "role": t.get("role", "main")}
        row.update(keep)
        if t.get("name"):
            row["name"] = str(t["name"])
        troops.append(row)
    if not troops:
        raise ValueError("Add at least one troop")
    slots = [t["slot"] for t in troops]
    if len(set(slots)) != len(slots):
        raise ValueError("Two troops use the same slot")
    merged["troops"] = troops
    parsed = Army.from_dict(merged)          # raises on a bad strategy, side or role
    if idx is None:
        armies.append(merged)
    else:
        armies[idx] = merged
    if old_name and cfg.get("active_army") == old_name:
        cfg["active_army"] = name
    cfg["_armies"] = [Army.from_dict(a) for a in armies]
    return parsed


def delete_army(cfg: dict, name: str) -> None:
    armies = cfg.get("armies", [])
    if len(armies) <= 1:
        raise ValueError("Keep at least one army")
    cfg["armies"] = [a for a in armies if a.get("name") != name]
    cfg["_armies"] = [Army.from_dict(a) for a in cfg["armies"]]
    if cfg.get("active_army") == name:
        cfg["active_army"] = cfg["armies"][0]["name"]
