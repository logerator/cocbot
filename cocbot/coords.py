"""Screen coordinates and regions, in game-picture pixels at 1600x900.

Marked MEASURED: read off logan's own screenshots (home, multiplayer, My Army,
scouting, results, wall selected, wall upgrade dialog) on 2026-12-03. Marked
GUESS: no screenshot of that screen yet. To fix one:
  1. Run `python main.py --capture` on that screen (saved to screenshots/).
  2. Open it in Paint (the cursor position is shown bottom left).
  3. Correct the number below, or override it in config.yaml under `coords:`.

Values are scaled automatically if the game picture isn't 1600x900, as long
as it stays 16:9.
"""
from __future__ import annotations

BASE_W, BASE_H = 1600, 900

POINTS = {
    "attack_button":        (88, 820),    # MEASURED home "Battle" (bottom-left)
    "find_match":           (279, 630),   # MEASURED multiplayer "Find a Match"
    "attack_confirm":       (1353, 768),  # MEASURED My Army "Attack!" (shown after Find a Match)
    "next_base":            (1485, 685),  # MEASURED scouting "Next"
    "end_battle":           (96, 710),    # MEASURED scouting/battle "End Battle"
    "end_battle_confirm":   (947, 560),   # MEASURED "Okay" on the "Surrender?" dialog (mid-battle only)
    "return_home":          (803, 775),   # MEASURED results "Return Home"
    "close_window":         (1472, 122),  # MEASURED red X on My Army (most popups use the same spot)
    "builder_button":       (1517, 726),  # MEASURED builders "2/2" above Build: opens Buildings & Heroes
    "builder_list":         (1390, 450),  # MEASURED middle of the Buildings & Heroes list (scrolls)
    "builder_close":        (1577, 29),   # MEASURED red X on Buildings & Heroes
    "shop_close":           (1550, 55),   # MEASURED red X on the Shop (only ever used to close it)
    "multiplayer_close":    (1200, 500),  # GUESS empty village beside the Multiplayer panel
    "upgrade_button":       (995, 723),   # MEASURED "Upgrade" under a selected wall (4th button)
    "upgrade_confirm":      (1124, 784),  # the GOLD Confirm; the Hammer (magic item) Confirm is at ~870
    "upgrade_close":        (1417, 68),   # MEASURED red X of the Upgrade ... to Level N? dialog  # MEASURED "Confirm" in the Upgrade Wall dialog
    # Only used with battle.quick_train: true (older game versions that queue training)
    "army_button":          (90, 700),    # GUESS
    "quick_train_tab":      (1060, 90),   # GUESS
    # Builder base, MEASURED from logan's screenshots on 2026-12-04.
    "bb_builder_button":    (1483, 712),  # MEASURED builder base builders "1/3": opens Buildings & Heroes
    "bb_upgrade_close":     (1254, 122),  # MEASURED red X of the builder base upgrade dialog
    "bb_upgrade_confirm":   (807, 735),   # MEASURED its one Confirm button (with the price)
    "bb_attack_button":     (88, 805),    # MEASURED builder base "Battle" (crossed axes)
    "bb_find_now":          (1192, 592),  # MEASURED "Find Now!" in the Start Attack window
    "bb_match_close":       (1365, 165),  # MEASURED red X of the Start Attack window
    "bb_end_battle":        (96, 673),    # MEASURED "End Battle" (stage 2, after deploying)
    "bb_cart_collect":      (1180, 762),  # MEASURED "Collect" in the Elixir Cart window
    "bb_cart_close":        (1343, 90),   # MEASURED red X of the Elixir Cart window
    # "Pick a Reward!" cards (event, mid-battle at 30/70/100% damage), MEASURED 2026-12-13:
    # a spot on each card's name, clear of the thumbs-up on the left one.
    "reward_left":          (484, 565),
    "reward_middle":        (806, 565),
    "reward_right":         (1127, 565),
}

# Quick-train saved army slots ("Train" buttons for Army 1/2/3) -- GUESS, quick_train only
QUICK_TRAIN_SLOTS = {
    1: (1300, 330),
    2: (1300, 530),
    3: (1300, 730),
}

# Troop bar during battle: slot 0 is leftmost -- MEASURED (first card, then the dashed slots)
TROOP_BAR_Y = 830
TROOP_BAR_X0 = 295
TROOP_BAR_STEP = 101

# Regions (x, y, w, h) for OCR
REGIONS = {
    # Scouting "Available Loot" numbers, top-left -- MEASURED gold/elixir
    "scout_gold":    (66, 90, 170, 32),
    "scout_elixir":  (66, 131, 170, 32),
    "scout_dark":    (66, 172, 170, 32),   # GUESS: only shown once dark elixir unlocks (TH7)
    # Battle progress -- MEASURED from logan's 1-star screenshot
    "damage_box":    (1380, 670, 215, 75),  # "Overall Damage" box, bottom-right
    "star_box":      (1380, 690, 110, 45),  # where the stars light up inside it
    "reward_banner": (480, 100, 640, 110),  # "Pick a Reward!" banner over the cards
    "loot_panel":    (30, 70, 220, 100),    # "Available Loot" numbers, top-left
    # Results screen "You got:" numbers -- MEASURED gold/elixir
    "result_gold":   (621, 420, 224, 47),
    "result_elixir": (621, 485, 224, 47),
    "result_dark":   (621, 550, 224, 47),
    # The "You got:" rows (gold, elixir, dark once unlocked), read top to bottom with the
    # shipped scouting digits. Their heights change with the number of rows, and on a
    # high Town Hall the fixed regions above read nothing at all.
    "result_band":   (560, 370, 330, 240),  # GUESS: next row down once dark elixir unlocks
    # Home storage totals, top-right -- MEASURED gold/elixir
    "home_gold":     (1320, 22, 225, 36),
    "home_elixir":   (1320, 74, 225, 36),
    # GUESS: below TH7 this row shows gems, not dark elixir. Fine for walls, which never use dark.
    "home_dark":     (1320, 126, 225, 36),
    # MEASURED: a builder-list row's price, relative to the centre of the word "Wall"
    # found by builder_wall_entry.png (x/y are offsets, not screen positions)
    "wall_row_price": (170, 8, 135, 28),
    # MEASURED on logan's "Wall x 281" row: the count after "x", same relative offsets
    "wall_row_count": (32, -14, 90, 30),
    # Builder base results "Rewards:" rows -- MEASURED (gold, then trophies; no elixir).
    # Right-aligned up to x~1062 with no thousands spaces: a box ending at 1040 cut the last
    # two digits off "118000" (read 1,180) on logan's results screens.
    "bb_result_gold":     (860, 540, 230, 42),
    "bb_result_trophies": (860, 597, 230, 42),
    # Elixir Cart window: "511000 / 1600000" under Defense Rewards -- MEASURED
    "bb_cart_amount":     (640, 742, 260, 38),
    # Builder base battle "Overall Damage" panel, bottom right (its stars) -- MEASURED
    "bb_damage":          (1340, 650, 260, 110),
    # just its "38%" (white digits, right aligned; room for "100%") -- MEASURED
    "bb_damage_pct":      (1470, 695, 120, 36),
}

# Deployment lines just inside the grass diamond at default zoom, kept clear of the loot
# panel, End Battle, Next and the troop bar -- MEASURED from the scouting screenshots.
EDGES = {
    "top_left":     ((100, 380), (700, 40)),
    "top_right":    ((900, 40), (1500, 380)),
    "bottom_left":  ((100, 440), (480, 700)),
    "bottom_right": ((1500, 440), (1120, 700)),
}


# Builder base drop lines with the camera zoomed all the way out (the bot zooms out before
# each stage's drop): near the outer edge of the map, outside the red no-deploy line, and
# clear of the Boost buttons, End Battle, the timer and the troop bar -- MEASURED from
# logan's zoomed-out stage 1 and stage 2 screenshots (2026-12-04), inside both maps.
BB_EDGES = {
    "top_left":     ((330, 345), (700, 130)),
    "top_right":    ((920, 130), (1270, 330)),
    "bottom_left":  ((330, 420), (760, 650)),
    "bottom_right": ((1270, 420), (900, 640)),
}

# Builder base troop bar -- MEASURED: the hero card (Battle Machine/Copter) first, then
# one card per troop group; stage 2 adds its cards after them.
BB_HERO_X = 268
BB_TROOP_X0 = 388
BB_TROOP_STEP = 105.6
BB_SLOTS = 10


class Coords:
    """Scaled lookup of the tables above, with config overrides."""

    def __init__(self, width: int = BASE_W, height: int = BASE_H, overrides: dict | None = None,
                 edges: dict | None = None):
        self.sx = width / BASE_W
        self.sy = height / BASE_H
        self.edges = dict(edges or EDGES)
        self.points = dict(POINTS)
        self.regions = dict(REGIONS)
        for k, v in (overrides or {}).items():
            if k in self.points:
                self.points[k] = tuple(v)
            elif k in self.regions:
                self.regions[k] = tuple(v)

    def builder(self) -> "Coords":
        """The same lookup with the builder base's drop lines."""
        c = Coords(1, 1, edges=BB_EDGES)
        c.sx, c.sy, c.points, c.regions = self.sx, self.sy, self.points, self.regions
        return c

    def p(self, name: str) -> tuple[int, int]:
        x, y = self.points[name]
        return round(x * self.sx), round(y * self.sy)

    def r(self, name: str) -> tuple[int, int, int, int]:
        x, y, w, h = self.regions[name]
        return round(x * self.sx), round(y * self.sy), round(w * self.sx), round(h * self.sy)

    def scale(self, x: float, y: float) -> tuple[int, int]:
        return round(x * self.sx), round(y * self.sy)

    def quick_train(self, slot: int) -> tuple[int, int]:
        return self.scale(*QUICK_TRAIN_SLOTS[slot])

    def bb_card(self, index: int) -> tuple[int, int]:
        """Builder base troop bar card: 0 = the hero, 1.. = troop groups."""
        x = BB_HERO_X if index == 0 else BB_TROOP_X0 + (index - 1) * BB_TROOP_STEP
        return self.scale(x, TROOP_BAR_Y)

    def troop_slot(self, index: int) -> tuple[int, int]:
        return self.scale(TROOP_BAR_X0 + index * TROOP_BAR_STEP, TROOP_BAR_Y)

    def centre(self) -> tuple[int, int]:
        """Middle of the base when zoomed out: the average of the deploy edges' ends."""
        pts = [p for e in self.edges.values() for p in e]
        return self.scale(sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))

    def edge(self, name: str) -> tuple[tuple[int, int], tuple[int, int]]:
        a, b = self.edges[name]
        return self.scale(*a), self.scale(*b)
