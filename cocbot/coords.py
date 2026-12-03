"""Screen coordinates and regions.

!!! GUESSES !!!
Every value here is an estimate for the game window at 1600x900 (client area,
without the title bar).
They have NOT been checked against a real screen. Before the first run:
  1. Run `python main.py --capture` to save a screenshot to screenshots/.
  2. Open it in Paint (the cursor position is shown bottom left).
  3. Correct the numbers below, or override them in config.yaml under `coords:`.

Values are written for 1600x900 and scaled automatically to the real
size of the game window, so a 1920x1080 window still roughly works. Keep the
window 16:9: other shapes add black bars and shift everything.
"""
from __future__ import annotations

BASE_W, BASE_H = 1600, 900

# Points (x, y) -- GUESS
POINTS = {
    "attack_button":        (90, 820),    # home screen, bottom-left "Attack!"
    "find_match":           (300, 620),   # multiplayer screen "Find a Match"
    "attack_confirm":       (1350, 700),  # army screen confirm, if shown
    "next_base":            (1480, 720),  # scouting "Next"
    "end_battle":           (90, 750),    # in-battle "End Battle" / "Surrender"
    "end_battle_confirm":   (960, 600),   # "Okay" on surrender dialog
    "return_home":          (800, 800),   # results screen "Return Home"
    "army_button":          (90, 700),    # home screen "Army" (train) button
    "quick_train_tab":      (1060, 90),   # train window, Quick Train tab
    "close_window":         (1500, 80),   # red X on most popups
    "builder_button":       (800, 40),    # top-centre builder menu
    "upgrade_button":       (800, 820),   # bottom bar "Upgrade" after selecting a building
    "upgrade_confirm":      (1000, 680),  # confirm dialog "Upgrade with ..."
}

# Quick-train saved army slots ("Train" buttons for Army 1/2/3) -- GUESS
QUICK_TRAIN_SLOTS = {
    1: (1300, 330),
    2: (1300, 530),
    3: (1300, 730),
}

# Troop bar during battle: slot 0 is leftmost -- GUESS
TROOP_BAR_Y = 830
TROOP_BAR_X0 = 190
TROOP_BAR_STEP = 105

# Regions (x, y, w, h) for OCR -- GUESS
REGIONS = {
    # Scouting screen: "Available loot" numbers top-left
    "scout_gold":    (45, 95, 200, 40),
    "scout_elixir":  (45, 140, 200, 40),
    "scout_dark":    (45, 185, 200, 40),
    # Results screen: loot gained, centre
    "result_gold":   (640, 330, 260, 50),
    "result_elixir": (640, 395, 260, 50),
    "result_dark":   (640, 460, 260, 50),
    # Home screen storage totals, top-right
    "home_gold":     (1250, 25, 230, 40),
    "home_elixir":   (1250, 90, 230, 40),
    "home_dark":     (1250, 155, 230, 40),
}

# Deployment lines: the four diamond edges of the map at default zoom -- GUESS
# Each edge is ((x1, y1), (x2, y2)). Troops are dropped along these lines.
EDGES = {
    "top_left":     ((180, 430), (790, 20)),
    "top_right":    ((810, 20), (1420, 430)),
    "bottom_left":  ((180, 470), (640, 780)),   # stops above the troop bar
    "bottom_right": ((1420, 470), (960, 780)),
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

    def edge(self, name: str) -> tuple[tuple[int, int], tuple[int, int]]:
        a, b = EDGES[name]
        return self.scale(*a), self.scale(*b)
