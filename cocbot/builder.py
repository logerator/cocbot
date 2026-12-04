"""Builder base mode: a separate farming loop for the builder base.

  take the boat to the builder base -> Battle -> Find Now! -> drop every card in the
  troop bar on a random edge -> stage 2: drop the cards that are left -> wait for the
  results -> read the gold and trophies -> Return Home (back on the builder base) -> repeat

There is no scouting (the builder base has no Next button) and no walls. The army is
the one set in the game: the bot drops whichever troop bar cards are in colour. Like the
village loop it only acts on screens it recognises from templates; anything else stops
the bot with a screenshot instead of a blind tap. Screens and spots were measured from
logan's screenshots (2026-12-04).
"""
from __future__ import annotations

import random
import time

from . import attack, config
from .coords import BB_SLOTS
from .loot import Loot
from .vision import crop, find_one, has_digit_templates, read_rows

# Templates builder base mode can't run without (all shipped in templates/). The boat
# back to the village is only needed to switch back, so it is checked when that happens.
REQUIRED = ["boat_to_builder", "bb_btn_attack", "bb_btn_find_now", "bb_battle",
            "bb_btn_return_home"]
EDGES = ["top_left", "top_right", "bottom_left", "bottom_right"]
HERO_ABILITY_EVERY = 6.0   # s between taps on the hero's card (fires its ability when ready)


def available_cards(img, coords) -> list[int]:
    """Troop bar cards that can still be dropped: in colour. Used cards turn grey and
    empty slots are dark (measured: colour ~80+ saturation, grey 0, empty ~45 brightness)."""
    import cv2
    out = []
    for i in range(BB_SLOTS):
        x, y = coords.bb_card(i)
        w, h = coords.scale(35, 35)
        part = img[max(0, y - h):y + h, max(0, x - w):x + w]
        if part.size == 0:
            continue
        hsv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV)
        if hsv[..., 1].mean() > 40 and hsv[..., 2].mean() > 100:
            out.append(i)
    return out


class BuilderBase:
    def __init__(self, bot, rng: random.Random | None = None):
        self.bot = bot
        self.rng = rng or random.Random()

    def missing_templates(self) -> list[str]:
        return [t for t in REQUIRED if not self.bot.t.has(t)]

    def cycle(self) -> None:
        b = self.bot
        missing = self.missing_templates()
        if missing:
            raise RuntimeError("Builder base mode needs these pictures in templates/: "
                               + ", ".join(f"{m}.png" for m in missing)
                               + ". See templates/README.md.")
        b.go_home("bb_home")
        img = self.find_match()
        self.fight(img)

    # -- matchmaking ----------------------------------------------------------------
    def find_match(self):
        """Battle -> Find Now! -> wait out matchmaking until the battle shows."""
        b = self.bot
        b.tracker.phase("searching")
        b.emit("status", "Builder base: finding a match")
        started = time.monotonic()
        for _ in range(3):
            b.tap_tpl("bb_btn_attack", "bb_attack_button", wait=1.5)
            img = b.wait_for("bb_match", timeout=6)
            if img is None:
                if b.screen()[0] == "bb_home":  # the tap was ignored: press Battle again
                    continue
                raise b.stuck("Pressed Battle on the builder base but the Start Attack "
                              "window didn't show.")
            b.tap_tpl("bb_btn_find_now", "bb_find_now", img, wait=1.5)
            end = time.monotonic() + 60
            seen = {"bb_match": 0, "bb_home": 0}
            while time.monotonic() < end:
                name, shot = b.screen()
                if name == "battle":
                    b.tracker.record_search(0, time.monotonic() - started)
                    return shot
                for k in seen:  # only steady reads count; one frame can be a passing capture
                    seen[k] = seen[k] + 1 if name == k else 0
                if seen["bb_match"] >= 3:
                    b.emit("log", "Still on Start Attack, pressing Find Now again")
                    b.tap_tpl("bb_btn_find_now", "bb_find_now", shot, wait=1.5)
                    seen["bb_match"] = 0
                if seen["bb_home"] >= 3:
                    break  # back on the builder base: press Battle again
                b.wait(1.0)
            else:
                raise b.stuck("Pressed Find Now but no builder base battle started.")
        raise b.stuck("Couldn't start a builder base battle.")

    # -- battle -------------------------------------------------------------------------
    def deploy(self, img, coords) -> tuple[str, bool]:
        """Drop every card still in colour on one random edge, a random spacing apart, the
        hero at a random spot among them. Returns (edge, whether the hero went in)."""
        b = self.bot
        s = b.settings()
        bb, bs = s["builder_base"], s["battle"]
        cards = available_cards(img, coords)
        side = self.rng.choice(EDGES)
        if not cards:
            b.emit("log", "No troop cards left to drop")
            return side, False
        a, z = coords.edge(side)
        gap = config.range_setting(bb, "spacing", (0.06, 0.14))
        spots = attack.spaced_points(a, z, len(cards), gap, self.rng)
        while len(spots) < len(cards):   # more cards than fit: double up at random spots
            spots.append(self.rng.choice(spots))
        self.rng.shuffle(spots)
        interval = config.range_setting(bs, "tap_interval", attack.TAP_INTERVAL, top=5)
        for card, spot in zip(cards, spots):
            if b.stop.is_set():
                break
            b.d.tap(*coords.bb_card(card), wait=0.2)
            b.d.tap(*spot, wait=self.rng.uniform(*interval))
        return side, 0 in cards

    def watch(self, coords, s: dict, hero: bool) -> tuple[str | None, bool]:
        """Wait for the results. The game ends a builder base battle by itself once every
        troop is down, so there's no idle check. When stage 2 starts ("Battle starts in"
        again), drop what's left. Returns (why to end it, or None if it ended; stage 2)."""
        b = self.bot
        start = last_ability = time.monotonic()
        cap = s.get("wait_after_deploy", 200)
        stage2, starts_seen = False, 0
        while time.monotonic() - start < cap:
            name, img = b.screen()
            if name == "results":
                return None, stage2
            # "Battle starts in" shows before each stage's first drop. Seen steadily a few
            # seconds after our drops, it means stage 2 is waiting for troops.
            countdown = find_one(img, b.t.get("bb_stage2", warn=False), b.thr())
            starts_seen = starts_seen + 1 if countdown else 0
            if not stage2 and starts_seen >= 2 and time.monotonic() - start > 4:
                stage2 = True
                b.emit("log", "Stage 2: dropping the cards that are left")
                b.emit("status", "Builder base: attacking stage 2")
                side, hero = self.deploy(img, coords)
                last_ability = time.monotonic()
                continue
            if hero and time.monotonic() - last_ability >= HERO_ABILITY_EVERY:
                b.d.tap(*coords.bb_card(0), wait=0.2)   # the hero's ability, once charged
                last_ability = time.monotonic()
            b.wait(1.5)
        return f"time limit ({cap}s)", stage2

    def fight(self, img) -> None:
        b = self.bot
        s = b.settings()["builder_base"]
        b.tracker.phase("attacking")
        started = time.monotonic()
        coords = b.c.builder()
        b.emit("status", "Builder base: attacking")
        b.wait(1.0)   # let the troop bar finish sliding in
        img = b.d.screenshot()
        side, hero = self.deploy(img, coords)
        reason, stage2 = self.watch(coords, s, hero)
        if reason:
            b.emit("log", f"Ending builder base battle: {reason}")
            b.end_battle()
        img = b.wait_for("results", timeout=s.get("max_seconds", 240))
        if img is None:
            raise b.stuck("The builder base results screen never appeared.")
        self._trophies = 0
        won, img = b.read_results(img, self.results_loot)
        b.tracker.record_builder_attack(won, side=side.replace("_", " "),
                                        seconds=time.monotonic() - started, stage2=stage2,
                                        trophies=self._trophies)
        b.emit("log", f"Won {won.gold:,}g and {self._trophies} trophies on the builder base")
        if img is not None:
            b.tap_tpl("bb_btn_return_home", "return_home", img, wait=2)

    def results_loot(self, img) -> Loot:
        """Gold on the builder base results screen (trophies kept in self._trophies).
        Builder base battles pay gold only; elixir comes from the star bonus."""
        b = self.bot
        if has_digit_templates(b.t, "scout_digit"):
            def row(region):
                got = read_rows(crop(img, b.c.r(region)), b.t, "scout_digit")
                return got[0] if got else 0
        else:
            def row(region):
                return b.number(img, region)
        self._trophies = row("bb_result_trophies")
        return Loot(row("bb_result_gold"), 0, 0)
