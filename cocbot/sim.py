"""A simulated farming game for developing and testing the bot without the real game.

`SimDevice` has the same interface as `window.WindowDevice` (screenshot, tap, swipe,
tap_many, resolution, connect), so the real bot code runs unchanged against
it: same screen detection, same template matching, same digit OCR, same taps.
It is a stand-in with simple shapes and text, not a copy of any real game's art.

`make_templates()` renders the sim's own buttons and digits and
saves crops, the same way you will crop templates from real screenshots.

Run:  python main.py --sim
"""
from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from . import coords as C

W, H = C.BASE_W, C.BASE_H
FONT = cv2.FONT_HERSHEY_SIMPLEX
NUM_BG = (40, 40, 40)
MAP_BG = (70, 130, 70)

# name -> (point name or (x, y), (w, h), BGR colour, label)
BUTTONS = {
    "btn_attack":        ("attack_button", (150, 70), (0, 140, 255), "ATTACK"),
    "army":              ("army_button", (150, 60), (180, 120, 60), "ARMY"),
    "builder":           ("builder_button", (120, 46), (90, 90, 160), "BUILD"),
    "btn_find_match":    ("find_match", (260, 80), (0, 170, 230), "FIND MATCH"),
    "close":             ("close_window", (60, 60), (40, 40, 210), "X"),
    "builder_close":     ("builder_close", (44, 44), (40, 40, 210), "X"),
    "train_window":      ((500, 90), (300, 60), (120, 80, 40), "TRAIN ARMY"),
    "quick_tab":         ("quick_train_tab", (160, 50), (150, 110, 60), "QUICK"),
    "builder_window":    ((1390, 29), (300, 50), (80, 60, 120), "BUILDINGS"),
    "builder_wall_entry": ((1390, 420), (360, 56), (110, 110, 110), "Wall"),
    "btn_upgrade_gold":  ((700, 820), (170, 64), (0, 200, 240), "UP GOLD"),
    "btn_upgrade_elixir": ((900, 820), (170, 64), (200, 60, 200), "UP ELIX"),
    "confirm":           ("upgrade_confirm", (220, 70), (60, 180, 60), "CONFIRM"),
    "upgrade_window":    ((1355, 763), (170, 40), (60, 60, 60), "UPG TIME"),
    "upgrade_x":         ("upgrade_close", (60, 60), (40, 40, 210), "X"),
    "btn_next":          ("next_base", (170, 80), (0, 160, 240), "NEXT"),
    "btn_end_battle":    ("end_battle", (150, 60), (50, 50, 200), "END"),
    "btn_surrender":     ("end_battle", (150, 60), (50, 50, 200), "GIVE UP"),
    "btn_okay":          ("end_battle_confirm", (180, 64), (60, 180, 60), "OKAY"),
    "btn_return_home":   ("return_home", (280, 70), (60, 170, 60), "RETURN HOME"),
    "shop_window":       ((800, 170), (360, 60), (40, 120, 200), "SHOP"),
    "shop_x":            ("shop_close", (60, 60), (40, 40, 210), "X"),
    # "You need more Elixir / Buy the missing ...?" with its gem button and its own X
    "gem_buy_dialog":    ((800, 292), (320, 40), (90, 90, 90), "NEED MORE"),
    "gem_buy_close":     ((1075, 303), (48, 48), (30, 30, 220), "x"),
    "gem_buy_gems":      ((800, 553), (250, 110), (60, 200, 120), "435 GEMS"),
    # builder base
    "bb_btn_attack":     ("bb_attack_button", (150, 70), (200, 90, 40), "BB GO"),
    "bb_btn_find_now":   ("bb_find_now", (240, 80), (0, 170, 120), "FIND NOW"),
    "bb_close":          ("bb_match_close", (60, 60), (40, 40, 210), "X"),
    "bb_stage2":         ((800, 30), (220, 40), (40, 40, 40), "STARTS IN"),
    "bb_battle":         ((110, 25), (170, 36), (30, 60, 90), "DEFENDER"),
    "bb_star":           ((1400, 714), (32, 32), (0, 160, 240), "*"),
    "bb_btn_surrender":  ("bb_end_battle", (150, 46), (50, 50, 200), "END BB"),
    "bb_btn_return_home": ("return_home", (200, 70), (60, 200, 90), "BB HOME"),
    "bb_elixir_cart":    ((950, 215), (70, 66), (40, 90, 140), "CART"),
    "bb_cart_window":    ((800, 96), (245, 43), (90, 90, 90), "ELIXIR CART"),
    "bb_cart_collect":   ("bb_cart_collect", (190, 64), (60, 190, 60), "COLLECT"),
    "bb_cart_x":         ("bb_cart_close", (56, 56), (40, 40, 210), "X"),
}
for i, pt in C.QUICK_TRAIN_SLOTS.items():
    BUTTONS[f"train_{i}"] = (pt, (200, 70), (60, 150, 200), f"TRAIN {i}")

SCREEN_BUTTONS = {
    "home": ["btn_attack", "army", "builder"],
    "bb_home": ["bb_btn_attack", "bb_elixir_cart"],
    "bb_cart": ["bb_cart_window", "bb_cart_collect", "bb_cart_x"],
    "bb_match": ["bb_btn_find_now", "bb_close"],
    "bb_battle": ["bb_battle"],       # + bb_stage2 before the stage's first drop, then
    "bb_battle2": ["bb_battle"],      #   bb_btn_surrender (see SimDevice._buttons)
    "bb_results": ["bb_btn_return_home"],
    "multiplayer": ["btn_find_match", "close"],
    "train": ["train_window", "quick_tab", "train_1", "train_2", "train_3", "close"],
    "builder": ["builder_window", "builder_wall_entry", "builder_close"],
    "wall_selected": ["btn_upgrade_gold", "btn_upgrade_elixir", "close"],
    "wall_confirm": ["confirm", "upgrade_window", "upgrade_x"],
    "other_selected": ["btn_upgrade_gold", "btn_upgrade_elixir", "close"],
    "other_confirm": ["confirm", "upgrade_window", "upgrade_x"],
    "scout": ["btn_next", "btn_end_battle"],
    "battle": ["btn_surrender"],
    "end_confirm": ["btn_surrender", "btn_okay"],
    "results": ["btn_return_home"],
    "shop": ["shop_window", "shop_x"],
    "gem_offer": ["upgrade_window", "upgrade_x", "gem_buy_dialog", "gem_buy_close", "gem_buy_gems"],
    "blank": [],
}


def _rect(name: str) -> tuple[int, int, int, int]:
    where, (w, h), _, _ = BUTTONS[name]
    x, y = C.POINTS[where] if isinstance(where, str) else where
    return x - w // 2, y - h // 2, w, h


def _draw_button(img, name: str) -> None:
    x, y, w, h = _rect(name)
    _, _, colour, label = BUTTONS[name]
    cv2.rectangle(img, (x, y), (x + w, y + h), colour, -1)
    cv2.rectangle(img, (x, y), (x + w, y + h), (20, 20, 20), 3)
    (tw, th), _ = cv2.getTextSize(label, FONT, 0.9, 2)
    cv2.putText(img, label, (x + (w - tw) // 2, y + (h + th) // 2), FONT, 0.9,
                (255, 255, 255), 2, cv2.LINE_AA)


def _wall_word(scale: float) -> np.ndarray:
    """The builder_wall_entry crop drawn bigger, as the real game draws the word Wall."""
    img = np.full((H, W, 3), MAP_BG, np.uint8)
    _draw_button(img, "builder_wall_entry")
    x, y, w, h = _rect("builder_wall_entry")
    word = img[y + 2:y + h - 2, x + 2:x + w - 2]
    return cv2.resize(word, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)


def _paste(img, part: np.ndarray, centre: tuple[int, int]) -> None:
    h, w = part.shape[:2]
    x, y = centre[0] - w // 2, centre[1] - h // 2
    img[y:y + h, x:x + w] = part


def fmt(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _draw_number(img, region: str, value: int) -> None:
    x, y, w, h = C.REGIONS[region]
    cv2.rectangle(img, (x, y), (x + w, y + h), NUM_BG, -1)
    cv2.putText(img, fmt(value), (x + 6, y + h - 9), FONT, 1.0, (255, 255, 255), 2, cv2.LINE_AA)


# The village troop bar, drawn the way troopbar.py reads the real one: cards 92 px wide
# with a dark outline, 101 px apart, a wider gap before the hero; blue frame for troops,
# purple for the hero, grey once a card is used up.
SIM_ARMY = {0: 44, 1: 17, 2: 13, 3: 1}
HERO_CARD = 3
CARD_W = 92
CARD_TOP, CARD_BOTTOM = 765, 895


def _card_left(i: int) -> int:
    return 245 + i * 101 + (20 if i >= HERO_CARD else 0)


def _draw_card(img, i: int, n: int, hero: bool = False, selected: bool = False) -> None:
    x0, x1 = _card_left(i), _card_left(i) + CARD_W
    frame = (210, 70, 100) if hero else (200, 120, 40)      # BGR: purple / blue
    face = (60, 170, 220)
    cv2.rectangle(img, (x0, CARD_TOP), (x1, CARD_BOTTOM), (20, 20, 20), -1)
    cv2.rectangle(img, (x0 + 3, CARD_TOP + 3), (x1 - 3, CARD_BOTTOM - 3), frame, -1)
    cv2.rectangle(img, (x0 + 9, CARD_TOP + 28), (x1 - 9, CARD_BOTTOM - 16), face, -1)
    if not hero:
        cv2.putText(img, f"x{n}", (x0 + 44, CARD_TOP + 22), FONT, 0.6, (255, 255, 255), 2)
    if selected:
        cv2.rectangle(img, (x0 + 1, CARD_TOP + 1), (x1 - 1, CARD_BOTTOM - 1), (255, 255, 255), 2)
    if n <= 0 and not hero:     # used up: the game greys the card
        part = img[CARD_TOP:CARD_BOTTOM + 1, x0:x1 + 1]
        g = cv2.cvtColor(part, cv2.COLOR_BGR2GRAY)
        img[CARD_TOP:CARD_BOTTOM + 1, x0:x1 + 1] = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)


@dataclass
class SimBase:
    gold: int
    elixir: int
    dark: int

    @staticmethod
    def random(rng: random.Random) -> "SimBase":
        rich = rng.random() < 0.35            # some bases hold a lot more loot
        mult = rng.uniform(1.5, 3.0) if rich else rng.uniform(0.3, 1.2)
        base = SimBase(int(rng.uniform(80_000, 250_000) * mult),
                       int(rng.uniform(80_000, 250_000) * mult),
                       int(rng.uniform(300, 2500) * mult))
        return base


class SimDevice:
    """Fake device running a tiny farming game state machine."""

    def __init__(self, seed: int | None = None, battle_seconds: float = 3.0,
                 start: str = "home"):
        self.rng = random.Random(seed)
        self.battle_seconds = battle_seconds
        self.lock = threading.Lock()
        self.state = "home"
        self.storage = {"gold": 5_200_000, "elixir": 5_600_000, "dark": 40_000}
        self.troops: dict[int, int] = {}
        # The army in the troop bar: card -> units (the last card is a hero). Not the
        # config's counts on purpose, so the bot has to drop each card until it's grey.
        self.army: dict[int, int] = dict(SIM_ARMY)
        self.drags: list[list[tuple[int, int]]] = []   # every drag's path (tests)
        self.selected: int | None = None
        self.base: SimBase | None = None
        self.deployed = 0
        self.battle_start: float | None = None
        self.result = {"gold": 0, "elixir": 0, "dark": 0}
        self.bases_seen = 0
        self.taps = 0
        self.zooms = 0
        self.wrong_building = False  # tests: a Wall-row tap selects some other building
        self.bounce_home = 0         # tests: Find a Match taps that land back on the village
        self.wrong_upgrades = 0      # confirmed upgrades of something that isn't a wall
        self.missed: dict[str, int] = {}  # tests: button -> how many taps on it get ignored
        self.red_price = True        # the game draws an unaffordable Confirm price red
        self.gem_offer = False       # tests: Confirm without the loot offers it for gems
        self.gems_spent = 0          # taps on that offer's gem button (must stay 0)
        self.keep_selection = False  # tests: closing a Wall dialog leaves the wall selected
        # builder base
        self.bb_storage = {"gold": 1_000_000, "elixir": 1_000_000}
        self.on_builder = start == "builder"  # on the builder base (start="builder")
        if self.on_builder:
            self.state = "bb_home"
        self.stage2 = False          # tests: wiping stage 1 opens stage 2
        self.star_after: float | None = None  # tests: first star this many s after the drops
        self.damage_rate: float | None = None  # tests: Overall Damage % gained per second
        self.damage_cap = 100                 # tests: ... until it reaches this
        self.damage_t0: float | None = None   # the battle's first drop
        self.accept_drop = None               # tests: (x, y) -> whether a drop lands there
        self.late_cards: dict[int, float] = {}  # tests: stage 2 card -> s until it shows
        self.stage2_at: float | None = None
        self.cart = 400_000          # elixir in the Elixir Cart (0 = Collect is grey)
        self.cart_collected = 0      # elixir collected from it (tests)
        self.bb_battles = 0
        self.bb_cards: dict[int, bool] = {}  # troop bar card -> still droppable
        self.bb_dropped = 0          # cards dropped in this stage
        self.bb_drops: list[tuple[int, int]] = []  # every builder base drop spot (tests)
        self.bb_drop_cards: list[int] = []           # the card of each of those drops

    # -- device interface ---------------------------------------------------------
    def connect(self) -> None:
        pass

    def resolution(self) -> tuple[int, int]:
        return W, H

    def screenshot(self) -> np.ndarray:
        with self.lock:
            self._tick()
            return self._render()

    def tap(self, x: int, y: int, wait: float | None = None) -> None:
        with self.lock:
            self._tick()
            self._on_tap(int(x), int(y))

    def tap_many(self, x: int, y: int, count: int, gap: float = 0.0) -> None:
        for _ in range(count):
            self.tap(x, y)

    def swipe(self, *args, **kwargs) -> None:
        pass

    # The game drops a troop on the press, then one every this many seconds while the
    # button is held (a guess at the real rate; see battle.drag_hold).
    DRAG_RATE = 0.1

    def drag(self, path, hold: float, seconds: float, end_hold: float = 0.0) -> None:
        """Press on path[0], hold, move along the path, let go: troops drop on the press
        and then every DRAG_RATE s, spread along the path."""
        self.drags.append(list(path))
        n = 1 + int((hold + seconds + end_hold) / self.DRAG_RATE)
        for i in range(n):
            p = path[min(len(path) - 1, round(i * (len(path) - 1) / max(1, n - 1)))]
            self.tap(*p)

    def zoom_out(self, ticks: int = 10, with_ctrl: bool = False) -> None:
        self.zooms += 1  # the sim has a single fixed zoom

    # -- game logic -------------------------------------------------------------------
    def _buttons(self) -> list[str]:
        names = list(SCREEN_BUTTONS.get(self.state, []))
        if self.state == "results" and self.on_builder:
            names = SCREEN_BUTTONS["bb_results"]
        if self.state in ("bb_battle", "bb_battle2"):
            names.append("bb_btn_surrender" if self.bb_dropped else "bb_stage2")
            if self.star_after is not None and self.battle_start is not None \
                    and time.monotonic() - self.battle_start >= self.star_after:
                names.append("bb_star")
        return names

    def _hit(self, x: int, y: int) -> str | None:
        for name in self._buttons():
            bx, by, bw, bh = _rect(name)
            if bx <= x <= bx + bw and by <= y <= by + bh:
                return name
        return None

    def _troop_slot_at(self, x: int, y: int) -> int | None:
        for i in self.troops:
            left = _card_left(i)
            if left <= x <= left + CARD_W and abs(y - C.TROOP_BAR_Y) <= 60:
                return i
        return None

    def _bb_card_at(self, x: int, y: int) -> int | None:
        for i in range(C.BB_SLOTS):
            cx = C.BB_HERO_X if i == 0 else C.BB_TROOP_X0 + (i - 1) * C.BB_TROOP_STEP
            if abs(x - cx) <= 45 and abs(y - C.TROOP_BAR_Y) <= 50:
                return i
        return None

    def _new_base(self) -> None:
        self.base = SimBase.random(self.rng)
        self.bases_seen += 1
        self.deployed = 0
        self.selected = None

    def _finish_battle(self) -> None:
        if self.on_builder:
            self.result = {"gold": int(self.rng.uniform(20_000, 90_000)), "elixir": 0,
                           "dark": 0, "trophies": self.rng.randint(1, 30)}
            self.state = "results"
            self.battle_start = None
            return
        b = self.base
        frac = min(1.0, self.deployed / 40) * 0.7
        self.result = {"gold": int(b.gold * frac), "elixir": int(b.elixir * frac),
                       "dark": int(b.dark * frac)}
        self.state = "results"
        self.battle_start = None

    def damage(self) -> int | None:
        if self.damage_rate is None or self.damage_t0 is None:
            return None
        return int(min(self.damage_cap, self.damage_rate * (time.monotonic() - self.damage_t0)))

    def _tick(self) -> None:
        if self.state == "bb_battle2" and self.stage2_at is not None:
            for card, after in self.late_cards.items():
                if self.bb_cards.get(card) is None and time.monotonic() - self.stage2_at >= after:
                    self.bb_cards[card] = True
        if self.state in ("battle", "bb_battle", "bb_battle2") and self.battle_start is not None:
            if time.monotonic() - self.battle_start >= self.battle_seconds:
                if self.state == "bb_battle" and self.stage2:
                    self.state, self.battle_start = "bb_battle2", None
                    self.bb_cards.update({0: True, 7: True, 8: True})  # hero + 2 new cards
                    for card in self.late_cards:
                        self.bb_cards[card] = None     # still sliding in
                    self.stage2_at = time.monotonic()
                    self.selected, self.bb_dropped = None, 0
                else:
                    self._finish_battle()

    def _on_tap(self, x: int, y: int) -> None:
        self.taps += 1
        hit = self._hit(x, y)
        if self.missed.get(hit, 0) > 0:  # a tap the game didn't register
            self.missed[hit] -= 1
            return
        s = self.state
        if s == "bb_home":
            if hit == "bb_btn_attack":
                self.state = "bb_match"
            elif hit == "bb_elixir_cart":
                self.state = "bb_cart"
        elif s == "bb_cart":
            if hit == "bb_cart_collect" and self.cart:
                self.cart_collected += self.cart
                self.cart = 0
            elif hit == "bb_cart_x":
                self.state = "bb_home"
        elif s == "bb_match":
            if hit == "bb_btn_find_now":
                self.bb_cards = {i: True for i in range(7)}   # hero + 6 troop groups
                self.selected, self.bb_dropped, self.battle_start = None, 0, None
                self.damage_t0, self.stage2_at = None, None
                self.bb_battles += 1
                self.state = "bb_battle"
            elif hit == "bb_close":
                self.state = "bb_home"
        elif s in ("bb_battle", "bb_battle2"):
            if hit == "bb_btn_surrender":
                self.state = "end_confirm"
                return
            card = self._bb_card_at(x, y)
            if card is not None:
                self.selected = card
            elif hit is None and y < 760 and self.bb_cards.get(self.selected) \
                    and (self.accept_drop is None or self.accept_drop(x, y)):
                self.bb_cards[self.selected] = False
                self.bb_dropped += 1
                self.bb_drops.append((x, y))
                self.bb_drop_cards.append(self.selected)
                self.battle_start = time.monotonic()  # the stage runs on after the last drop
                if self.damage_t0 is None:
                    self.damage_t0 = self.battle_start
        elif s == "home":
            if hit == "btn_attack":
                self.state = "multiplayer"
            elif hit == "army":
                self.state = "train"
            elif hit == "builder":
                self.state = "builder"
        elif s == "multiplayer":
            if hit == "btn_find_match" and self.bounce_home > 0:  # tests: back to the village
                self.bounce_home -= 1
                self.state = "home"
            elif hit == "btn_find_match":
                if not any(self.troops.values()):  # armies refill instantly, as in the real game
                    self.troops = dict(self.army)
                self._new_base()
                self.state = "scout"
            elif hit == "close" or (hit is None and x > 820):  # tap beside the panel
                self.state = "home"
        elif s == "train":
            if hit and hit.startswith("train_") and hit != "train_window":
                self.troops = dict(self.army)
                self.storage["elixir"] = max(0, self.storage["elixir"] - 60_000)
            elif hit == "close":
                self.state = "home"
        elif s == "builder":
            if hit == "builder_wall_entry":
                # wrong_building: the tap lands on another row (the list was still gliding)
                self.state = "other_selected" if self.wrong_building else "wall_selected"
            elif hit == "builder_close":
                self.state = "home"
        elif s in ("wall_selected", "other_selected"):
            if hit in ("btn_upgrade_gold", "btn_upgrade_elixir"):
                self.pending = "gold" if hit == "btn_upgrade_gold" else "elixir"
                self.state = "wall_confirm" if s == "wall_selected" else "other_confirm"
            elif hit == "close":
                self.state = "home"
        elif s in ("wall_confirm", "other_confirm"):
            if hit == "confirm" and s == "other_confirm":
                self.wrong_upgrades += 1
            elif hit == "confirm" and self.storage[self.pending] >= 300_000:
                self.storage[self.pending] -= 300_000
            elif hit == "confirm":  # not enough loot: a gem offer, or the Shop
                self.state = "gem_offer" if self.gem_offer else "shop"
                return
            if hit == "upgrade_x" and self.keep_selection and s == "wall_confirm":
                self.state = "wall_selected"
            elif hit in ("confirm", "upgrade_x"):
                self.state = "home"
        elif s == "gem_offer":
            if hit == "gem_buy_gems":
                self.gems_spent += 1
                self.storage[self.pending] -= self.storage[self.pending]
                self.state = "home"
            elif hit == "gem_buy_close":
                self.state = "wall_confirm"  # back to the Wall dialog behind it
        elif s in ("scout", "battle"):
            if hit == "btn_next" and s == "scout":
                self._new_base()
            elif hit == "btn_end_battle":  # scouting: leave without a dialog
                self.state = "home"
            elif hit == "btn_surrender":   # mid-battle: asks "Surrender?" first
                self.state = "end_confirm"
            else:
                slot = self._troop_slot_at(x, y)
                if slot is not None:
                    self.selected = slot
                elif self.selected is not None and hit is None and y < 790 \
                        and self.troops.get(self.selected, 0) > 0:
                    self.troops[self.selected] -= 1
                    self.deployed += 1
                    self.battle_start = time.monotonic()  # runs on after the last drop
                    if s == "scout":
                        self.state = "battle"
        elif s == "end_confirm":
            if hit == "btn_okay":
                self._finish_battle()
        elif s == "shop":
            if hit == "shop_x":
                self.state = "home"
        elif s == "results" and self.on_builder:
            if hit == "bb_btn_return_home":
                self.bb_storage["gold"] += self.result["gold"]
                self.state = "bb_home"
        elif s == "results":
            if hit == "btn_return_home":
                for k in self.storage:
                    self.storage[k] = min(12_000_000 if k != "dark" else 300_000,
                                          self.storage[k] + self.result[k])
                self.state = "home"

    # -- rendering ------------------------------------------------------------------------
    def _render(self) -> np.ndarray:
        s = self.state
        img = np.full((H, W, 3), MAP_BG, np.uint8)
        if s in ("home", "wall_selected", "wall_confirm", "other_selected", "other_confirm"):
            _draw_number(img, "home_gold", self.storage["gold"])
            _draw_number(img, "home_elixir", self.storage["elixir"])
            _draw_number(img, "home_dark", self.storage["dark"])
        if s in ("multiplayer", "train", "builder"):
            img[:] = (90, 70, 50)
        if s in ("bb_home",):
            img[:] = (60, 110, 120)
        if s in ("bb_battle", "bb_battle2"):
            img[:] = (60, 110, 120)
            for i in range(C.BB_SLOTS):
                cx = int(C.BB_HERO_X if i == 0 else C.BB_TROOP_X0 + (i - 1) * C.BB_TROOP_STEP)
                sy = C.TROOP_BAR_Y
                state = self.bb_cards.get(i)
                col = ((40, 40, 40) if state is None else (200, 80, 160) if state
                       else (130, 130, 130))      # empty slot / in colour / used (grey)
                cv2.rectangle(img, (cx - 44, sy - 65), (cx + 44, sy + 50), col, -1)
            pct = self.damage()
            if pct is not None:
                x, y, w, h = C.REGIONS["bb_damage_pct"]
                cv2.putText(img, f"{pct}%", (x + 10, y + h - 6), FONT, 1.0, (255, 255, 255), 2,
                            cv2.LINE_AA)
        if s in ("scout", "battle", "end_confirm") and not self.on_builder:
            if s != "end_confirm":
                cv2.rectangle(img, (40, 90), (250, 230), (30, 30, 30), -1)
                _draw_number(img, "scout_gold", self.base.gold)
                _draw_number(img, "scout_elixir", self.base.elixir)
                _draw_number(img, "scout_dark", self.base.dark)
                for i, n in self.troops.items():
                    _draw_card(img, i, n, hero=i == HERO_CARD, selected=self.selected == i)
        if s == "results":
            img[:] = (60, 50, 40)
            cv2.putText(img, "VICTORY", (690, 260), FONT, 1.6, (255, 255, 255), 3)
            if self.on_builder:
                _draw_number(img, "bb_result_gold", self.result["gold"])
                _draw_number(img, "bb_result_trophies", self.result["trophies"])
            else:
                _draw_number(img, "result_gold", self.result["gold"])
                _draw_number(img, "result_elixir", self.result["elixir"])
                _draw_number(img, "result_dark", self.result["dark"])
        for name in self._buttons():
            _draw_button(img, name)
        if s == "end_confirm":   # the game darkens the battle behind its dialogs
            x, y, w, h = _rect("btn_surrender")
            img[y:y + h, x:x + w] = (img[y:y + h, x:x + w] * 0.4).astype(np.uint8)
        if s == "bb_cart" and not self.cart:   # an empty cart's Collect button is grey
            x, y, w, h = _rect("bb_cart_collect")
            g = cv2.cvtColor(img[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY)
            img[y:y + h, x:x + w] = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
        if s == "wall_selected":     # "Wall (Level N)" label over the selected wall
            _paste(img, _wall_word(1.8), (500, 650))
        if s in ("wall_confirm", "gem_offer"):  # "Upgrade Wall to Level N?" title
            _paste(img, _wall_word(2.0), (800, 70))
            if self.red_price and self.storage[self.pending] < 300_000:
                cv2.rectangle(img, (1050, 790), (1180, 814), (110, 140, 230), -1)  # red price
        return img


# -- template generation ------------------------------------------------------------------
def make_templates(folder: str | Path) -> Path:
    """Write the sim's templates (buttons, digits) as PNG crops."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    pad = 2
    for name in BUTTONS:
        if not name.startswith(("btn_", "train_window", "builder_window", "builder_wall",
                                "shop_window", "upgrade_window", "bb_btn_", "bb_stage", "bb_battle",
                                "bb_elixir_cart", "bb_cart_window", "bb_star",
                                "gem_buy_dialog", "gem_buy_close")):
            continue
        img = np.full((H, W, 3), MAP_BG, np.uint8)
        _draw_button(img, name)
        x, y, w, h = _rect(name)
        cv2.imwrite(str(folder / f"{name}.png"), img[y + pad:y + h - pad, x + pad:x + w - pad])
    for d in "0123456789":
        img = np.full((60, 60, 3), NUM_BG, np.uint8)
        cv2.putText(img, d, (15, 40), FONT, 1.0, (255, 255, 255), 2, cv2.LINE_AA)
        ys, xs = np.where(img[:, :, 0] > 60)
        cv2.imwrite(str(folder / f"digit_{d}.png"),
                    img[ys.min() - 2:ys.max() + 3, xs.min() - 2:xs.max() + 3])
    return folder
