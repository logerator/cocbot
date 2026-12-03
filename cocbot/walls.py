"""Spend excess gold/elixir on walls through the builder menu."""
from __future__ import annotations

import logging

from .coords import Coords
from .loot import Loot
from .vision import Templates, find_one, read_number

log = logging.getLogger(__name__)


def resources_to_use(gold: int, elixir: int, w: dict) -> list[str]:
    """Which resources are above their keep-threshold and allowed by config."""
    allowed = {"gold": ["gold"], "elixir": ["elixir"]}.get(w.get("resource", "both"),
                                                          ["gold", "elixir"])
    out = []
    if "gold" in allowed and gold > w.get("keep_gold", 0):
        out.append("gold")
    if "elixir" in allowed and elixir > w.get("keep_elixir", 0):
        out.append("elixir")
    return out


class WallUpgrader:
    def __init__(self, device, coords: Coords, templates: Templates, cfg: dict):
        self.d = device
        self.c = coords
        self.t = templates
        self.cfg = cfg

    def _storage(self) -> Loot:
        img = self.d.screenshot()
        tess = self.cfg["connection"].get("tesseract_cmd")
        n = lambda r: read_number(img, self.c.r(r), tess, self.t) or 0  # noqa: E731
        return Loot(n("home_gold"), n("home_elixir"), n("home_dark"))

    def _open_wall(self, thr: float) -> bool:
        """Open the builder menu and tap the first 'Wall' entry. Scrolls if needed.

        Only scrolls and closes once the menu is confirmed open: its close X
        sits over the gold bar on the village screen, which opens the Shop.
        """
        self.d.tap(*self.c.p("builder_button"), wait=0.8)
        if not find_one(self.d.screenshot(), self.t.get("builder_window"), thr):
            log.info("Builder menu didn't open (or builder_window.png is missing)")
            return False
        for _ in range(4):
            hit = find_one(self.d.screenshot(), self.t.get("builder_wall_entry"), thr)
            if hit:
                self.d.tap(*hit, wait=0.8)
                return True
            # plain fixed scroll of the builder list, from lower to upper in the panel
            x, y = self.c.p("builder_list")
            dy = self.c.scale(0, 250)[1]
            self.d.swipe(x, y + dy, x, y - dy, ms=500, wait=0.6)
        if find_one(self.d.screenshot(), self.t.get("builder_window"), thr):
            self.d.tap(*self.c.p("builder_close"), wait=0.5, allow=True)
        return False

    def run(self, on_upgrade=None, stop=None) -> int:
        """Upgrade walls until storages drop to the keep thresholds. Returns count."""
        w = self.cfg["walls"]
        thr = self.cfg["scouting"].get("match_threshold", 0.8)
        done = 0
        while done < w.get("max_per_cycle", 5):
            if stop is not None and stop.is_set():
                break
            before = self._storage()
            use = resources_to_use(before.gold, before.elixir, w)
            if not use:
                break
            if not self._open_wall(thr):
                log.info("No wall found in builder menu (all builders busy or walls maxed?)")
                break
            screen = self.d.screenshot()
            btn = None
            for res in use:
                btn = find_one(screen, self.t.get(f"btn_upgrade_{res}"), thr)
                if btn:
                    break
            if btn is None and not any(self.t.has(f"btn_upgrade_{r}") for r in use):
                btn = self.c.p("upgrade_button")  # no templates yet: the usual spot
            if not btn:
                log.info("No affordable wall upgrade button found")
                break  # the wall just stays selected; go_home doesn't mind
            self.d.tap(*btn, wait=0.8)
            self.d.tap(*self.c.p("upgrade_confirm"), wait=1.0)
            after = self._storage()
            cost = before - after
            if cost.gold <= 0 and cost.elixir <= 0:
                log.info("Wall upgrade did not go through (storage unchanged)")
                break
            done += 1
            if on_upgrade:
                on_upgrade(Loot(max(cost.gold, 0), max(cost.elixir, 0), 0))
        return done
