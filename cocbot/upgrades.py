"""Keep the builders busy: upgrade buildings from logan's queue (each entry once).

One pass (between attacks, before walls):
  open Buildings & Heroes -> scroll to the top -> read free builders and the time left on
  each upgrade under way -> if a builder is free, look down the list for the best-ranked
  name on the priority list whose price isn't red -> tap its row -> brown Upgrade (never
  the blue Hammer one) -> the dialog's title must name that building -> gold Confirm
  (found by its coin; the Hammer of Building Confirm beside it is never pressed) -> check
  the loot came off.

Anything unexpected closes what's open and ends the pass. Rows are found by their names
(templates/names/, cut from logan's screenshots), so only those names can be picked.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

from . import buildermenu as bm
from .loot import Loot
from .vision import crop, find_one, find_one_scaled
from .walls import BUTTON_SCALES, LABEL_AREA, MAX_SCROLLS, WallUpgrader

log = logging.getLogger(__name__)

TITLE_AREA = (300, 35, 1000, 55)     # "Upgrade Mortar to Level 16?" (white words + yellow)
TITLE_WORD_GAP = 10
TITLE_MIN_SCORE = 0.75               # measured: right name 0.85-0.86, best wrong one 0.66
# The green Confirm's left part (the price and "Confirm", not the coin), measured on the
# Mortar, Wizard Tower, Barbarian King and Witch dialogs.
CONFIRM_AREA = (1010, 742, 170, 30)
LAB_TAB_TAP = (1335, 862)            # the tabs along the bottom of the panel
BUILDERS_TAB_TAP = (1228, 862)
ROW_TAP_X = 1275                     # a row is tapped on its name
# Placing a New building: the game puts it on a free spot and shows a red X and a check
# above it (green, or grey on a spot it can't go). Measured on logan's TH1 screenshots.
PLACE_CANCEL = "place_cancel"        # the red X's middle (templates/place_cancel.png)
PLACE_MIN_SCORE = 0.85               # measured: 1.0 / 0.90 on the X, 0.77 best elsewhere
CHECK_OFFSET = 42                    # the check's middle is this far right of the X's
CHECK_HALF = 10                      # px around the check's middle that are its colour
SAVE_FOR_SECONDS = 2 * 3600          # save loot (no walls) for an upgrade a builder frees
                                     # up for within this long


def storage_full(img) -> dict[str, bool]:
    """Whether the gold and elixir bars are full, on the home screen (bars fill from the
    right: the left end is coloured only when full)."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)

    def avg(y):
        return hsv[y - 3:y + 3, 1316:1340].reshape(-1, 3).mean(0)
    g, e = avg(40), avg(92)
    return {"gold": bool(15 <= g[0] <= 35 and g[1] > 100 and g[2] > 180),
            "elixir": bool(135 <= e[0] <= 165 and e[1] > 90 and e[2] > 150)}


@dataclass
class Builders:
    """What the builder menu last showed."""
    free: int | None = None
    busy: list[int | None] = field(default_factory=list)   # seconds left, top row first
    read_at: float = 0.0          # time.monotonic() of the read

    def free_in(self, now: float) -> float | None:
        """Seconds until a builder is free: 0 if one is, None if unknown."""
        if self.free is None:
            return None
        if self.free > 0:
            return 0.0
        left = [s for s in self.busy if s is not None]
        if not left:
            return None
        return max(0.0, min(left) - (now - self.read_at))


def find_placement(img, templates, coords, thr: float = PLACE_MIN_SCORE):
    """The placement buttons, if they're showing: ((x, y) of the X, (x, y) of the check,
    "green" | "grey" | None). Grey means the spot is taken (no room anywhere)."""
    best = None
    for t in templates:
        if t.shape[0] > img.shape[0] or t.shape[1] > img.shape[1]:
            continue
        r = cv2.matchTemplate(img, t, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(r)
        if mx >= thr and (best is None or mx > best[0]):
            best = (mx, loc[0] + t.shape[1] // 2, loc[1] + t.shape[0] // 2)
    if best is None:
        return None
    _, x, y = best
    cx = x + coords.scale(CHECK_OFFSET, 0)[0]
    hw = max(3, coords.scale(CHECK_HALF, 0)[0])
    box = img[max(0, y - hw):y + hw, max(0, cx - hw):cx + hw]
    if box.size == 0:
        return (x, y), (cx, y), None
    hsv = cv2.cvtColor(box, cv2.COLOR_BGR2HSV).reshape(-1, 3)
    h, sat, v = hsv[:, 0], hsv[:, 1], hsv[:, 2]
    white = ((sat < 50) & (v > 200)).mean()            # the tick itself
    green = ((h >= 35) & (h <= 75) & (sat > 120) & (v > 120)).mean()
    grey = ((sat < 40) & (v > 90) & (v <= 200)).mean()
    state = None
    if white > 0.08:
        if green > 0.35:
            state = "green"
        elif grey > 0.35:
            state = "grey"
    return (x, y), (cx, y), state


class BuildingUpgrader(WallUpgrader):
    """Shares the wall upgrader's builder-panel handling (opening, scrolling, storage,
    the Shop guard). Priority: slugs in templates/names/, best first."""

    def __init__(self, device, coords, templates, cfg, priority: list[str], note=None,
                 wait=None, glyphs=None, names=None, panel: str = "builders",
                 place_new: bool = False):
        super().__init__(device, coords, templates, cfg, note=note, wait=wait)
        # also place New buildings (after a Town Hall upgrade), only for gold or elixir
        self.place_new = place_new and panel == "builders"
        self.placed: list[str] = []
        self.no_room = False      # the game had nowhere to put a New building
        self.panel = panel   # "builders" (Buildings & Heroes) or "lab" (Army Upgrades)
        self.priority = [p for p in priority if bm.panel_of(p) == panel]
        self.glyphs = glyphs or bm.Glyphs()
        self.names = names or bm.Names()
        self.compare = self.names.known(panel)   # names this panel can show
        self.builders = Builders()
        self.saving_for: str | None = None   # a wanted upgrade whose price was red
        self.upgraded: list[str] = []

    # -- reading ---------------------------------------------------------------------
    def _scroll_to_top(self, thr: float):
        last = self._settled_screenshot()
        for _ in range(MAX_SCROLLS):
            self._scroll_list(-1)
            now = self._settled_screenshot()
            if self._same_list(last, now):
                return now
            last = now
        return last

    def read_builders(self, img) -> Builders:
        busy = bm.read_busy(img, self.glyphs)
        tab = bm.LAB_TAB if self.panel == "lab" else bm.BUILDERS_TAB
        self.builders = Builders(bm.free_count(img, self.glyphs, tab),
                                 [b.seconds for b in busy], time.monotonic())
        return self.builders

    def _rank(self, slug: str) -> int:
        return self.priority.index(slug) if slug in self.priority else len(self.priority)

    def _best_on(self, img) -> tuple[bm.Row | None, bm.Row | None]:
        """(best row it can upgrade, best wanted row that's too expensive) on this page."""
        rows = [r for r in bm.read_rows(img, self.names, only=self.compare)
                if r.slug in self.priority]
        ok = [r for r in rows if not r.busy and not r.red]
        red = [r for r in rows if not r.busy and r.red]
        pick = min(ok, key=lambda r: self._rank(r.slug)) if ok else None
        want = min(red, key=lambda r: self._rank(r.slug)) if red else None
        return pick, want

    # -- the pass ----------------------------------------------------------------------
    def run_pass(self, on_upgrade=None, stop=None, on_place=None) -> int:
        """Read the builders, place New buildings and start upgrades while builders are
        free. Returns how many."""
        thr = self.cfg["scouting"].get("match_threshold", 0.8)
        done = 0
        self.saving_for = None
        if not self._open_panel(thr):
            return 0
        free_at_start = None
        try:
            while True:
                if stop is not None and stop.is_set():
                    break
                top = self._scroll_to_top(thr)
                b = self.read_builders(top)
                if free_at_start is None:
                    free_at_start = b.free or 0
                # never more upgrades than builders were free when the pass began (the
                # count may read wrong; "1" also stands for "some are free")
                if not b.free or done >= free_at_start:
                    break
                if self.place_new and not self.no_room:
                    row = self._find_new(top)
                    if row is not None:
                        before = self._storage_quiet()
                        if not self._place(row, thr):
                            break
                        after = self._settled_storage()
                        cost = (before - after) if before is not None else Loot()
                        done += 1
                        self.placed.append(row.slug or "")
                        if on_place:
                            on_place(row.slug, Loot(max(cost.gold, 0), max(cost.elixir, 0),
                                                    max(cost.dark, 0)))
                        if not self._open_panel(thr):
                            break
                        continue
                if not self.priority:
                    break
                target = self._find_target(top, thr)
                if target is None:
                    break
                before = self._storage()
                if not self._upgrade(target, thr):
                    break
                after = self._settled_storage()
                cost = before - after
                done += 1
                self.upgraded.append(target)
                self.priority.remove(target)   # a queue: each entry is done once
                if on_upgrade:
                    on_upgrade(target, Loot(max(cost.gold, 0), max(cost.elixir, 0),
                                            max(cost.dark, 0)))
                if not self._open_panel(thr):   # the game closes the panel after Confirm
                    break
        finally:
            self._close_builder(thr)
        return done

    def _panel_shown(self, thr: float, img=None) -> bool:
        img = self.d.screenshot() if img is None else img
        tpl = "lab_window" if self.panel == "lab" else self.ui["builder_window"]
        return bool(find_one(img, self.t.get(tpl, warn=False), thr))

    def _open_panel(self, thr: float) -> bool:
        """Open Buildings & Heroes, and for the lab its Army Upgrades tab."""
        if self._panel_shown(thr):
            return True
        for _ in range(2):
            img = self.d.screenshot()
            if find_one(img, self.t.get(self.ui["builder_window"]), thr) or \
                    find_one(img, self.t.get("lab_window", warn=False), thr):
                break
            self.d.tap(*self.c.p(self.ui["builder_button"]), wait=0.8)
            if self._wait_for_builder(thr):
                break
        else:
            self.note("Upgrades: the builder menu didn't open")
            return False
        if self.panel == "lab" and not self._panel_shown(thr):
            # the lab's tab along the bottom ("0/1"), only once the panel is surely open
            self.d.tap(*self.c.scale(*LAB_TAB_TAP), wait=0.8)
            if not self._poll(lambda: self._panel_shown(thr), 3.0):
                self.note("Upgrades: the lab's Army Upgrades tab didn't open")
                return False
        elif self.panel == "builders" and not self._panel_shown(thr):
            self.d.tap(*self.c.scale(*BUILDERS_TAB_TAP), wait=0.8)
            if not self._poll(lambda: self._panel_shown(thr), 3.0):
                return False
        return True

    def _close_builder(self, thr: float) -> None:
        """Close the panel (either tab) with its X, only while it's surely open: once it's
        gone the X's spot is on the gold bar."""
        for _ in range(2):
            img = self.d.screenshot()
            if not (find_one(img, self.t.get(self.ui["builder_window"]), thr)
                    or find_one(img, self.t.get("lab_window", warn=False), thr)):
                return
            self.d.tap(*self.c.p("builder_close"), wait=1.0, allow=True)

    def _wait_for_builder(self, thr: float, timeout: float = 3.0) -> bool:
        end = time.monotonic() + timeout
        while True:
            img = self.d.screenshot()
            if find_one(img, self.t.get(self.ui["builder_window"]), thr) or \
                    find_one(img, self.t.get("lab_window", warn=False), thr):
                return True
            if time.monotonic() >= end:
                return False
            self._wait(0.4)

    def _find_target(self, top, thr: float) -> str | None:
        """Look down the whole list for the best-ranked upgrade it can afford, then bring
        that row back into view. Returns its slug, with its row on screen."""
        best, want, pages, last = None, None, 0, None
        img = top
        while True:
            pick, red = self._best_on(img)
            if pick and (best is None or self._rank(pick.slug) < self._rank(best)):
                best = pick.slug
            if red and (want is None or self._rank(red.slug) < self._rank(want)):
                want = red.slug
            if best == self.priority[0]:
                break      # nothing ranks above it: no need to look further
            if last is not None and self._same_list(last, img) or pages >= MAX_SCROLLS:
                break
            last = img
            self._scroll_list(1)
            img = self._settled_screenshot()
            pages += 1
        if want is not None and (best is None or self._rank(want) < self._rank(best)):
            self.saving_for = want
        if best is None:
            return None
        # the row was seen on the way down: go back up until it shows again
        for _ in range(pages + 2):
            if any(r.slug == best and not r.busy and not r.red
                   for r in bm.read_rows(img, self.names, only=self.compare)):
                return best
            self._scroll_list(-1)
            img = self._settled_screenshot()
        self.note(f"Upgrades: lost the {pretty(best)} row while scrolling back to it")
        return None

    # -- New buildings --------------------------------------------------------------------
    def _find_new(self, top) -> bm.NewRow | None:
        """The first New row it may place (paid with gold or elixir, never gems), with
        its row on screen. Looks down the list a page at a time."""
        img, last, pages = top, None, 0
        while True:
            for r in bm.read_new_rows(img, self.names):
                if r.placeable:
                    return r
                if r.currency in ("gems", None) and r.slug != "builders_hut":
                    log.info("Upgrades: skipped a New row paid in %s", r.currency)
            if last is not None and self._same_list(last, img) or pages >= MAX_SCROLLS:
                return None
            last = img
            self._scroll_list(1)
            img = self._settled_screenshot()
            pages += 1

    def _placement(self):
        return find_placement(self.d.screenshot(), self.t.get(PLACE_CANCEL, warn=False),
                              self.c)

    def _place(self, row: bm.NewRow, thr: float) -> bool:
        """Tap the New row; the game puts the building on a free spot. Press the check
        only while it's green, else the X. Never anything else (the Finish Now button
        that shows afterwards costs gems)."""
        name = pretty(row.slug) if row.slug else "a New building"
        img = self._settled_screenshot()
        again = next((r for r in bm.read_new_rows(img, self.names)
                      if abs(r.y - row.y) <= 12 and r.placeable), None)
        if again is None:
            self.note(f"Upgrades: lost the New {name} row")
            return False
        self.d.tap(*self.c.scale(ROW_TAP_X, again.y), wait=1.0)
        found = [None]

        def shown():
            found[0] = self._placement()
            return found[0] is not None and found[0][2] is not None
        if not self._poll(shown, 4.0):
            if found[0] is not None:     # the X is there but the check can't be read
                self.note(f"Upgrades: couldn't tell if {name} can go there, so cancelled")
                self.d.tap(*found[0][0], wait=1.0)
                return False
            if self._close_shop(thr):
                return False
            self.note(f"Upgrades: tapped New {name} but the game didn't start placing it")
            self._close_if_dialog(thr)
            return False
        cancel, check, state = found[0]
        if state != "green":
            self.note(f"Upgrades: there's no room for {name}, so it wasn't placed")
            self.no_room = True
            self.d.tap(*cancel, wait=1.0)
            return False
        before = self._storage_quiet()
        self.d.tap(*check, wait=1.0)
        if self._poll(lambda: self._placement() is None, 4.0):
            log.info("Upgrades: placed %s", name)
            return True
        # still placing: walls keep offering the next one after the first goes down
        again = self._placement()
        if again is not None:
            self.d.tap(*again[0], wait=1.0)
            if self._poll(lambda: self._placement() is None, 3.0):
                after = self._storage_quiet()
                if before is not None and after is not None and \
                        (after.gold < before.gold or after.elixir < before.elixir):
                    log.info("Upgrades: placed %s (cancelled the next one)", name)
                    return True
                self.note(f"Upgrades: the check for {name} didn't take, so cancelled")
                return False
        self.note(f"Upgrades: pressed the check for {name} but placing didn't end")
        return False

    def _upgrade(self, slug: str, thr: float) -> bool:
        img = self._settled_screenshot()
        row = next((r for r in bm.read_rows(img, self.names, only=self.compare)
                    if r.slug == slug and not r.busy and not r.red), None)
        if row is None:
            return False
        # On the name, left of x=1300: the no-tap zone by the gem bar starts there, and a
        # row near the top of the list sits inside it.
        self.d.tap(*self.c.scale(ROW_TAP_X, row.y), wait=1.0)
        # Heroes and lab rows open their "Upgrade X to Level N?" dialog straight away; a
        # building gets selected first and shows its brown Upgrade button.
        opened = self._poll(lambda: self.title_names(slug) or self._dialog_open(thr), 3.0)
        if not opened:
            btn = self._brown_upgrade(thr)
            if btn is None:
                self.note(f"Upgrades: tapped {pretty(slug)} but no Upgrade button or dialog "
                          "showed")
                return False
            self.d.tap(*btn, wait=1.0)
        if not self._poll(lambda: self.title_names(slug), 5.0):
            self.note(f"Upgrades: the dialog after Upgrade isn't for {pretty(slug)}, so "
                      "nothing was confirmed")
            self._close_if_dialog(thr)
            return False
        self._wait(0.5)   # a Confirm tap while the dialog pops in gets ignored
        if self._price_is_red():
            self.note(f"Upgrades: not enough loot for {pretty(slug)} (its price is red)")
            self._close_dialog()
            return False
        if not self._green_confirm():
            self.note("Upgrades: the green Confirm button wasn't where it should be, so "
                      "nothing was confirmed")
            self._close_dialog()
            return False
        before = self._storage_quiet()
        self.d.tap(*self.c.p(self.ui["upgrade_confirm"]), wait=1.0)
        if self._close_shop(thr):
            return False
        gone = self._poll(lambda: not self._dialog_open(thr), 5.0)
        if not gone:
            self.note(f"Upgrades: pressed Confirm for {pretty(slug)} but the dialog stayed")
            self._close_dialog()
            return False
        log.info("Upgrades: started %s (storage before %s)", slug, before)
        return True

    # -- checks -------------------------------------------------------------------------
    def _storage_quiet(self) -> Loot | None:
        try:
            return self._storage()
        except Exception:
            return None

    def _brown_upgrade(self, thr: float, timeout: float = 5.0):
        """The brown Upgrade button (hammer + "Upgrade", price above it). The blue Upgrade
        beside it uses a Hammer magic item and looks different, so it doesn't match."""
        tpl = self.t.get("btn_upgrade_hammer", warn=False)
        if not tpl:
            return None
        end = time.monotonic() + timeout
        while True:
            screen = crop(self.d.screenshot(), (0, 0) + self.c.scale(*LABEL_AREA[2:]))
            hits = self._all_scaled(screen, tpl, thr)
            if hits:
                return min(hits)   # the brown one comes first (leftmost) of the Upgrades
            if time.monotonic() >= end:
                return None
            self._wait(0.4)

    def title_names(self, slug: str, img=None) -> bool:
        """Whether the dialog title reads "Upgrade <that name> to ...": the white words
        between the first ("Upgrade") and the last ("to") must match the name, better
        than any other name the bot knows."""
        img = self.d.screenshot() if img is None else img
        part = title_name_mask(img, self.c)
        if part is None:
            return False
        scores = score_title(part, self.names)
        if not scores:
            return False
        best = max(scores, key=scores.get)
        return best == slug and scores[best] >= TITLE_MIN_SCORE

    def _green_confirm(self, img=None) -> bool:
        """Whether the green Confirm (paid with gold, elixir or dark elixir) is at its
        spot. The Hammer/Book Confirm beside it is blue or grey and never pressed; the
        tap goes to the middle of the green one (coords upgrade_confirm)."""
        img = self.d.screenshot() if img is None else img
        x, y = self.c.scale(*CONFIRM_AREA[:2])
        w, h = self.c.scale(*CONFIRM_AREA[2:])
        hsv = cv2.cvtColor(crop(img, (x, y, w, h)), cv2.COLOR_BGR2HSV)
        green = ((hsv[..., 0] >= 30) & (hsv[..., 0] <= 75) & (hsv[..., 1] > 80)
                 & (hsv[..., 2] > 120)).mean()
        return green > 0.45

    def _dialog_open(self, thr: float) -> bool:
        return bool(find_one_scaled(self.d.screenshot(),
                                    self.t.get(self.ui["upgrade_window"], warn=False), thr))

    def _close_if_dialog(self, thr: float) -> None:
        if self._dialog_open(thr):
            self._close_dialog()


SPECIAL_NAMES = {"pekka": "P.E.K.K.A", "x_bow": "X-Bow", "builders_hut": "Builder's Hut",
                 "multi_archer_tower": "Multi-Archer Tower"}


def pretty(slug: str) -> str:
    """The name as the game writes it: town_hall -> Town Hall."""
    return SPECIAL_NAMES.get(slug, slug.replace("_", " ").title())


def title_name_mask(img, coords=None):
    """The white words of the dialog title between the first and the last, trimmed."""
    x, y, w, h = TITLE_AREA
    if coords is not None:
        x, y = coords.scale(x, y)
        w, h = coords.scale(w, h)
    mask = bm.white_mask(img[y:y + h, x:x + w])
    cols = mask.sum(0) > 0
    words, i = [], 0
    while i < len(cols):
        if cols[i]:
            s = i
            while i < len(cols) and cols[i]:
                i += 1
            if words and s - words[-1][1] < TITLE_WORD_GAP:
                words[-1][1] = i
            else:
                words.append([s, i])
        else:
            i += 1
    if len(words) < 3:
        return None
    part = mask[:, words[1][0]:words[-2][1]]
    rows = np.where(part.sum(1) > 0)[0]
    return part[rows[0]:rows[-1] + 1] if len(rows) else None


def score_title(part, names: bm.Names) -> dict[str, float]:
    """How well each known name matches the title's name part (scaled to its height)."""
    h, w = part.shape
    out: dict[str, float] = {}
    for stem, tpl in names.masks.items():
        th, tw = tpl.shape
        if abs(w * th / h - tw) > 0.1 * tw:
            continue   # a different length of name
        small = cv2.resize(part.astype(np.float32), (tw, th), interpolation=cv2.INTER_AREA)
        row = cv2.GaussianBlur(np.pad(small, 3), (3, 3), 0)
        t = cv2.GaussianBlur(tpl.astype(np.float32), (3, 3), 0)
        score = float(cv2.matchTemplate(row, t, cv2.TM_CCOEFF_NORMED).max())
        slug = stem.split("__")[0]
        out[slug] = max(score, out.get(slug, 0.0))
    return out
