"""Spend excess gold/elixir on walls through the builder menu."""
from __future__ import annotations

import logging
import time

from .coords import Coords
from .loot import Loot
from .vision import Templates, crop, find_all, find_one, find_one_scaled, read_number

log = logging.getLogger(__name__)

# The word "Wall" from builder_wall_entry.png, drawn bigger in two places: the label
# over a selected wall ("Wall (Level 2)", ~1.8x) and the upgrade dialog's title
# ("Upgrade Wall to Level 3?", ~2x). Matching it there is how the bot makes sure it
# is about to upgrade a wall and not whatever building a mis-tap selected.
WALL_WORD_SCALES = tuple(round(1.5 + 0.1 * i, 1) for i in range(9))  # 1.5 .. 2.3
LABEL_AREA = (0, 0, 1170, 900)   # left of the builder panel
TITLE_AREA = (0, 0, 1600, 140)   # the dialog's title row
WALL_WORD_THRESHOLD = 0.75
# Templates cut from the game itself (shipped in templates/): the selected wall's
# "Wall" label, the Select Row button only walls have, and the hammer + "Upgrade"
# part of the Upgrade button without its price (the price changes every level,
# which broke a template that included it).
LABEL_SCALES = tuple(round(0.85 + 0.05 * i, 2) for i in range(9))   # 0.85 .. 1.25
BUTTON_SCALES = tuple(round(0.9 + 0.025 * i, 3) for i in range(11))  # 0.9 .. 1.15
SELECT_TIMEOUT = 3.0  # the camera glides to the wall before its label and buttons show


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
    def __init__(self, device, coords: Coords, templates: Templates, cfg: dict, note=None,
                 wait=None):
        self.d = device
        self.c = coords
        self.t = templates
        self.cfg = cfg
        self._note = note
        self._wait = wait or time.sleep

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

    def _settled_storage(self, tries: int = 5) -> Loot:
        """Storage once the bars have finished counting down after a purchase."""
        last = self._storage()
        for _ in range(tries):
            self._wait(0.5)
            now = self._storage()
            if now == last:
                return now
            last = now
        return last

    def _open_wall(self, thr: float, before: Loot, use: list[str]):
        """True once a wall is selected. None when walls should stop (already noted)."""
        """Open the builder menu and tap the first 'Wall' entry. Scrolls if needed.

        Only scrolls and closes once the menu is confirmed open: its close X
        sits over the gold bar on the village screen, which opens the Shop.
        """
        # A tap right after a screen change is sometimes ignored, so tap again, but only
        # after giving the panel time to slide in: right after a battle it opens slowly,
        # and a second tap then landed on a row inside it and opened that upgrade.
        for _ in range(2):
            self.d.tap(*self.c.p("builder_button"), wait=0.8)
            if self._wait_for_builder(thr):
                break
        else:
            self.note("Walls: builder menu didn't open (or builder_window.png is missing)")
            return None
        for _ in range(4):
            hit, price = self._cheapest_wall_row(thr)
            if hit:
                if price and not self._affordable(price, before, use):
                    self.note(f"Walls: the next wall costs {price:,}, more than there is to "
                              "spend above the keep amounts")
                    self.d.tap(*self.c.p("builder_close"), wait=0.5, allow=True)
                    return None
                self.d.tap(*hit, wait=0.8)
                if self._wall_selected(thr):
                    return True
                path = self._debug_shot("not_wall")
                self.note("Walls: tapped a Wall row but no wall got selected, so walls stop "
                          f"here (screenshot: {path})")
                if find_one(self.d.screenshot(), self.t.get("builder_window"), thr):
                    self.d.tap(*self.c.p("builder_close"), wait=0.5, allow=True)
                return None
            # plain fixed scroll of the builder list, from lower to upper in the panel
            x, y = self.c.p("builder_list")
            dy = self.c.scale(0, 250)[1]
            self.d.swipe(x, y + dy, x, y - dy, ms=500, wait=0.6)
        if find_one(self.d.screenshot(), self.t.get("builder_window"), thr):
            self.d.tap(*self.c.p("builder_close"), wait=0.5, allow=True)
        self.note("Walls: no Wall row found in the builder menu")
        return None

    def _wait_for_builder(self, thr: float, timeout: float = 3.0) -> bool:
        end = time.monotonic() + timeout
        while True:
            if find_one(self.d.screenshot(), self.t.get("builder_window"), thr):
                return True
            if time.monotonic() >= end:
                return False
            self._wait(0.4)

    def _affordable(self, price: int, have: Loot, use: list[str]) -> bool:
        """Whether one of the allowed resources covers `price` and stays above its keep amount.

        Pressing Upgrade without enough loot makes the game offer to buy the rest with
        gems, so the bot doesn't even start an upgrade it can't pay for.
        """
        w = self.cfg["walls"]
        return any(getattr(have, r) - price >= w.get(f"keep_{r}", 0) for r in use)

    def _cheapest_wall_row(self, thr: float):
        """The Wall row with the lowest price, and that price (None if unreadable). Walls of different levels get separate rows
        ("Wall" at level 4 for 10 000, "Wall x 74" at level 2 for 1 000), and the cheap
        one is the one worth spending on."""
        img = self._settled_screenshot()
        hits = find_all(img, self.t.get("builder_wall_entry"), thr)
        if not hits:
            return None, None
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
            if len(priced) > 1:
                self.note("Walls: couldn't read the Wall row prices, using the lowest row")
            return max(priced, key=lambda p: p[1])[2], None
        return priced[0][2], priced[0][0]

    def _settled_screenshot(self, tries: int = 6):
        """A screenshot taken once the builder list has stopped scrolling.

        A swipe keeps the list gliding for a moment. Reading row positions while it
        moves and tapping a moment later once hit an Elixir Collector row instead
        of a Wall row.
        """
        area = (1175, 60, 425, 740)
        last = self.d.screenshot()
        for _ in range(tries):
            self._wait(0.4)
            now = self.d.screenshot()
            a, b = crop(last, area), crop(now, area)
            if a.shape == b.shape and abs(a.astype("int16") - b.astype("int16")).mean() < 2:
                return now
            last = now
        return last

    def _says_wall(self, area, img=None) -> bool:
        """Whether the word "Wall" shows big inside `area` (selected-wall label or dialog title)."""
        img = self.d.screenshot() if img is None else img
        x, y = self.c.scale(area[0], area[1])
        w, h = self.c.scale(area[2], area[3])
        part = crop(img, (x, y, w, h))
        label = self.t.get("wall_label", warn=False)
        if label and find_one_scaled(part, label, WALL_WORD_THRESHOLD, scales=LABEL_SCALES):
            return True
        return find_one_scaled(part, self.t.get("builder_wall_entry"),
                               WALL_WORD_THRESHOLD, scales=WALL_WORD_SCALES) is not None

    def _wall_selected(self, thr: float) -> bool:
        """Wait (up to SELECT_TIMEOUT) for the selected wall's label or Select Row button.

        Checking once, a moment after the tap, failed while the camera was still
        gliding over to the wall.
        """
        end = time.monotonic() + SELECT_TIMEOUT
        while True:
            img = self.d.screenshot()
            area = (0, 0) + self.c.scale(*LABEL_AREA[2:])
            row = self.t.get("btn_select_row", warn=False)
            if row and find_one_scaled(crop(img, area), row, thr, scales=BUTTON_SCALES):
                return True
            if self._says_wall(LABEL_AREA, img):
                return True
            if time.monotonic() >= end:
                return False
            self._wait(0.4)

    def _debug_shot(self, what: str):
        """Save the screen as screenshots/walls_<what>_<time>.png for the next bug report."""
        try:
            import cv2
            from pathlib import Path
            out = Path(__file__).resolve().parent.parent / "screenshots"
            out.mkdir(exist_ok=True)
            path = out / f"walls_{what}_{time.strftime('%Y%m%d_%H%M%S')}.png"
            cv2.imwrite(str(path), self.d.screenshot())
            return path
        except Exception:  # a failed debug screenshot must not hide the real problem
            log.exception("Could not save walls screenshot")
            return None

    def _close_shop(self, thr: float) -> bool:
        """Close the Shop if the game opened it, which it does when Confirm is pressed
        without enough loot (it offers the rest for gems). Nothing in it is ever tapped
        except its own X."""
        if not find_one(self.d.screenshot(), self.t.get("shop_window", warn=False), thr):
            return False
        path = self._debug_shot("shop")
        self.d.tap(*self.c.p("shop_close"), wait=1.0, allow=True)
        self.note("Walls: the game opened the Shop after Confirm (not enough loot?). Closed it "
                  f"and stopped walls for now (screenshot: {path})")
        return True

    def _close_dialog(self) -> None:
        self.d.tap(*self.c.p("upgrade_close"), wait=1.0, allow=True)

    def _find_upgrade(self, use: list[str], thr: float, timeout: float = 5.0):
        """Where the Upgrade button is, and the template that found it (None = fixed point).

        Keeps looking for a while: the buttons only settle once the camera has finished
        gliding to the wall, which took over 2.5 s on a real run (the screenshot taken
        right after giving up matched the template at 0.99).
        """
        hammer = self.t.get("btn_upgrade_hammer", warn=False)
        if not hammer and not any(self.t.has(f"btn_upgrade_{r}") for r in use):
            return self.c.p("upgrade_button"), None  # no templates yet: the usual spot
        end = time.monotonic() + timeout
        while True:
            screen = crop(self.d.screenshot(), (0, 0) + self.c.scale(*LABEL_AREA[2:]))
            if hammer:
                hits = self._all_scaled(screen, hammer, thr)
                if hits:
                    # A wall that takes gold or elixir shows two Upgrade buttons, gold
                    # first; take the elixir one only when elixir is all there is to spend.
                    hits.sort()
                    return (hits[-1] if use == ["elixir"] else hits[0]), hammer
            for res in use:
                tpl = self.t.get(f"btn_upgrade_{res}", warn=False)
                hit = find_one_scaled(screen, tpl, thr) if tpl else None
                if hit:
                    return hit, tpl
            if time.monotonic() >= end:
                return None, None
            self._wait(0.4)

    @staticmethod
    def _all_scaled(screen, templates, thr):
        """find_all at the first of BUTTON_SCALES that finds anything."""
        import cv2
        for s in BUTTON_SCALES:
            tpls = templates if s == 1.0 else [cv2.resize(t, None, fx=s, fy=s) for t in templates]
            hits = find_all(screen, tpls, thr, min_dist=60)
            if hits:
                return [(x, y) for x, y, _ in hits]
        return []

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
            if not self._open_wall(thr, before, use):
                break
            btn, tpl = self._find_upgrade(use, thr)
            if not btn:
                path = self._debug_shot("no_upgrade")
                self.note("Walls: a wall is selected but its Upgrade button wasn't found "
                          f"(screenshot: {path})")
                break  # the wall just stays selected; go_home doesn't mind
            self.d.tap(*btn, wait=1.0)
            if tpl and find_one_scaled(self.d.screenshot(), tpl, thr, scales=BUTTON_SCALES):
                self.d.tap(*btn, wait=1.0)  # the dialog didn't open: that tap was missed
            # Only ever confirm an upgrade whose dialog title says Wall. Anything else
            # (a mis-tapped building) gets closed. The fixed Confirm point is the gold
            # one; the Hammer (magic item) Confirm next to it is never tapped.
            if not self._says_wall(TITLE_AREA) and not (self._wait(0.8) or
                                                         self._says_wall(TITLE_AREA)):
                path = self._debug_shot("not_wall_dialog")
                self.note("Walls: the upgrade dialog isn't for a Wall, closed it without "
                          f"confirming (screenshot: {path})")
                if find_one_scaled(self.d.screenshot(), self.t.get("upgrade_window", warn=False),
                                   thr):
                    self._close_dialog()
                break
            dialog = self.t.get("upgrade_window", warn=False)
            self._wait(0.5)  # a Confirm tap while the dialog is still popping in gets ignored
            for attempt in range(2):
                confirm = find_one_scaled(self.d.screenshot(),
                                          self.t.get("btn_confirm", warn=False), thr)
                self.d.tap(*(confirm or self.c.p("upgrade_confirm")), wait=1.5)
                # Still the same Wall dialog: that tap was missed, so press Confirm once more.
                if not (attempt == 0 and dialog
                        and find_one_scaled(self.d.screenshot(), dialog, thr)
                        and self._says_wall(TITLE_AREA)):
                    break
                log.info("Walls: the upgrade dialog is still open, pressing Confirm again")
            if self._close_shop(thr):
                break
            # The builder panel shifts the resource bars left, so reading storage
            # with it open reads the wrong spot. Close it first (verified open).
            if find_one(self.d.screenshot(), self.t.get("builder_window"), thr):
                self.d.tap(*self.c.p("builder_close"), wait=1.0, allow=True)
            after = self._settled_storage()
            cost = before - after
            if cost.gold <= 0 and cost.elixir <= 0:
                path = self._debug_shot("no_drop")
                self.note("Walls: pressed Upgrade and Confirm but storage didn't drop "
                          f"(screenshot: {path})")
                break
            done += 1
            if on_upgrade:
                on_upgrade(Loot(max(cost.gold, 0), max(cost.elixir, 0), 0))
        return done
