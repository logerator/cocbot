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
}

# Deployment lines just inside the grass diamond at default zoom, kept clear of the loot
# panel, End Battle, Next and the troop bar -- MEASURED from the scouting screenshots.
EDGES = {
    "top_left":     ((100, 380), (700, 40)),
    "top_right":    ((900, 40), (1500, 380)),
    "bottom_left":  ((100, 440), (480, 700)),
    "bottom_right": ((1500, 440), (1120, 700)),
}


class Coords:
    """Scaled lookup of the tables above, with config overrides."""

    def __init__(self, width: int = BASE_W, height: int = BASE_H, overrides: dict | None = None):
        self.sx = width / BASE_W
        self.sy = height / BASE_H
        self.points = dict(POINTS)
        self.regions = dict(REGIONS)
        for k, v in (overrides or {}).items():
            if k in self.points:
                self.points[k] = tuple(v)
            elif k in self.regions:
                self.regions[k] = tuple(v)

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

    def troop_slot(self, index: int) -> tuple[int, int]:
        return self.scale(TROOP_BAR_X0 + index * TROOP_BAR_STEP, TROOP_BAR_Y)

    def centre(self) -> tuple[int, int]:
        """Middle of the base when zoomed out: the average of the deploy edges' ends."""
        pts = [p for e in EDGES.values() for p in e]
        return self.scale(sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))

    def edge(self, name: str) -> tuple[tuple[int, int], tuple[int, int]]:
        a, b = EDGES[name]
        return self.scale(*a), self.scale(*b)
