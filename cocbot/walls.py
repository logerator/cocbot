"""Spend excess gold/elixir on walls through the builder menu."""
from __future__ import annotations

import logging
import time

from .coords import Coords
from .loot import Loot
from .vision import (Templates, crop, find_all, find_one, find_one_scaled, has_digit_templates,
                     read_number)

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
SELECT_TIMEOUT = 5.0  # the camera glides to the wall before its label and buttons show
DIALOG_TIMEOUT = 5.0  # the game can take a few seconds to open a dialog or spend loot
PANEL_SHIFT = 435     # px the builder panel pushes the resource bars to the left
ROW_BOTTOM = 765      # a Wall row whose word sits lower than this is cut off by the list's end
# Once the list can't scroll any further, rows down to here count: the last row ("Wall x
# 259" with its word at y=750) sits there for good, and was missed as "cut off".
ROW_BOTTOM_AT_END = 795
# How far the builder list gets scrolled looking for a Wall row. The list stops moving at
# its end, which ends the search sooner. When neither resource covers a wall, the game
# moves the Wall row from "Suggested upgrades" down into "Other upgrades", below every
# building and hero: 4 scrolls didn't reach it, and the bot stopped for "no walls left".
MAX_SCROLLS = 15
LIST_AREA = (1175, 60, 425, 740)   # the builder list, for telling whether it still scrolls
# The price on the dialog's gold Confirm button (1600x900). The game draws it red when
# there isn't enough loot; pressing Confirm then only opens the Shop.
CONFIRM_PRICE_AREA = (1040, 785, 1190, 818)
RED_PRICE_SHARE = 0.1  # measured: red price ~0.24 of the area, white price 0
# The same price as a number box for the digit templates (x, y, w, h), and the gold or
# elixir icon right of it, which says what the dialog charges (logan's stuck screenshot,
# 2026-12-13: "4 000 000" + elixir drop on a level 16 wall).
CONFIRM_NUMBER_AREA = (1005, 782, 188, 40)
CONFIRM_ICON_AREA = (1198, 782, 46, 46)
# "You need more Gold/Elixir -- Buy the missing ... for <gems>?": what the game opens when
# Confirm is pressed without enough loot. Its green button spends gems, so it is never
# tapped: only the dialog's red X (gem_buy_close.png, or this far from the title's
# middle, 1600x900) and then the upgrade dialog's X behind it.
GEM_OFFER = "gem_buy_dialog"
GEM_OFFER_CLOSE = "gem_buy_close"
GEM_OFFER_X_FROM_TITLE = (275, 11)
GEM_OFFER_THRESHOLD = 0.85
GEM_OFFER_WAIT = 1.5  # the dialog pops in a moment after Confirm


def gem_offer_close_point(img, templates, coords, thr: float = GEM_OFFER_THRESHOLD):
    """Where to tap to close a "You need more ..." gem offer on `img`, or None if none shows.

    Only its red X: matched by template inside the dialog's title row, else the fixed
    offset from the title. Never anywhere near the gem button below the text."""
    title = find_one(img, templates.get(GEM_OFFER, warn=False), thr)
    if not title:
        return None
    tx, ty = title
    dx, dy = coords.scale(*GEM_OFFER_X_FROM_TITLE)
    # look for the X only right of the title and within its row
    rw, rh = coords.scale(200, 70)
    x0, y0 = max(0, tx + dx - rw // 2), max(0, ty + dy - rh // 2)
    part = crop(img, (x0, y0, rw, rh))
    hit = find_one(part, templates.get(GEM_OFFER_CLOSE, warn=False), thr) if part.size else None
    if hit:
        return x0 + hit[0], y0 + hit[1]
    return tx + dx, ty + dy

# What differs between the village's builder menu and the builder base's: the same game UI,
# but the builder base's templates ship in templates/ (cut from logan's screenshots,
# 2026-12-04), its builders button sits elsewhere, and its upgrade dialog is smaller: the
# title is "Upgrade to level 7?" with the word "Wall" over the wall's picture instead, and
# a single Confirm button that carries the price.
VILLAGE_UI = {
    "builder_window": "builder_window", "wall_entry": "builder_wall_entry",
    "upgrade_window": "upgrade_window", "btn_confirm": "btn_confirm", "dialog_word": None,
    "builder_button": "builder_button", "upgrade_close": "upgrade_close",
    "upgrade_confirm": "upgrade_confirm",
    "title_area": TITLE_AREA, "price_area": CONFIRM_PRICE_AREA, "row_digits": ("digit",),
    # Row names start at this x (1600x900). "Wall" only counts there: in the middle of a
    # name it matched the "Wa" of "Grand Warden" (a tap into the gem bar's no-tap zone).
    "name_left": 1248,
}
BUILDER_UI = {
    "builder_window": "bb_builder_window", "wall_entry": "bb_wall_entry",
    "upgrade_window": "bb_upgrade_window", "btn_confirm": "bb_btn_confirm",
    "dialog_word": "bb_dialog_wall",
    "builder_button": "bb_builder_button", "upgrade_close": "bb_upgrade_close",
    "upgrade_confirm": "bb_upgrade_confirm",
    "title_area": (300, 90, 1000, 150),     # the title and the "Wall" under it -- MEASURED
    "price_area": (690, 712, 860, 755),     # "400 000" on the Confirm button -- MEASURED
    # the row prices read right with the shipped scouting digits (600 000, 400 000). They
    # come first: the village digit set (digit_*) is complete too and misreads these rows
    "row_digits": ("scout_digit", "digit"),
}


def resources_to_use(gold: int, elixir: int, w: dict) -> list[str]:
    """Which resources are above their keep-threshold and allowed by config."""
    allowed = {"gold": ["gold"], "elixir": ["elixir"]}.get(w.get("resource", "both"),
                                                          ["gold", "elixir"])  # both, alternate
    out = []
    if "gold" in allowed and gold > w.get("keep_gold", 0):
        out.append("gold")
    if "elixir" in allowed and elixir > w.get("keep_elixir", 0):
        out.append("elixir")
    return out


class WallUpgrader:
    def __init__(self, device, coords: Coords, templates: Templates, cfg: dict, note=None,
                 wait=None, next_resource: str = "gold", ui: dict | None = None,
                 walls_cfg: dict | None = None):
        self.ui = ui or VILLAGE_UI
        self.w = walls_cfg if walls_cfg is not None else cfg["walls"]
        self.next_resource = next_resource  # resource: alternate. The bot keeps it between passes
        self.no_wall_row = False  # the builder menu opened but had no Wall row at all
        self.menu_failed = False  # the builder menu didn't open (a popup may cover it)
        self.row_price = None     # price on the Wall row just tapped (None = unreadable)
        self.walls_count = None   # walls left on the Wall rows seen ("Wall x 281"), for stats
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
        """Gold/elixir/dark in storage, read where the bars are right now.

        The builder panel pushes the bars left by PANEL_SHIFT. Reading the usual spot
        with the panel open read the panel instead (1,505 gold for 130,000), which
        looked like "nothing to spend" and left gold piling up.
        """
        img = self.d.screenshot()
        thr = self.cfg["scouting"].get("match_threshold", 0.8)
        dx = -self.c.scale(PANEL_SHIFT, 0)[0] if find_one(
            img, self.t.get(self.ui["builder_window"], warn=False), thr) else 0
        tess = self.cfg["connection"].get("tesseract_cmd")

        def n(region: str) -> int:
            x, y, w, h = self.c.r(region)
            return read_number(img, (x + dx, y, w, h), tess, self.t) or 0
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

    def _open_wall(self, thr: float, before: Loot, use: list[str], quiet: bool = False):
        """True once a wall is selected. None when walls should stop (already noted; with
        quiet, a missing Wall row only sets no_wall_row and isn't noted)."""
        """Open the builder menu and tap the first 'Wall' entry. Scrolls if needed.

        Only scrolls and closes once the menu is confirmed open: its close X
        sits over the gold bar on the village screen, which opens the Shop.
        """
        # A tap right after a screen change is sometimes ignored, so tap again, but only
        # after giving the panel time to slide in: right after a battle it opens slowly,
        # and a second tap then landed on a row inside it and opened that upgrade.
        for _ in range(2):
            # Already open (a close tap the game ignored): tapping the builder button now
            # would land on a row inside the panel.
            if find_one(self.d.screenshot(), self.t.get(self.ui["builder_window"]), thr):
                break
            self.d.tap(*self.c.p(self.ui["builder_button"]), wait=0.8)
            if self._wait_for_builder(thr):
                break
        else:
            self.menu_failed = True
            self.note("Walls: builder menu didn't open (or builder_window.png is missing)")
            return None
        # The game reopens the list where it was last left, often deep in "Other
        # upgrades" with the Wall row above (logan's walls_no_row screenshots), so look
        # all the way up to the top first, then all the way down to the end.
        first = None
        for direction in (-1, 1):
            last = None
            for scrolls in range(MAX_SCROLLS + 1):
                hit, price, img = self._cheapest_wall_row(thr)
                first = img if first is None else first
                if not hit and last is not None and self._same_list(last, img):
                    # the last scroll didn't move the list: that end is reached, so a row
                    # low in the list won't come up any further. Take it as it is.
                    hit, price = self._cheapest_in(img, thr, at_end=True)
                    if not hit:
                        break
                last = img
                if hit:
                    self.row_price = price
                    if price and not self._affordable(price, before, use):
                        self.note(f"Walls: the next wall costs {price:,}, more than there is "
                                  "to spend above the keep amounts")
                        self.d.tap(*self.c.p("builder_close"), wait=0.5, allow=True)
                        return None
                    self.d.tap(*hit, wait=0.8)
                    if self._wall_selected(thr):
                        return True
                    path = self._debug_shot("not_wall")
                    self.note("Walls: tapped a Wall row but no wall got selected, so walls "
                              f"stop here{self._shot_note(path)}")
                    if find_one(self.d.screenshot(), self.t.get(self.ui["builder_window"]), thr):
                        self.d.tap(*self.c.p("builder_close"), wait=0.5, allow=True)
                    return None
                if scrolls == MAX_SCROLLS:
                    break
                self._scroll_list(direction)
        self.no_wall_row = True
        path = self._debug_shot("no_row", first)   # the top of the list, as first seen
        if find_one(self.d.screenshot(), self.t.get(self.ui["builder_window"]), thr):
            self.d.tap(*self.c.p("builder_close"), wait=0.5, allow=True)
        if not quiet:
            self.note(f"Walls: no Wall row found in the builder menu{self._shot_note(path)}")
        return None

    def _scroll_list(self, direction: int) -> None:
        """A plain fixed swipe in the builder list: direction 1 brings later rows up,
        -1 goes back toward the top."""
        x, y = self.c.p("builder_list")
        dy = self.c.scale(0, 250)[1] * direction
        self.d.swipe(x, y + dy, x, y - dy, ms=500, wait=0.6)

    @staticmethod
    def _shot_note(path) -> str:
        return f" (screenshot: {path})" if path else ""

    def _wait_for_builder(self, thr: float, timeout: float = 3.0) -> bool:
        end = time.monotonic() + timeout
        while True:
            if find_one(self.d.screenshot(), self.t.get(self.ui["builder_window"]), thr):
                return True
            if time.monotonic() >= end:
                return False
            self._wait(0.4)

    def _affordable(self, price: int, have: Loot, use: list[str]) -> bool:
        """Whether one of the allowed resources covers `price` and stays above its keep amount.

        Pressing Upgrade without enough loot makes the game offer to buy the rest with
        gems, so the bot doesn't even start an upgrade it can't pay for.
        """
        w = self.w
        return any(getattr(have, r) - price >= w.get(f"keep_{r}", 0) for r in use)

    def _cheapest_wall_row(self, thr: float):
        """The Wall row with the lowest price, and that price (None if unreadable). Walls of different levels get separate rows
        ("Wall" at level 4 for 10 000, "Wall x 74" at level 2 for 1 000), and the cheap
        one is the one worth spending on."""
        img = self._settled_screenshot()
        hit, price = self._cheapest_in(img, thr)
        return hit, price, img

    def _same_list(self, a, b) -> bool:
        """Whether two screenshots show the builder list at the same scroll position."""
        x, y = self.c.scale(*LIST_AREA[:2])
        w, h = self.c.scale(*LIST_AREA[2:])
        ca, cb = crop(a, (x, y, w, h)), crop(b, (x, y, w, h))
        return ca.shape == cb.shape and abs(ca.astype("int16") - cb.astype("int16")).mean() < 2

    def _cheapest_in(self, img, thr: float, at_end: bool = False):
        # A row cut off by the bottom of the list (its "Wall" at y=782) didn't select a
        # wall when tapped. Leave such rows out: the scroll below brings them up.
        bottom = self.c.scale(0, ROW_BOTTOM_AT_END if at_end else ROW_BOTTOM)[1]
        tpls = self.t.get(self.ui["wall_entry"])
        hits = [h for h in find_all(img, tpls, thr) if h[1] <= bottom]
        if self.ui.get("name_left") and tpls:
            # the word's left edge must be at the start of the row's name
            half = max(t.shape[1] for t in tpls) / 2
            limit = self.c.scale(self.ui["name_left"] + 30, 0)[0]
            hits = [h for h in hits if h[0] - half <= limit]
        if not hits:
            return None, None
        self.walls_count = self._wall_count(img, hits)
        ox, oy, w, h = self.c.regions["wall_row_price"]
        tess = self.cfg["connection"].get("tesseract_cmd")
        priced = []
        for x, y, _ in hits:
            dx, dy = self.c.scale(ox, oy)
            pw, ph = self.c.scale(w, h)
            price = read_number(img, (x + dx, y + dy, pw, ph), tess, self.t,
                                prefixes=self.ui.get("row_digits", ("digit",)))
            priced.append((price if price else float("inf"), y, (x, y)))
        priced.sort()
        if priced[0][0] == float("inf"):
            if len(priced) > 1:
                self.note("Walls: couldn't read the Wall row prices, using the lowest row")
            return max(priced, key=lambda p: p[1])[2], None
        return priced[0][2], priced[0][0]

    def _wall_count(self, img, hits) -> int | None:
        """Walls left on the visible Wall rows: "Wall x 281" counts 281, a plain "Wall" 1.
        Only for the dashboard, so a misread does no harm."""
        if not has_digit_templates(self.t, "scout_digit"):
            return None
        ox, oy, w, h = self.c.regions.get("wall_row_count", (32, -14, 90, 30))
        total = 0
        for x, y, _ in hits:
            dx, dy = self.c.scale(ox, oy)
            pw, ph = self.c.scale(w, h)
            n = read_number(img, (x + dx, y + dy, pw, ph), None, self.t, prefixes=("scout_digit",))
            total += n if n and n < 10_000 else 1
        return total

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
        word = self.ui.get("dialog_word")
        word = self.t.get(word, warn=False) if word else None
        if word and find_one_scaled(part, word, WALL_WORD_THRESHOLD, scales=LABEL_SCALES):
            return True
        label = self.t.get("wall_label", warn=False)
        if label and find_one_scaled(part, label, WALL_WORD_THRESHOLD, scales=LABEL_SCALES):
            return True
        return find_one_scaled(part, self.t.get(self.ui["wall_entry"]),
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

    def _debug_shot(self, what: str, img=None):
        """Save the screen as screenshots/walls_<what>_<time>.png for the next bug report,
        only with debug: {screenshots: true} in config.yaml."""
        if not self.cfg.get("debug", {}).get("screenshots"):
            return None
        try:
            import cv2
            from pathlib import Path
            out = Path(__file__).resolve().parent.parent / "screenshots"
            out.mkdir(exist_ok=True)
            path = out / f"walls_{what}_{time.strftime('%Y%m%d_%H%M%S')}.png"
            cv2.imwrite(str(path), self.d.screenshot() if img is None else img)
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
                  f"and stopped walls for now{self._shot_note(path)}")
        return True

    def _poll(self, check, timeout: float) -> bool:
        """Call check() every 0.4 s until it's true or `timeout` seconds pass."""
        end = time.monotonic() + timeout
        while True:
            if check():
                return True
            if time.monotonic() >= end:
                return False
            self._wait(0.4)

    def _dropped(self, before: Loot) -> bool:
        """Whether storage went down. Only judged once the dialog is gone: it covers the
        resource bars, and reading them through it gives junk numbers."""
        thr = self.cfg["scouting"].get("match_threshold", 0.8)
        if find_one_scaled(self.d.screenshot(), self.t.get(self.ui["upgrade_window"], warn=False), thr) \
                or self._says_wall(self.ui["title_area"]):
            return False
        now = self._storage()
        return now.gold < before.gold or now.elixir < before.elixir

    def _close_builder(self, thr: float) -> None:
        """Close the builder panel (only when it's verifiably open: its X sits on the
        gold bar once it's gone)."""
        for _ in range(2):
            if not find_one(self.d.screenshot(), self.t.get(self.ui["builder_window"]), thr):
                return
            self.d.tap(*self.c.p("builder_close"), wait=1.0, allow=True)

    def _price_is_red(self, img=None) -> bool:
        """Whether the Confirm price is drawn red (can't afford it). Needs two frames that
        agree, since a capture now and then comes back odd."""
        import numpy as np
        hits = 0
        for i in range(2):
            im = img if (i == 0 and img is not None) else self.d.screenshot()
            x0, y0 = self.c.scale(*self.ui["price_area"][:2])
            x1, y1 = self.c.scale(*self.ui["price_area"][2:])
            roi = im[y0:y1, x0:x1].astype(np.int16)
            b, g, r = roi[..., 0], roi[..., 1], roi[..., 2]
            red = ((r > 190) & (r - g > 60) & (r - b > 60)).mean()
            white = ((r > 200) & (g > 200) & (b > 200)).mean()
            hits += red > RED_PRICE_SHARE and red > white
        return hits == 2

    def _close_dialog(self) -> None:
        self.d.tap(*self.c.p(self.ui["upgrade_close"]), wait=1.0, allow=True)

    def _gem_offer(self, img=None):
        """Where the X of a "You need more ..." gem offer is, or None if none shows."""
        img = self.d.screenshot() if img is None else img
        return gem_offer_close_point(img, self.t, self.c)

    def _escape_gem_offer(self, thr: float, wait: float = 0.0) -> bool:
        """If the game offers to buy missing loot with gems (now, or within `wait` s), close
        that offer with its X, then the Wall upgrade dialog behind it. Never taps the gem
        button. True if an offer was there."""
        if not self._poll(lambda: self._gem_offer() is not None, wait):
            return False
        path = self._debug_shot("gem_offer")
        for _ in range(3):
            x = self._gem_offer()
            if x is None:
                break
            self.d.tap(*x, wait=1.0)
        if self._gem_offer() is not None:
            self.note("Walls: the game offered to buy the missing loot with gems and its X "
                      "didn't close it. Stopped walls; nothing was bought"
                      f"{self._shot_note(path)}")
            return True
        for _ in range(2):  # then the Wall dialog it came from, verified first
            img = self.d.screenshot()
            if not (find_one_scaled(img, self.t.get(self.ui["upgrade_window"], warn=False), thr)
                    or self._says_wall(self.ui["title_area"], img)):
                break
            self._close_dialog()
        self.note("Walls: not enough loot for the next wall, and the game offered the rest "
                  "for gems. Closed that (nothing bought) and stopped walls until the next "
                  f"round{self._shot_note(path)}")
        return True

    def _dialog_charge(self, img=None):
        """What the open village Wall dialog's Confirm charges: (price, "gold"/"elixir"),
        either part None when it can't be told (unreadable number, icon not clear)."""
        if self.ui is not VILLAGE_UI:
            return None, None  # the builder base dialog's spots aren't measured for this
        import numpy as np
        img = self.d.screenshot() if img is None else img
        tess = self.cfg["connection"].get("tesseract_cmd")
        x, y = self.c.scale(*CONFIRM_NUMBER_AREA[:2])
        w, h = self.c.scale(*CONFIRM_NUMBER_AREA[2:])
        try:
            price = read_number(img, (x, y, w, h), tess, self.t) or None
        except RuntimeError:  # no digit templates and no Tesseract
            price = None
        x, y = self.c.scale(*CONFIRM_ICON_AREA[:2])
        w, h = self.c.scale(*CONFIRM_ICON_AREA[2:])
        roi = crop(img, (x, y, w, h)).astype(np.int16)
        res = None
        if roi.size:
            b, g, r = roi[..., 0], roi[..., 1], roi[..., 2]
            gold = ((r - b > 60) & (g - b > 40) & (r > 100)).mean()     # yellow
            elixir = ((r - g > 40) & (b - g > 40) & (r > 60)).mean()   # purple / pink
            if max(gold, elixir) > 0.08:
                res = "gold" if gold > elixir else "elixir"
        return price, res

    def _short_of(self, have: Loot, pay: str, img=None) -> str | None:
        """Why Confirm must not be pressed for loot reasons (None = fine to press): the
        dialog's price is more than storage holds of what it charges, or would take it
        below the keep amount."""
        price, res = self._dialog_charge(img)
        res = res or pay
        if not price:
            return None
        left = getattr(have, res) - price
        if left < 0:
            return (f"the next wall costs {price:,} {res} and there is only "
                    f"{getattr(have, res):,}")
        if left < self.w.get(f"keep_{res}", 0):
            return f"the next wall costs {price:,} {res}, more than there is above keep_{res}"
        return None

    def _pick(self, use: list[str], have: Loot) -> str | None:
        """Which resource to pay with: the one whose turn it is (resource: alternate), else
        gold first, skipping one the row's price would take below its keep amount."""
        w = self.w
        order = ["gold", "elixir"]
        if w.get("resource") == "alternate" and self.next_resource == "elixir":
            order.reverse()
        for r in order:
            if r in use and (self.row_price is None
                             or getattr(have, r) - self.row_price >= w.get(f"keep_{r}", 0)):
                return r
        return None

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
                    # first (a low wall takes gold only and shows one).
                    hits.sort()
                    return (hits[-1] if use[0] == "elixir" else hits[0]), hammer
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
        """find_all at the one of BUTTON_SCALES that matches best.

        Taking the first scale with any hit missed the gold Upgrade button on a high
        wall: at 0.975 only the elixir one passed (0.82 vs 0.80), at 1.0 both do (0.92,
        0.95), so the bot always paid with elixir.
        """
        import cv2
        best = []
        for s in BUTTON_SCALES:
            tpls = templates if s == 1.0 else [cv2.resize(t, None, fx=s, fy=s) for t in templates]
            hits = find_all(screen, tpls, thr, min_dist=60)
            if hits and (not best or max(h[2] for h in hits) > max(h[2] for h in best)):
                best = hits
        return [(x, y) for x, y, _ in best]

    def run(self, on_upgrade=None, stop=None) -> int:
        """Upgrade walls until storages drop to the keep thresholds. Returns count."""
        w = self.w
        thr = self.cfg["scouting"].get("match_threshold", 0.8)
        done = 0
        while done < w.get("max_per_cycle", 5):
            if stop is not None and stop.is_set():
                break
            before = self._storage()
            use = resources_to_use(before.gold, before.elixir, w)
            if not use:
                break
            # After an upgrade the game leaves the builder panel open, and the Wall row
            # was sometimes missing from it although walls were left (logan's run on
            # 2026-12-03: the bot then stopped for "no walls left"). So a miss right after
            # an upgrade gets one more look in a freshly opened panel before it counts.
            if not self._open_wall(thr, before, use, quiet=done > 0):
                if not (done > 0 and self.no_wall_row):
                    break
                log.info("Walls: no Wall row right after an upgrade, opening the builder "
                         "menu again")
                self.no_wall_row = False
                self._close_builder(thr)
                self._wait(1.0)
                if not self._open_wall(thr, before, use):
                    break
            pay = self._pick(use, before)
            if pay is None:
                self.note(f"Walls: the next wall costs {self.row_price:,}, more than there is "
                          "to spend above the keep amounts")
                break
            # Each resource the wall takes, the chosen one first: a dialog that charges more
            # than storage holds is closed and the other one tried (an elixir-only shortfall
            # can still be a gold upgrade).
            order = [pay] + [r for r in use if r != pay]
            ready, why = False, None
            for i, res in enumerate(order):
                btn, tpl = self._find_upgrade([res] + [r for r in use if r != res], thr)
                if not btn and why:  # closing the dialog also let go of the wall
                    self.note(f"Walls: not enough loot for the next wall ({why}), so walls "
                              "stop until the next round")
                    break
                if not btn:
                    path = self._debug_shot("no_upgrade")
                    self.note("Walls: a wall is selected but its Upgrade button wasn't found"
                              f"{self._shot_note(path)}")
                    break  # the wall just stays selected; go_home doesn't mind
                # Only ever confirm an upgrade whose dialog title says Wall. Anything else
                # (a mis-tapped building) gets closed. The fixed Confirm point is the gold
                # one; the Hammer (magic item) Confirm next to it is never tapped.
                self.d.tap(*btn, wait=1.0)
                if not self._poll(lambda: self._says_wall(self.ui["title_area"]), DIALOG_TIMEOUT / 2):
                    if tpl and find_one_scaled(self.d.screenshot(), tpl, thr, scales=BUTTON_SCALES):
                        log.info("Walls: no dialog yet and Upgrade is still there, tapping it again")
                        self.d.tap(*btn, wait=1.0)
                if not self._poll(lambda: self._says_wall(self.ui["title_area"]), DIALOG_TIMEOUT / 2):
                    path = self._debug_shot("not_wall_dialog")
                    self.note("Walls: no Wall upgrade dialog showed, so nothing was confirmed"
                              f"{self._shot_note(path)}")
                    if find_one_scaled(self.d.screenshot(), self.t.get(self.ui["upgrade_window"], warn=False),
                                       thr):
                        self._close_dialog()
                    break
                self._wait(0.5)  # a Confirm tap while the dialog is still popping in gets ignored
                img = self.d.screenshot()
                # Not enough loot for this wall: Confirm would only offer the rest for gems.
                why = ("its price is red" if self._price_is_red(img)
                       else self._short_of(before, res, img))
                if not why:
                    ready = True
                    break
                self._close_dialog()
                if i + 1 < len(order):
                    log.info("Walls: not enough %s for this wall (%s); trying %s", res, why,
                             order[i + 1])
                    self._wait(0.5)
                    continue
                self.note(f"Walls: not enough loot for the next wall ({why}), so walls stop "
                          "until the next round")
            if not ready:
                break
            dialog = self.t.get(self.ui["upgrade_window"], warn=False)
            after, dropped = before, False
            for attempt in range(2):
                confirm = find_one_scaled(self.d.screenshot(),
                                          self.t.get(self.ui["btn_confirm"], warn=False), thr)
                self.d.tap(*(confirm or self.c.p(self.ui["upgrade_confirm"])), wait=1.0)
                if self._close_shop(thr) or self._escape_gem_offer(thr, GEM_OFFER_WAIT):
                    self._close_builder(thr)
                    return done
                # Wait for the loot to come off (a lagging game takes a few seconds), and
                # watch for a late gem offer meanwhile: Confirm is never pressed over one.
                dropped = self._poll(lambda: self._gem_offer() is not None
                                     or self._dropped(before), DIALOG_TIMEOUT)
                if self._escape_gem_offer(thr):
                    self._close_builder(thr)
                    return done
                after = self._settled_storage()
                if dropped:
                    break
                # Still the same Wall dialog: that tap was missed, so press Confirm once more.
                if not (attempt == 0 and dialog
                        and find_one_scaled(self.d.screenshot(), dialog, thr)
                        and self._says_wall(self.ui["title_area"])):
                    break
                log.info("Walls: the upgrade dialog is still open, pressing Confirm again")
            cost = before - after
            if not dropped or (cost.gold <= 0 and cost.elixir <= 0):
                path = self._debug_shot("no_drop")
                self.note("Walls: pressed Upgrade and Confirm but storage didn't drop"
                          f"{self._shot_note(path)}")
                break
            done += 1
            # Paid with gold -> elixir next time (resource: alternate), and the other way round.
            self.next_resource = "gold" if cost.elixir > cost.gold else "elixir"
            if on_upgrade:
                on_upgrade(Loot(max(cost.gold, 0), max(cost.elixir, 0), 0))
        self._close_builder(thr)
        return done
