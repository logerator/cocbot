"""Builder base mode: a separate farming loop for the builder base.

  (started on the builder base) -> Battle -> Find Now! -> drop every card in the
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
from .vision import crop, find_one, has_digit_templates, read_groups, read_rows

# Templates builder base mode can't run without (all shipped in templates/).
REQUIRED = ["bb_btn_attack", "bb_btn_find_now", "bb_battle",
            "bb_btn_return_home"]
EDGES = ["top_left", "top_right", "bottom_left", "bottom_right"]
DEPLOY_ABILITY_DELAY = 0.5  # "on deploy": tap the card again this long after the drop
CART_THRESHOLD = 0.75      # the cart is a 3D object on varying ground: matched at 0.94+
                           # on logan's screens, nothing else above 0.52
# The cart's size depends on the zoom: the templates were cut zoomed out, and at other
# zooms it measured 0.65-0.8 of that. Every size from 1.3 down to 0.4 is tried.
CART_SCALES = tuple(round(1.3 - i * 0.05, 2) for i in range(19))
# The cart pictures are matched from this share of their height down: the cart's body.
CART_BODY_FROM = 0.45
REDEPLOY_SECONDS = 8       # after a stage's drop, keep dropping cards that turn up in
                           # colour this long (the troop bar can still be sliding in)
DAMAGE_CHANGE = 25         # pixels of the "38%" that must differ to count as a change
DAMAGE_MIN = 30            # fewer white pixels than this: the % isn't on screen
DAMAGE_GRACE = 10          # extra seconds allowed before a stage's first damage
CART_ZOOM_TICKS = 15
BATTLE_ZOOM_TICKS = 15     # mouse wheel notches before each stage's drop: all the way out
CART_SCROLL = ((800, 260), (800, 640))   # drag from open ground above the base, downward


def collect_ready(img, coords) -> bool:
    """Whether the Elixir Cart's Collect button is green (grey = nothing to collect;
    measured saturation 0 when empty)."""
    import cv2
    x, y = coords.p("bb_cart_collect")
    w, h = coords.scale(90, 28)
    part = img[y - h:y + h, x - w:x + w]
    return part.size > 0 and cv2.cvtColor(part, cv2.COLOR_BGR2HSV)[..., 1].mean() > 60


def occupied_cards(img, coords) -> list[int]:
    """Troop bar slots holding a card, in colour or grey (measured brightness: colour
    ~123, grey ~87, empty slots 43-62)."""
    import cv2
    out = []
    for i in range(BB_SLOTS):
        x, y = coords.bb_card(i)
        w, h = coords.scale(35, 35)
        part = img[max(0, y - h):y + h, max(0, x - w):x + w]
        if part.size and cv2.cvtColor(part, cv2.COLOR_BGR2HSV)[..., 2].mean() > 70:
            out.append(i)
    return out


def damage_mask(img, coords):
    """The white digits of the Overall Damage % (bottom right) as a mask, or None when
    it isn't on screen (it shows once troops are down)."""
    import cv2
    part = crop(img, coords.r("bb_damage_pct"))
    if part.size == 0:
        return None
    hsv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV)
    mask = (hsv[..., 2] > 200) & (hsv[..., 1] < 50)
    return mask if mask.sum() >= DAMAGE_MIN else None


CART_MAX = 1_600_000
CART_BAR = (642, 775, 385)   # the Elixir Cart window's fill bar: start x, row, full length
CART_BAR_SLACK = 40_000      # how far the digits may be from the bar's estimate


def cart_bar_amount(img, coords) -> int | None:
    """The elixir in the cart judged from its purple fill bar (measured: 511,000 fills to
    x 762, an empty cart's bar has no purple past the drop icon). None without any fill."""
    import cv2
    x0, y = coords.scale(CART_BAR[0], CART_BAR[1])
    length = coords.scale(CART_BAR[2], 0)[0]
    if y >= img.shape[0] or x0 + length > img.shape[1]:
        return None
    row = cv2.cvtColor(img[y:y + 1, x0:x0 + length], cv2.COLOR_BGR2HSV)[0]
    purple = (row[:, 0] > 125) & (row[:, 0] < 160) & (row[:, 1] > 100) & (row[:, 2] > 120)
    run, gap = 0, 0
    for i, p in enumerate(purple):
        if p:
            run, gap = i + 1, 0
        else:
            gap += 1
            if gap > 6:     # past the end of the fill
                break
    # No purple at all: an empty cart (never collected, its button is grey) or a window
    # that doesn't look like logan's; either way the bar can't vouch for anything.
    return round(CART_MAX * run / length) if run else None


# Builder base battle screen areas no drop may land in (1600x900): the labels and timer at
# the top, Boost Army / Boost Heroes, End Battle and the troop bar -- MEASURED.
BB_NO_DROP = [(0, 0, 1600, 95), (180, 640, 450, 75), (15, 640, 170, 75), (0, 725, 1600, 175),
              (1370, 650, 230, 75),
              (1290, 0, 310, 250), (1460, 385, 140, 140)]   # + the bot's no-tap zones
RED_MARGIN = 18      # px a drop goes past the red no-deploy line
# The camera sits differently on each map once zoomed out (logan's maps put the edge of the
# deployable ground anywhere from the measured lines to near the screen's edge), so drops
# start on the measured lines pushed this far out from the middle, and the first troop
# walks in PROBE_STEP px at a time until it lands. The rest go at that distance.
EDGE_OUT = 1.7
PROBE_STEP = 35
PROBE_TRIES = 14
FOLLOW_OUT = 50      # px further out than the first troop's landing spot the others start
LAND_STEPS = (-35, -70, -110, -160, -220)   # px in a card that didn't land goes again
LAND_WAIT = 0.4      # s for a card that landed to turn grey


def red_line_mask(img, coords):
    """The thin red no-deploy line drawn around the base before the first drop. MEASURED
    on logan's stage 1 screen: a dim crimson, often dashed (BGR ~82,63,82 to 107,62,81: red
    well above green) on blue-grey ground. Only long thin runs count, so a stray torch or
    a gold building doesn't; no line = all False."""
    import cv2
    import numpy as np
    px = img.astype(np.int16)
    b, g, r = px[..., 0], px[..., 1], px[..., 2]
    mask = ((r - g >= 16) & (r >= b - 35) & (r <= b + 30) & (r > 55)).astype(np.uint8)
    for x, y, w, h in BB_NO_DROP:
        x, y = coords.scale(x, y)
        w, h = coords.scale(w, h)
        mask[y:y + h, x:x + w] = 0
    near = cv2.dilate(mask, np.ones((7, 7), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(near)
    long_, _ = coords.scale(100, 0)
    lines = [i for i in range(1, n)
             if max(stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]) > long_
             and stats[i, cv2.CC_STAT_AREA] < 0.2 * stats[i, cv2.CC_STAT_WIDTH]
             * stats[i, cv2.CC_STAT_HEIGHT]]
    return np.isin(labels, lines) & (mask > 0) if lines else np.zeros(mask.shape, bool)


def safe_drop_spot(spot, coords) -> bool:
    x, y = spot
    w, h = coords.scale(1600, 900)
    if not (10 <= x < w - 10 and 10 <= y < h - 10):
        return False
    for bx, by, bw, bh in BB_NO_DROP:
        bx, by = coords.scale(bx, by)
        bw, bh = coords.scale(bw, bh)
        if bx <= x < bx + bw and by <= y < by + bh:
            return False
    return True


def red_line_hull(mask):
    """The red line's outline as a convex polygon (it is dashed, so its pixels alone leave
    gaps a ray can slip through), or None when there's no line."""
    import cv2
    import numpy as np
    ys, xs = np.nonzero(mask)
    if len(xs) < 50:
        return None
    return cv2.convexHull(np.column_stack([xs, ys]).astype(np.int32))


def clear_of_red(spot, hull, margin: int, centre):
    """Move `spot` straight out from the map's middle until it is `margin` px outside the
    red line. Unchanged when it already is. (From the map's middle, not the line's: walls
    can pass for bits of the line, and a lopsided outline would send spots sideways.)"""
    import cv2
    import math
    if cv2.pointPolygonTest(hull, (float(spot[0]), float(spot[1])), True) <= -margin:
        return spot
    cx, cy = centre
    dx, dy = spot[0] - cx, spot[1] - cy
    dist = math.hypot(dx, dy)
    if dist < 1:
        return spot
    ux, uy = dx / dist, dy / dist
    t = dist
    while t < dist + 2000:
        t += 2
        p = (cx + ux * t, cy + uy * t)
        if cv2.pointPolygonTest(hull, p, True) <= -margin:
            return round(p[0]), round(p[1])
    return spot


def hug_red(spot, hull, margin: int, centre):
    """`spot` moved toward the map's middle until it is just `margin` px outside the red
    line: as close to the base as a drop may go, on that side."""
    import cv2
    import math
    spot = clear_of_red(spot, hull, margin, centre)
    cx, cy = centre
    dx, dy = cx - spot[0], cy - spot[1]
    dist = math.hypot(dx, dy)
    if dist < 1:
        return spot
    ux, uy = dx / dist, dy / dist
    best, t = spot, 0.0
    while t < dist:
        t += 2
        p = (spot[0] + ux * t, spot[1] + uy * t)
        if cv2.pointPolygonTest(hull, p, True) > -margin:
            break
        best = (round(p[0]), round(p[1]))
    return best


def available_cards(img, coords) -> list[int]:
    """Troop bar cards that can still be dropped. MEASURED on logan's screens: a troop card
    not yet dropped has a bright purple strip along its top (HSV ~141,190,224); a used one
    is grey there, a troop still alive from stage 1 dark blue with a health bar, an empty
    slot dark. (The card's brightness alone misled: on a darker map an unused card was
    93, under the old cut of 100.) The hero card has no strip: in colour = not dropped."""
    import cv2
    out = []
    for i in range(BB_SLOTS):
        x, y = coords.bb_card(i)
        if i == 0:
            w, h = coords.scale(35, 35)
            part = img[max(0, y - h):y + h, max(0, x - w):x + w]
            if part.size == 0:
                continue
            hsv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV)
            if hsv[..., 1].mean() > 40 and hsv[..., 2].mean() > 100:
                out.append(i)
            continue
        x0, y0 = coords.scale(5, 60)
        x1, y1 = coords.scale(38, 46)
        part = img[max(0, y - y0):max(0, y - y1), x + x0:x + x1]
        if part.size == 0:
            continue
        hh, ss, vv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV).reshape(-1, 3).mean(0)
        if 125 < hh < 160 and ss > 120 and vv > 170:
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
        self.collect_cart()       # the bot's cycle has already brought it to bb_home
        b.builder_walls()
        img = self.find_match()
        self.fight(img)

    # -- Elixir Cart ------------------------------------------------------------------
    def collect_cart(self) -> None:
        """Every cart_every_minutes, open the Elixir Cart and press Collect if it's green.

        The cart fills with defense rewards (elixir for the village, up to 1.6M). Its
        Collect button is grey while it's empty, so nothing is tapped then. The cart is
        found by its picture at a few sizes. It's only in view with the camera zoomed all
        the way out and scrolled up (logan, 2026-12-04), so when it isn't found the bot
        does that (mouse wheel, then a drag down on the open ground above the base) and
        looks again; still nothing, and it's skipped until next time.
        """
        b = self.bot
        every = float(b.settings()["builder_base"].get("cart_every_minutes", 30) or 0)
        last = getattr(b, "_cart_checked", None)
        if every <= 0 or (last is not None and time.monotonic() - last < every * 60):
            return
        b._cart_checked = time.monotonic()
        img = b.d.screenshot()
        hit = self.find_cart(img)
        if not hit and hasattr(b.d, "zoom_out"):
            b.emit("status", "Builder base: zooming out to find the Elixir Cart")
            b.d.zoom_out(CART_ZOOM_TICKS,
                         bool(b.cfg["connection"].get("zoom_with_ctrl", False)))
            hit = self.find_cart(b.d.screenshot())
        if not hit and hasattr(b.d, "swipe"):
            # Dragging the ground down scrolls the camera up, toward the cart. Nothing is
            # selected on the builder base home, so a drag only moves the camera.
            b.d.swipe(*b.c.scale(*CART_SCROLL[0]), *b.c.scale(*CART_SCROLL[1]), wait=1.5)
            for _ in range(2):   # the camera can still be gliding after the drag
                img = b.d.screenshot()
                hit = self.find_cart(img)
                if hit:
                    break
                b.wait(1.0)
        if not hit:
            path = self.save_miss(img)
            b.emit("log", f"Elixir Cart not in view (best match {self._cart_score:.2f}, "
                          f"needs {CART_THRESHOLD}); trying again later"
                   + (f". Screen saved to {path}" if path else ""))
            return
        b.emit("status", "Builder base: checking the Elixir Cart")
        from .bot import UnsafeTap
        try:
            b.d.tap(*hit, wait=1.5)
        except UnsafeTap as e:   # the guard refused (cart under the resource bars)
            b.emit("log", f"Didn't tap the Elixir Cart: {e}")
            return
        if b.wait_for("bb_cart", timeout=4, poll=0.5) is None:
            b.emit("log", "The Elixir Cart window didn't open (a tap on its bubble may have "
                          "collected it straight away); trying again later")
            b.go_home("bb_home")
            return
        img = b.d.screenshot()
        if collect_ready(img, b.c):
            amount = self.cart_amount(img)
            b.d.tap(*b.c.p("bb_cart_collect"), wait=1.5)
            b.tracker.record_cart(amount or 0)
            b.emit("log", f"Collected {amount:,} elixir from the Elixir Cart" if amount
                   else "Collected the Elixir Cart")
        else:
            b.emit("log", "Elixir Cart is empty")
        b.go_home("bb_home")   # closes the window (its X, once it's surely the cart)

    def cart_match(self, img) -> tuple[float, tuple[int, int] | None]:
        """The best match of the cart's body at every size: (score, centre of the body).

        Only the lower part of each cart picture is matched (CART_BODY_FROM down): the
        bubble above the cart changes (elixir drop, axes, none) and so does the ground
        around it, and whole pictures kept missing a cart in plain view (0.65, 0.72)."""
        import cv2
        best = (0.0, None)
        for tpl in self.bot.t.get("bb_elixir_cart", warn=False):
            body = tpl[int(tpl.shape[0] * CART_BODY_FROM):]
            for s in CART_SCALES:
                t = body if s == 1.0 else cv2.resize(
                    body, None, fx=s, fy=s, interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
                th, tw = t.shape[:2]
                if th < 8 or th > img.shape[0] or tw > img.shape[1]:
                    continue
                _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(img, t, cv2.TM_CCOEFF_NORMED))
                if score > best[0]:
                    best = (float(score), (x + tw // 2, y + th // 2))
        return best

    def find_cart(self, img):
        score, hit = self.cart_match(img)
        self._cart_score = score
        return hit if score >= CART_THRESHOLD else None

    def save_miss(self, img) -> str | None:
        """Keep the screen the cart wasn't found on: screenshots/cart_not_found_<time>.png."""
        return self.save_shot(img, "cart_not_found")

    def save_shot(self, img, name: str) -> str | None:
        """Keep the screen as screenshots/<name>_<date>_<time>.png, to send in. Timestamped
        so a second miss doesn't overwrite the first."""
        try:
            import cv2
            from pathlib import Path
            out = Path(__file__).resolve().parent.parent / "screenshots"
            out.mkdir(exist_ok=True)
            path = out / f"{name}_{time.strftime('%Y%m%d_%H%M%S')}.png"
            cv2.imwrite(str(path), img)
            return str(path)
        except Exception:
            return None

    def cart_amount(self, img) -> int | None:
        """The elixir in the cart, from "511000 / 1600000" under Defense Rewards."""
        b = self.bot
        if not has_digit_templates(b.t, "scout_digit"):
            return None
        got = read_groups(crop(img, b.c.r("bb_cart_amount")), b.t, "scout_digit")
        read = got[0] if len(got) >= 2 else None   # two groups: the "/" was seen
        # Cross-check against the purple bar under the number: a missed digit once read
        # 4,420 for a cart that, by its bar, held hundreds of thousands.
        bar = cart_bar_amount(img, b.c)
        if bar is not None and (read is None or abs(read - bar) > max(CART_BAR_SLACK, bar * 0.15)):
            return int(round(bar, -3))
        return read

    # -- matchmaking ----------------------------------------------------------------
    def find_match(self):
        """Battle -> Find Now! -> wait out matchmaking until the battle shows."""
        b = self.bot
        b.tracker.phase("searching")
        b.emit("status", "Builder base: finding a match")
        started = time.monotonic()
        for attempt in range(3):
            b.tap_tpl("bb_btn_attack", "bb_attack_button", wait=1.5)
            img = b.wait_for("bb_match", timeout=6)
            if img is None:
                name, shot = b.screen()
                if name in ("star_bonus", "bb_star_bonus", "reward_crate", "reward_done"):
                    b.go_home("bb_home")  # a Star Bonus popup: collect it, then Battle again
                    continue
                if name == "notify_popup" or (name == "bb_home" and attempt > 0):
                    # a popup over the builder base swallows the tap while Battle still shows
                    # through the dim: Not now / its close X, then Battle again
                    b.clear_popup(shot)
                    continue
                if name == "bb_home":  # the tap was ignored: press Battle again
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
    def zoom_out(self) -> None:
        """Zoom all the way out so the drops land at the real edge of the map (logan,
        2026-12-04); BB_EDGES are measured at that zoom."""
        b = self.bot
        if hasattr(b.d, "zoom_out"):
            b.d.zoom_out(BATTLE_ZOOM_TICKS,
                         bool(b.cfg["connection"].get("zoom_with_ctrl", False)))

    def make_sure_it_started(self, coords, side: str, cards: list[int], s: dict) -> list[int]:
        """After a stage's drop the "Battle starts in" countdown goes away once a troop is
        down. Still there: nothing landed on that side, so whatever is still in colour goes
        again on another side. Still nothing: the screen is saved for logan to send."""
        b = self.bot
        dropped = list(cards)
        others = [e for e in EDGES if e != side]
        self.rng.shuffle(others)
        for other in others[:2]:
            b.wait(0.6)
            img = b.d.screenshot()
            if not find_one(img, b.t.get("bb_stage2", warn=False), b.thr()) or b.stop.is_set():
                return dropped
            again = available_cards(img, coords)
            if not again:
                return dropped
            b.emit("log", f"No troop landed; dropping again on the {other.replace('_', ' ')} side")
            got = self.drop(again, other, coords)
            dropped += [c for c in got if c not in dropped]
        b.wait(0.6)
        img = b.d.screenshot()
        if find_one(img, b.t.get("bb_stage2", warn=False), b.thr()):
            path = self.save_shot(img, "bb_drop_missed")
            b.emit("log", "Troops still didn't land" + (f"; screen saved to {path}" if path
                                                       else ""))
        return dropped

    def deploy(self, img, coords) -> tuple[str, list[int]]:
        """Drop every card still in colour on one random edge, a random spacing apart, the
        hero at a random spot among them. Returns (edge, the cards dropped)."""
        b = self.bot
        cards = available_cards(img, coords)
        side = self.rng.choice(list(EDGES))
        if not cards:
            b.emit("log", "No troop cards left to drop")
            return side, []
        self.see_red_line(img, coords)
        return side, self.drop(cards, side, coords)

    def see_red_line(self, img, coords) -> None:
        """Note the red no-deploy line's outline (only on screen before a stage's first
        drop) for cards set to drop by it."""
        self._hull = red_line_hull(red_line_mask(img, coords)) if img is not None else None

    def outer_spots(self, side: str, n: int, coords) -> list:
        """`n` spots a random spacing apart along the side's measured line pushed out
        EDGE_OUT times from the middle, each pulled back in until clear of the screen's
        edges and buttons."""
        cx, cy = coords.centre()
        a, z = coords.edge(side)
        a, z = ((round(cx + (p[0] - cx) * EDGE_OUT), round(cy + (p[1] - cy) * EDGE_OUT))
                for p in (a, z))
        gap = config.range_setting(self.bot.settings()["builder_base"], "spacing", (0.06, 0.14))
        spots = attack.spaced_points(a, z, n, gap, self.rng) or [((a[0] + z[0]) // 2,
                                                                 (a[1] + z[1]) // 2)]
        while len(spots) < n:   # more cards than fit: double up at random spots
            spots.append(self.rng.choice(spots))
        self.rng.shuffle(spots)
        out = []
        for p in spots:
            f = 1.0
            q = p
            while not safe_drop_spot(q, coords) and f > 0.2:
                f -= 0.02
                q = (round(cx + (p[0] - cx) * f), round(cy + (p[1] - cy) * f))
            out.append(q)
        return out

    def drop(self, cards: list[int], side: str, coords, check: bool = True) -> list[int]:
        """Drop these cards on one side, a random spacing apart, in random order.

        Map edge cards: the hero (logan's tank) starts near the screen's edge and walks in
        until it lands, seen by the "Battle starts in" countdown going away; the troops then
        go at that same distance from the middle, and any that don't land go again a little
        further in. With no countdown to go by (or no hero), the first troop finds the edge
        (the troop bar shows it grey) and the hero goes last onto a spot a troop landed on.
        Red line cards go just outside the red line when it was on screen.
        `check` False (stage 2's taps on grey cards): one quick tap each, no checking."""
        b = self.bot
        bs = b.settings()["battle"]
        spots = dict(zip(cards, self.outer_spots(side, len(cards), coords)))
        if not check or not hasattr(b.d, "screenshot"):
            return self._tap_drops(cards, [spots[c] for c in cards], coords, bs)
        cx, cy = coords.centre()
        placement = b.settings()["builder_base"].get("placement") or {}
        hull = getattr(self, "_hull", None)
        near_red = {c for c in cards
                    if hull is not None and config.placement_for(placement, c) == "red_line"}
        for c in list(near_red):
            q = hug_red(spots[c], hull, RED_MARGIN, (cx, cy))
            if safe_drop_spot(q, coords):
                spots[c] = q
            else:
                near_red.discard(c)
        troops = [c for c in cards if c]
        landed: dict[int, tuple] = {}
        f = None
        probe = None
        hero_down = False
        # The hero leads (it tanks for the troops): before a stage's first drop the
        # "Battle starts in" countdown is up, and it goes away once the hero is down.
        countdown = b.t.get("bb_stage2", warn=False)
        if 0 in cards and 0 not in near_red and countdown is not None \
                and find_one(b.d.screenshot(), countdown, b.thr()):
            gone = lambda img: not find_one(img, countdown, b.thr())  # noqa: E731
            f, at = self._walk_in(0, spots[0], coords, bs, gone, "hero")
            hero_down = at is not None
            if at is not None:
                landed[0] = at
        if f is None:
            probe = next((c for c in troops if c not in near_red), None)
            if probe is not None:
                f, at = self._walk_in(probe, spots[probe], coords, bs,
                                      lambda img: probe not in available_cards(img, coords),
                                      "first troop")
                if at is not None:
                    landed[probe] = at
        rest = [c for c in troops if c not in landed]
        if f is not None:
            for c in rest:
                if c not in near_red:
                    p = spots[c]     # the probe's distance, FOLLOW_OUT px further out:
                    d = max(1.0, ((p[0] - cx) ** 2 + (p[1] - cy) ** 2) ** 0.5)   # the edge
                    g = min(1.0, f + FOLLOW_OUT / d)   # needn't be the same distance all along
                    q = (round(cx + (p[0] - cx) * g), round(cy + (p[1] - cy) * g))
                    spots[c] = q if safe_drop_spot(q, coords) else \
                        (round(cx + (p[0] - cx) * f), round(cy + (p[1] - cy) * f))
        if rest and (f is not None or probe is None):
            landed.update(self._land(rest, spots, coords, bs))
        if 0 in cards and not hero_down and not b.stop.is_set():
            if 0 in near_red:
                at = spots[0]
            elif landed:
                at = self.rng.choice(list(landed.values()))
            elif f is not None:
                at = (round(cx + (spots[0][0] - cx) * f), round(cy + (spots[0][1] - cy) * f))
            else:
                at = spots[0]
            self._tap_drops([0], [at], coords, bs)
        return list(cards)

    def _walk_in(self, card: int, spot, coords, bs, landed, who: str):
        """Drop `card` at `spot`, then PROBE_STEP px further in each time until
        `landed(screenshot)` says it's down. Returns (that spot's distance from the middle
        as a share of `spot`'s, the spot) or (None, None) when it never landed."""
        b = self.bot
        cx, cy = coords.centre()
        dist = max(1.0, ((spot[0] - cx) ** 2 + (spot[1] - cy) ** 2) ** 0.5)
        for k in range(PROBE_TRIES):
            if b.stop.is_set():
                break
            f = 1.0 - k * PROBE_STEP / dist
            if f < 0.15:
                break
            p = (round(cx + (spot[0] - cx) * f), round(cy + (spot[1] - cy) * f))
            if not safe_drop_spot(p, coords):
                continue
            self._tap_drops([card], [p], coords, bs)
            b.wait(LAND_WAIT)
            if landed(b.d.screenshot()):
                if k:
                    b.emit("log", f"Found the edge of the map with the {who}, "
                                  f"{k * PROBE_STEP}px in")
                return f, p
        return None, None

    def _land(self, cards, spots: dict, coords, bs) -> dict:
        """Drop each card on its spot, then look: a card still showing its purple strip
        didn't land, so it goes again LAND_STEPS px in or out from its spot. Returns
        {card: where it landed} for the ones seen to land."""
        b = self.bot
        self._tap_drops(cards, [spots[c] for c in cards], coords, bs)
        cx, cy = coords.centre()
        at = {c: spots[c] for c in cards}
        landed = {}
        for step in (0,) + LAND_STEPS:
            if b.stop.is_set():
                break
            b.wait(LAND_WAIT)
            left = set(available_cards(b.d.screenshot(), coords))
            for c in cards:
                if c not in left and c not in landed:
                    landed[c] = at[c]
            missed = [c for c in cards if c not in landed]
            if not missed or step == LAND_STEPS[-1]:
                break
            nxt = LAND_STEPS[LAND_STEPS.index(step) + 1] if step else LAND_STEPS[0]
            again = []
            for c in missed:
                x, y = spots[c]
                d = max(1.0, ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5)
                px, py = coords.scale(nxt, nxt)
                p = (round(x + (x - cx) / d * px), round(y + (y - cy) / d * py))
                if safe_drop_spot(p, coords):
                    at[c] = p
                    again.append(c)
            if again:
                b.emit("log", f"Card {', '.join(map(str, again))} didn't land; dropping again "
                              f"{abs(nxt)}px further {'out' if nxt > 0 else 'in'}")
                self._tap_drops(again, [at[c] for c in again], coords, bs)
        return landed

    def _tap_drops(self, cards, spots, coords, bs) -> list[int]:
        b = self.bot
        interval = config.range_setting(bs, "tap_interval", attack.TAP_INTERVAL, top=5)
        dropped = []
        for card, spot in zip(cards, spots):
            if b.stop.is_set():
                break
            b.d.tap(*coords.bb_card(card), wait=0.2)
            b.d.tap(*spot, wait=self.rng.uniform(*interval))
            dropped.append(card)
        return dropped

    # -- abilities ------------------------------------------------------------------------
    def plan_abilities(self, cards: list[int], abilities: dict) -> None:
        """Schedule each dropped card's ability tap from builder_base.abilities: never, on
        deploy, N s after deploy, every N s, or at the first star. Dropping a card again in
        stage 2 starts its schedule over."""
        now = time.monotonic()
        for card in cards:
            when, secs = config.ability_for(abilities, card)
            if when == "never":
                self._abilities.pop(card, None)
                continue
            due = {"deploy": now + DEPLOY_ABILITY_DELAY, "after": now + secs,
                   "every": now + secs, "star": None}[when]
            self._abilities[card] = {"when": when, "secs": secs, "due": due}

    def fire_abilities(self, img, coords) -> None:
        """Tap the card of each ability that's due (a deployed troop's card fires it)."""
        b = self.bot
        now = time.monotonic()
        if not self._star and any(a["when"] == "star" for a in self._abilities.values()):
            if not b.t.has("bb_star"):
                if not self._warned_star:
                    self._warned_star = True
                    b.emit("log", "An ability is set to fire at the first star, but "
                                  "templates/bb_star.png is missing, so it won't fire")
            elif find_one(crop(img, coords.r("bb_damage")), b.t.get("bb_star"), b.thr()):
                self._star = True
                b.emit("log", "First star: firing the abilities set for it")
                for a in self._abilities.values():
                    if a["when"] == "star":
                        a["due"] = now
        for card, a in list(self._abilities.items()):
            if a["due"] is None or now < a["due"]:
                continue
            b.d.tap(*coords.bb_card(card), wait=0.2)
            if a["when"] == "every":
                a["due"] = now + max(1.0, a["secs"])
            else:
                del self._abilities[card]

    def start_stage(self, side: str, cards: list[int], stage2: bool) -> None:
        now = time.monotonic()
        self._stage = {"start": now, "side": side, "dropped": set(cards), "stage2": stage2}
        self._mask, self._changed, self._hit = None, now, False

    def redeploy(self, img, coords, s: dict) -> None:
        """For a few seconds after a stage's drop, drop any card that comes up in colour
        (stage 2's bar can still be filling)."""
        st = self._stage
        if st is None or time.monotonic() - st["start"] > REDEPLOY_SECONDS:
            return
        cards = [c for c in available_cards(img, coords) if c not in st["dropped"]]
        self._drop_more(cards, "Dropping cards that came up late", coords, s)

    def retry_all(self, img, coords, s: dict) -> None:
        """Stage 2: tap every card not yet dropped in it, grey ones too (logan wants every
        card tried; the game may refuse used ones, which costs nothing)."""
        st = self._stage
        cards = [c for c in occupied_cards(img, coords) if c not in st["dropped"]]
        self._drop_more(cards, "Stage 2: trying the other cards too", coords, s, check=False)

    def _drop_more(self, cards: list[int], why: str, coords, s: dict,
                   check: bool = True) -> None:
        if not cards or self.bot.stop.is_set():
            return
        st = self._stage
        self.bot.emit("log", f"{why}: {', '.join('hero' if c == 0 else str(c) for c in cards)}")
        dropped = self.drop(cards, st["side"], coords, check=check)
        st["dropped"] |= set(dropped)
        self.plan_abilities(dropped, s.get("abilities") or {})

    def stalled(self, img, coords, limit: float) -> bool:
        """Whether the Overall Damage % has stayed the same for `limit` seconds (a little
        longer before the stage's first damage, while the troops walk in). Unreadable
        frames don't count toward it."""
        now = time.monotonic()
        mask = damage_mask(img, coords)
        if mask is None:
            self._changed = now
            return False
        if self._mask is None or mask.shape != self._mask.shape \
                or (mask ^ self._mask).sum() > DAMAGE_CHANGE:
            if self._mask is not None:
                self._hit = True
            self._mask, self._changed = mask, now
            return False
        return now - self._changed >= limit + (0 if self._hit else DAMAGE_GRACE)

    def watch(self, coords, s: dict) -> tuple[str | None, bool]:
        """Wait for the results, firing abilities as they come due, and end the battle when
        the damage % stops going up (stall_seconds). When stage 2 starts ("Battle starts
        in" again), drop what's left. Returns (why to end it, or None if it ended; whether
        stage 2 came up)."""
        b = self.bot
        start = time.monotonic()
        cap = s.get("wait_after_deploy", 200)
        stall = float(s.get("stall_seconds", 10) or 0)
        stage2, starts_seen = False, 0
        while time.monotonic() - start < cap:
            name, img = b.screen()
            if name == "results":
                return None, stage2
            # "Battle starts in" shows before each stage's first drop. Seen steadily a few
            # seconds after our drops, it means stage 2 is waiting for troops.
            countdown = find_one(img, b.t.get("bb_stage2", warn=False), b.thr())
            starts_seen = starts_seen + 1 if countdown else 0
            if countdown:
                self._changed = time.monotonic()   # between stages isn't a stall
            if not stage2 and starts_seen >= 2 and time.monotonic() - start > 4:
                stage2 = True
                b.emit("log", "Stage 2: dropping the cards that are left")
                b.emit("status", "Builder base: attacking stage 2")
                self._abilities.clear()      # stage 1's troops are gone
                self._star = False           # stage 2 has its own stars
                b.wait(1.0)                  # let the troop bar fill
                self.zoom_out()              # stage 2's camera starts zoomed in again
                side, cards = self.deploy(b.d.screenshot(), coords)
                cards = self.make_sure_it_started(coords, side, cards, s)
                self.start_stage(side, cards, stage2=True)
                starts_seen = 0
                self.plan_abilities(cards, s.get("abilities") or {})
                self.retry_all(b.d.screenshot(), coords, s)   # grey ones too, right away
                continue
            if not countdown:            # stage 2 waiting: that's for the code above
                self.redeploy(img, coords, s)
            self.fire_abilities(img, coords)
            if stall and self.stalled(img, coords, stall):
                return f"damage hasn't gone up for {stall:g}s", stage2
            b.wait(1.0)
        return f"time limit ({cap}s)", stage2

    def fight(self, img) -> None:
        b = self.bot
        s = b.settings()["builder_base"]
        b.tracker.phase("attacking")
        started = time.monotonic()
        coords = b.c.builder()
        b.emit("status", "Builder base: attacking")
        b.wait(1.0)   # let the troop bar finish sliding in
        self.zoom_out()
        img = b.d.screenshot()
        self._abilities, self._star, self._warned_star = {}, False, False
        self._stage = None
        side, cards = self.deploy(img, coords)
        cards = self.make_sure_it_started(coords, side, cards, s)
        self.start_stage(side, cards, stage2=False)
        self.plan_abilities(cards, s.get("abilities") or {})
        reason, stage2 = self.watch(coords, s)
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
