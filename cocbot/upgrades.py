"""Keep the builders busy: upgrade buildings from logan's priority list.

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
COIN_AREA = (1150, 740, 150, 120)    # where the gold Confirm's coin sits in the dialog
COIN_AT = (1220, 801)                # ...its middle, measured on two dialogs
COIN_TOL = 30
ROW_TAP_X = 1275                     # a row is tapped on its name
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


class BuildingUpgrader(WallUpgrader):
    """Shares the wall upgrader's builder-panel handling (opening, scrolling, storage,
    the Shop guard). Priority: slugs in templates/names/, best first."""

    def __init__(self, device, coords, templates, cfg, priority: list[str], note=None,
                 wait=None, glyphs=None, names=None):
        super().__init__(device, coords, templates, cfg, note=note, wait=wait)
        self.priority = [p for p in priority]
        self.glyphs = glyphs or bm.Glyphs()
        self.names = names or bm.Names()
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
        self.builders = Builders(bm.free_count(img, self.glyphs), [b.seconds for b in busy],
                                 time.monotonic())
        return self.builders

    def _rank(self, slug: str) -> int:
        return self.priority.index(slug) if slug in self.priority else len(self.priority)

    def _best_on(self, img) -> tuple[bm.Row | None, bm.Row | None]:
        """(best row it can upgrade, best wanted row that's too expensive) on this page."""
        rows = bm.read_rows(img, self.names, only=self.priority)
        ok = [r for r in rows if not r.busy and not r.red]
        red = [r for r in rows if not r.busy and r.red]
        pick = min(ok, key=lambda r: self._rank(r.slug)) if ok else None
        want = min(red, key=lambda r: self._rank(r.slug)) if red else None
        return pick, want

    # -- the pass ----------------------------------------------------------------------
    def run_pass(self, on_upgrade=None, stop=None) -> int:
        """Read the builders, start upgrades while builders are free. Returns how many."""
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
                if not b.free or not self.priority or done >= free_at_start:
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
                if on_upgrade:
                    on_upgrade(target, Loot(max(cost.gold, 0), max(cost.elixir, 0),
                                            max(cost.dark, 0)))
                if not self._open_panel(thr):   # the game closes the panel after Confirm
                    break
        finally:
            self._close_builder(thr)
        return done

    def _open_panel(self, thr: float) -> bool:
        for _ in range(2):
            if find_one(self.d.screenshot(), self.t.get(self.ui["builder_window"]), thr):
                return True
            self.d.tap(*self.c.p(self.ui["builder_button"]), wait=0.8)
            if self._wait_for_builder(thr):
                return True
        self.note("Upgrades: the builder menu didn't open")
        return False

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
                   for r in bm.read_rows(img, self.names, only=[best])):
                return best
            self._scroll_list(-1)
            img = self._settled_screenshot()
        self.note(f"Upgrades: lost the {pretty(best)} row while scrolling back to it")
        return None

    def _upgrade(self, slug: str, thr: float) -> bool:
        img = self._settled_screenshot()
        row = next((r for r in bm.read_rows(img, self.names, only=[slug])
                    if not r.busy and not r.red), None)
        if row is None:
            return False
        # On the name, left of x=1300: the no-tap zone by the gem bar starts there, and a
        # row near the top of the list sits inside it.
        self.d.tap(*self.c.scale(ROW_TAP_X, row.y), wait=1.0)
        btn = self._brown_upgrade(thr)
        if btn is None:
            self.note(f"Upgrades: tapped {pretty(slug)} but its Upgrade button didn't show")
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
        coin = self._gold_confirm()
        if coin is None:
            self.note("Upgrades: the gold Confirm button wasn't found, so nothing was "
                      "confirmed")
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

    def _gold_confirm(self):
        """Where the gold Confirm's coin is, if it's at its usual place."""
        tpl = self.t.get("btn_confirm_gold", warn=False)
        if not tpl:
            return None
        x, y = self.c.scale(*COIN_AREA[:2])
        w, h = self.c.scale(*COIN_AREA[2:])
        hit = find_one(crop(self.d.screenshot(), (x, y, w, h)), tpl, 0.85)
        if not hit:
            return None
        cx, cy = hit[0] + x, hit[1] + y
        ex, ey = self.c.scale(*COIN_AT)
        tol = self.c.scale(COIN_TOL, 0)[0]
        return (cx, cy) if abs(cx - ex) <= tol and abs(cy - ey) <= tol else None

    def _dialog_open(self, thr: float) -> bool:
        return bool(find_one_scaled(self.d.screenshot(),
                                    self.t.get(self.ui["upgrade_window"], warn=False), thr))

    def _close_if_dialog(self, thr: float) -> None:
        if self._dialog_open(thr):
            self._close_dialog()


def pretty(slug: str) -> str:
    return slug.replace("_", " ").title().replace("Builders", "Builder's").replace("X Bow", "X-Bow")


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
