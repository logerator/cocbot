"""Spend excess gold/elixir on walls through the builder menu."""
from __future__ import annotations

import logging

from .coords import Coords
from .loot import Loot
from .vision import Templates, find_all, find_one, find_one_scaled, read_number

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
    def __init__(self, device, coords: Coords, templates: Templates, cfg: dict, note=None):
        self.d = device
        self.c = coords
        self.t = templates
        self.cfg = cfg
        self._note = note

    def note(self, msg: str) -> None:
        """Tell the dashboard (and the log) why walls stopped."""
        log.warning(msg)  # warning so it also shows in the console, not only the dashboard
        if self._note:
            self._note(msg)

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
        for _ in range(2):  # a tap right after a screen change is sometimes ignored
            self.d.tap(*self.c.p("builder_button"), wait=0.8)
            if find_one(self.d.screenshot(), self.t.get("builder_window"), thr):
                break
        else:
            self.note("Walls: builder menu didn't open (or builder_window.png is missing)")
            return False
        for _ in range(4):
            hit = self._cheapest_wall_row(thr)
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

    def _cheapest_wall_row(self, thr: float):
        """The Wall row with the lowest price. Walls of different levels get separate rows
        ("Wall" at level 4 for 10 000, "Wall x 74" at level 2 for 1 000), and the cheap
        one is the one worth spending on."""
        img = self.d.screenshot()
        hits = find_all(img, self.t.get("builder_wall_entry"), thr)
        if len(hits) <= 1:
            return (hits[0][0], hits[0][1]) if hits else None
        ox, oy, w, h = self.c.regions["wall_row_price"]
        tess = self.cfg["connection"].get("tesseract_cmd")
        priced = []
        for x, y, _ in hits:
            dx, dy = self.c.scale(ox, oy)
            pw, ph = self.c.scale(w, h)
            price = read_number(img, (x + dx, y + dy, pw, ph), tess, self.t)
            priced.append((price if price else float("inf"), y, (x, y)))
        priced.sort()
        if priced[0][0] == float("inf"):
            self.note("Walls: couldn't read the Wall row prices, using the lowest row")
            return max(priced, key=lambda p: p[1])[2]
        return priced[0][2]

    def _find_upgrade(self, use: list[str], thr: float):
        """Where the Upgrade button is, and the template that found it (None = fixed point)."""
        screen = self.d.screenshot()
        for res in use:
            tpl = self.t.get(f"btn_upgrade_{res}")
            hit = find_one_scaled(screen, tpl, thr)
            if hit:
                return hit, tpl
        if not any(self.t.has(f"btn_upgrade_{r}") for r in use):
            return self.c.p("upgrade_button"), None  # no templates yet: the usual spot
        return None, None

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
                self.note("Walls: no Wall row found in the builder menu")
                break
            btn, tpl = self._find_upgrade(use, thr)
            if not btn:
                names = ", ".join(f"btn_upgrade_{r}.png" for r in use)
                self.note(f"Walls: a wall is selected but {names} didn't match the Upgrade "
                          "button. Re-crop it from a capture (hammer + 'Upgrade', no price).")
                break  # the wall just stays selected; go_home doesn't mind
            self.d.tap(*btn, wait=1.0)
            if tpl and find_one_scaled(self.d.screenshot(), tpl, thr):
                self.d.tap(*btn, wait=1.0)  # the dialog didn't open: that tap was missed
            confirm = find_one_scaled(self.d.screenshot(), self.t.get("btn_confirm", warn=False), thr)
            self.d.tap(*(confirm or self.c.p("upgrade_confirm")), wait=1.5)
            # The builder panel shifts the resource bars left, so reading storage
            # with it open reads the wrong spot. Close it first (verified open).
            if find_one(self.d.screenshot(), self.t.get("builder_window"), thr):
                self.d.tap(*self.c.p("builder_close"), wait=1.0, allow=True)
            after = self._storage()
            cost = before - after
            if cost.gold <= 0 and cost.elixir <= 0:
                self.note("Walls: pressed Upgrade and Confirm but storage didn't drop")
                break
            done += 1
            if on_upgrade:
                on_upgrade(Loot(max(cost.gold, 0), max(cost.elixir, 0), 0))
        return done
