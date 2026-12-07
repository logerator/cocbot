"""The farming loop.

Architecture
------------
The bot runs in its own thread so the dashboard stays responsive.

  dashboard (Tk main thread)            bot thread
  --------------------------            ----------
  Start/Stop buttons  --- Event flags --->  checks `stop` between steps
  setting widgets     --- cfg dict (lock) -> re-reads settings every cycle
  stats labels  <------ LootTracker (lock) - record_attack / record_wall
  status + log  <------ queue.Queue -------- self.emit(...)

Each cycle is a small state machine driven by what is on screen:
  detect screen -> go home -> train -> walls -> find match -> scout loop
  -> deploy -> wait -> end battle -> read results -> return home
"""
from __future__ import annotations

import logging
import queue
import threading
import datetime
import time

from . import attack, config, troopbar
from .schedule import Schedule


def pretty_name(slug: str) -> str:
    from .upgrades import pretty
    return pretty(slug)
from .coords import Coords
from .loot import Loot, LootTracker
from .scout import evaluate, read_base
from .vision import Templates, crop, find_all, find_one, has_digit_templates, read_number, read_rows
from .walls import WallUpgrader

log = logging.getLogger(__name__)

# Screen name -> template that only appears on that screen. Order matters:
# the scouting screen also shows "End battle", so it is checked before battle.
SCREENS = [
    ("results", "btn_return_home"),
    ("results", "bb_btn_return_home"),  # builder base versions, only if they look different
    ("scout", "btn_next"),
    ("battle", "btn_surrender"),   # mid-battle the button reads "Surrender"
    ("battle", "btn_end_battle"),
    ("battle", "bb_btn_surrender"),
    ("battle", "bb_battle"),           # builder base: the "Defender" label, every stage
    ("ranked_confirm", "confirm_attack"),  # "Confirm Attack": a Ranked Battle. Always Cancel
    ("train", "train_window"),
    # Builder base versions first: the village builder_window matches the builder base
    # panel too (same title), and it shows behind the builder base wall dialog, whose X is
    # elsewhere. bb_upgrade_window matched none of logan's village screens.
    ("bb_upgrade", "bb_upgrade_window"),  # builder base wall dialog ("Upgrade to level N?")
    ("upgrade", "upgrade_window"), # an "Upgrade X to Level N?" dialog: closed, never confirmed
    ("bb_builder", "bb_builder_window"),  # Buildings & Heroes (either village: same title, same X)
    ("builder", "builder_window"),
    ("lab", "lab_window"),         # the lab's Army Upgrades tab of the same panel (same X)
    ("shop", "shop_window"),       # never wanted: closed with its own X if it shows up
    ("reward_crate", "reward_tap"),     # star bonus crate: "Tap!" above it until it opens
    ("reward_done", "btn_continue"),    # what the crate held: press Continue
    ("bb_star_bonus", "bb_star_bonus"), # builder base "Star Bonus!" popup: press its Okay
    ("notify_popup", "notify_popup"),   # "Notifications" (All Builders are busy...): Not now
    ("idle_reload", "btn_reload"),      # "Anyone there?" after a rest: press its Reload
    ("multiplayer", "btn_find_match"),
    ("bb_match", "bb_btn_find_now"),  # builder base: the window after pressing Attack
    ("bb_cart", "bb_cart_window"),    # builder base: the Elixir Cart window
    ("bb_home", "bb_btn_attack"),     # builder base, checked before the village
    ("home", "btn_attack"),
]
# Templates only builder base mode uses: not warned about, or listed in stuck reports, when
# they are missing.
OPTIONAL_PREFIXES = ("bb_",)
# Other templates that are fine to be without (cut later from logan's screenshots).
OPTIONAL_TEMPLATES = ("btn_reload", "lab_window")

# After a rest the game may need reloading: wait this long at most for the home screen.
RELOAD_SECONDS = 90


# Templates the bot can't navigate without. Start refuses to run if any is missing.
REQUIRED_TEMPLATES = ["btn_attack", "btn_find_match", "btn_next", "btn_end_battle",
                      "btn_return_home"]

# Areas the bot must never tap on its own: the resource/gem bars (they open the
# Shop, which sells gems for real money) and the Shop button. In 1600x900
# game-picture pixels (x, y, w, h). Closing a verified window whose X sits in
# one of these passes allow=True.
NO_TAP_ZONES = [
    (1300, 0, 300, 240),    # gold / elixir / gems / shield bars, top-right
    (1470, 395, 130, 120),  # Shop button, right edge of the home screen
]


# Windows closed by a fixed X that sits in (or near) a no-tap zone. Their close tap
# needs a strong, repeated match first; see Bot.confirmed.
CLOSE_WITH_X = ("train", "upgrade", "builder", "lab", "shop", "bb_match", "bb_cart", "bb_upgrade",
                "bb_builder")
CONFIRM_THRESHOLD = 0.9


# The star bonus crate's middle, this many px (1600x900) below its "Tap!" label.
REWARD_CRATE_BELOW = 280
REWARD_CRATE_TAPS = 4  # taps that open it, done in a row

# "No walls left" needs this many wall passes in a row without a Wall row, and is never
# concluded while the last Wall row read showed at least WALLS_SEEN_NOT_DONE walls: a
# missed row once ended wall upgrading with "Wall x 259" still in the list.
NO_WALL_ROW_PASSES = 3
WALLS_SEEN_NOT_DONE = 10

# go_home presses a recognised close X on an unknown screen at most this many times
# before it stops with the stuck screenshot.
MAX_X_PRESSES = 2


def _red_around(img, centre, r: int = 14) -> bool:
    """Whether the ring around `centre` is mostly red, like the game's close X buttons."""
    x, y = centre
    h, w = img.shape[:2]
    pts = [(x + dx, y + dy) for dx, dy in ((-r, 0), (r, 0), (0, -r), (0, r))]
    red = 0
    for px, py in pts:
        if 0 <= px < w and 0 <= py < h:
            b, g, rr = (int(v) for v in img[py, px][:3])
            red += rr > 120 and rr > g + 50 and rr > b + 50
    return red >= 3


# Storages count as full after walls are done (check_storages_full) when an attack won at
# least FILL_MIN_LOOT of a resource but the storage grew by less than FILL_GROWTH of it.
FILL_MIN_LOOT = 50_000
FILL_GROWTH = 0.2


class BotStopped(Exception):
    pass


def progress_signature(img, coords: Coords):
    """Small grey thumbnails of the damage box and loot panel, to tell if a battle is moving."""
    import cv2
    out = []
    for region in ("damage_box", "loot_panel"):
        g = cv2.cvtColor(crop(img, coords.r(region)), cv2.COLOR_BGR2GRAY)
        out.append(cv2.resize(g, (32, 16), interpolation=cv2.INTER_AREA).astype("int16"))
    return out


def changed(a, b, tol: float = 3.0) -> bool:
    """True if any region's average pixel change is above tol (numbers ticking)."""
    return any(abs(x - y).mean() > tol for x, y in zip(a, b))


class UnsafeTap(RuntimeError):
    pass


WARN_WORDS = ("couldn't", "didn't", "missing", "no wall row", "stuck", "not enough",
              "more than there is", "covering", "max skips", "the bot stops", "stopped")
GOOD_WORDS = ("won ", "upgraded ")


def line_level(text: str) -> str:
    """How a log line is coloured on the dashboards: error, warn, good or info."""
    t = text.lower()
    if t.startswith("error") or "stopped instead of tapping" in t:
        return "error"
    if any(w in t for w in WARN_WORDS):
        return "warn"
    if t.startswith(GOOD_WORDS):
        return "good"
    return "info"


class GuardedDevice:
    """Wraps a device and refuses taps in NO_TAP_ZONES unless explicitly allowed."""

    def __init__(self, device, coords: Coords):
        self._d = device
        self._zones = [coords.scale(x, y) + coords.scale(w, h) for x, y, w, h in NO_TAP_ZONES]

    def __getattr__(self, name):
        return getattr(self._d, name)

    def safe(self, x: int, y: int) -> bool:
        """Whether a tap at x,y is outside every no-tap zone."""
        return not any(zx <= x <= zx + zw and zy <= y <= zy + zh
                       for zx, zy, zw, zh in self._zones)

    def _check(self, x: int, y: int) -> None:
        for zx, zy, zw, zh in self._zones:
            if zx <= x <= zx + zw and zy <= y <= zy + zh:
                raise UnsafeTap(f"Refused to tap ({x}, {y}): too close to the gems/Shop. "
                                "Check coords.py and your templates.")

    def tap(self, x: int, y: int, wait: float | None = None, allow: bool = False) -> None:
        if not allow:
            self._check(x, y)
        log.debug("tap %d,%d", x, y)
        self._d.tap(x, y, wait=wait)
        log.debug("tap %d,%d done", x, y)

    def tap_many(self, x: int, y: int, count: int, gap: float = 0.08) -> None:
        self._check(x, y)
        self._d.tap_many(x, y, count, gap)

    def drag(self, path, hold: float, seconds: float, end_hold: float = 0.0) -> None:
        """Press on path[0], hold, move through the path, let go. Refused (UnsafeTap)
        if any point on it is in a no-tap zone."""
        for x, y in path:
            self._check(x, y)
        log.debug("drag %d,%d -> %d,%d (%d points)", *path[0], *path[-1], len(path))
        self._d.drag(path, hold=hold, seconds=seconds, end_hold=end_hold)


class Bot:
    def __init__(self, device, cfg: dict, templates: Templates, tracker: LootTracker,
                 events: "queue.Queue[dict]", cfg_lock: threading.Lock):
        self.d = device
        self.cfg = cfg
        self.cfg_lock = cfg_lock
        self.t = templates
        self.tracker = tracker
        self.events = events
        self.stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._wall_next = "gold"   # walls.resource: alternate
        self._no_wall_rows = 0     # wall passes in a row whose builder menu had no Wall row
        self._walls_seen = None    # walls left on the last Wall row read ("Wall x 259")
        self._filling = False      # walls are done: farming until the storages are full
        self._fill_last = None     # (gold, elixir) in storage and won so far, last look
        self._fill_full: dict[str, int] = {}  # resource -> looks in a row it didn't grow
        self._attacks: dict[str, int] = {}  # army name -> attacks so far (side: rotate)
        self._left_scouting = 0  # attacks in a row where the scouting screen closed first
        self._started = time.monotonic()
        self._walls_at_start = 0
        self._schedule = Schedule({}, self._started, datetime.datetime.now())
        from .upgrades import Builders
        self._builders, self._lab = Builders(), Builders()   # what the menus last showed
        self._saving = None          # a wanted upgrade the bot is saving loot for
        self._upgrades_checked = -1e9
        self._glyphs = self._names = None
        w, h = device.resolution()
        self.c = Coords(w, h, cfg.get("coords"))
        self.d = GuardedDevice(device, self.c)

    # -- plumbing ----------------------------------------------------------------
    def emit(self, kind: str, text: str, level: str | None = None) -> None:
        now = time.strftime("%H:%M:%S")
        level = level or line_level(text)
        self.events.put({"type": kind, "text": text, "time": now, "level": level})
        if kind == "status":
            self.tracker.set_status(text)
        else:
            self.tracker.note(now, text, level)
        log.info(text)

    def finish(self, why: str) -> None:
        """Stop by itself (a stop_after limit, walls done): log why, and alert the phone."""
        self.emit("log", why)
        self._stop_reason = why
        raise BotStopped()

    def alert(self, title: str, why: str) -> None:
        """Phone alert (notify.ntfy_topic) with the run's totals."""
        from . import notify
        s = self.tracker.snapshot()
        won = s["won"]
        totals = (f"{s['attacks']} attacks, {won['gold']:,} gold, {won['elixir']:,} elixir, "
                  f"{s['walls']['done']} walls in {int(s['hours'] * 60)} min")
        notify.send(self.settings(), title, f"{why}\n{totals}")

    def snapshot(self) -> dict:
        """Everything the dashboards show: the tracker's stats plus the auto-stop countdown."""
        snap = self.tracker.snapshot()
        stop = self.settings().get("stop_after", {})
        mins = float(stop.get("minutes") or 0)
        left_min = None
        if mins > 0 and self.running:
            left_min = max(0.0, mins - (time.monotonic() - self._started) / 60)
        snap["running"] = self.running
        s = self.settings()
        snap["mode"] = snap.get("mode", "home")   # the village the bot last found itself in
        snap["army"] = config.active_army(s).name
        snap["village"] = {"per_hour": snap["per_hour"], "won": snap["won"],
                           "attacks": snap["attacks"]}
        if snap["mode"] == "builder":
            # The rates on both dashboards follow the mode being farmed.
            snap["army"] = "Builder base"
            snap["per_hour"], snap["won"] = snap["builder"]["per_hour"], snap["builder"]["won"]
            snap["attacks"] = snap["builder"]["attacks"]
        snap["schedule"] = self.schedule_info()
        snap["builders"] = self.builders_info()
        snap["stop"] = {"minutes": mins, "minutes_left": left_min,
                        "walls": int(stop.get("walls") or 0), "walls_left": self.walls_left()}
        return snap

    def settings(self) -> dict:
        """Snapshot of the config so the dashboard can change it mid-run."""
        with self.cfg_lock:
            return {k: (dict(v) if isinstance(v, dict) else v) for k, v in self.cfg.items()}

    def wait(self, seconds: float) -> None:
        if self.stop.wait(seconds):
            raise BotStopped

    def thr(self) -> float:
        return self.cfg["scouting"].get("match_threshold", 0.8)

    def screen(self) -> tuple[str, object]:
        img = self.d.screenshot()
        for name, tpl in SCREENS:
            optional = tpl.startswith(OPTIONAL_PREFIXES) or tpl in OPTIONAL_TEMPLATES
            if find_one(img, self.t.get(tpl, warn=not optional), self.thr()):
                log.debug("screen: %s", name)
                return name, img
        log.debug("screen: unknown")
        return "unknown", img

    def confirmed(self, name: str, img=None, threshold: float = CONFIRM_THRESHOLD) -> bool:
        """Whether screen `name` is really showing: a strong match on 2 of up to 4 frames.

        Not 2 in a row: on logan's PC the capture now and then returns a frame that
        doesn't match the one just before (it's also why "home" flickers in the log
        mid-battle). Requiring two consecutive frames refused a builder panel that
        matched at 1.00 four times over.
        """
        tpl = self.t.get(next(t for n, t in SCREENS if n == name), warn=False)
        frames = ([img] if img is not None else [])
        strong = 0
        for i in range(4):
            if i < len(frames):
                shot = frames[i]
            else:
                if i:
                    self.wait(0.3)
                shot = self.d.screenshot()
            if find_one(shot, tpl, threshold):
                strong += 1
                if strong >= 2:
                    return True
        return False

    def wait_for(self, target: str, timeout: float = 20, poll: float = 1.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            name, img = self.screen()
            if name == target:
                return img
            self.wait(poll)
        return None

    def tap_tpl(self, tpl: str, fallback: str, img=None, wait: float | None = None) -> None:
        """Tap a button where its template is found, else at the configured point."""
        img = self.d.screenshot() if img is None else img
        hit = find_one(img, self.t.get(tpl), self.thr())
        self.d.tap(*(hit or self.c.p(fallback)), wait=wait)

    def number(self, img, region: str) -> int:
        return read_number(img, self.c.r(region),
                           self.cfg["connection"].get("tesseract_cmd"), self.t) or 0

    # -- thread control ------------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="bot")
        self._thread.start()

    def request_stop(self) -> None:
        self.stop.set()

    def where(self) -> str:
        """The bot thread's current call stack, for when it doesn't stop."""
        import sys
        import traceback
        if not (self._thread and self._thread.is_alive()):
            return ""
        frame = sys._current_frames().get(self._thread.ident)
        return "".join(traceback.format_stack(frame)) if frame else ""

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def missing_templates(self) -> list[str]:
        return [t for t in REQUIRED_TEMPLATES if not self.t.has(t)]

    def screen_scores(self, img) -> str:
        """How well each screen template matches, so a stuck report shows which one missed."""
        import cv2
        out = []
        for _, name in SCREENS + [("", "btn_okay")]:
            if (name.startswith(OPTIONAL_PREFIXES) or name in OPTIONAL_TEMPLATES) \
                    and not self.t.has(name):
                continue
            best = 0.0
            for t in self.t.get(name, warn=False):
                if t.shape[0] <= img.shape[0] and t.shape[1] <= img.shape[1]:
                    best = max(best, float(cv2.matchTemplate(img, t, cv2.TM_CCOEFF_NORMED).max()))
            out.append(f"{name} {best:.2f}" if self.t.has(name) else f"{name} (none)")
        return ", ".join(out)

    def stuck(self, what: str, img=None) -> RuntimeError:
        """Save what's on screen for debugging and build the error that stops the bot."""
        path = None
        try:
            import cv2
            from pathlib import Path
            out = Path(__file__).resolve().parent.parent / "screenshots"
            out.mkdir(exist_ok=True)
            path = out / f"stuck_{time.strftime('%Y%m%d_%H%M%S')}.png"
            img = self.d.screenshot() if img is None else img
            cv2.imwrite(str(path), img)
            scores = self.screen_scores(img)
            log.warning("Best template scores on that screen (need %.2f): %s", self.thr(), scores)
            path.with_suffix(".txt").write_text(f"{what}\n{scores}\n")
        except Exception:  # a failed debug screenshot must not hide the real problem
            log.exception("Could not save stuck screenshot")
        where = f" Screenshot saved to {path}." if path else ""
        return RuntimeError(f"{what} Stopped instead of tapping blindly.{where}")

    def _remeasure(self) -> bool:
        """Measure the game window again (it may have been moved, resized or redrawn)."""
        if not hasattr(self.d, "remeasure"):
            return False
        try:
            self.d.remeasure()
            return True
        except Exception:
            log.exception("Could not measure the game window again")
            return False

    def _run(self) -> None:
        missing = self.missing_templates()
        if missing:
            self.emit("log", "Missing templates in templates/: " + ", ".join(
                f"{m}.png" for m in missing) + ". See templates/README.md.")
            self.emit("status", "Stopped")
            return
        if hasattr(self.d, "reset_failsafe"):
            self.d.reset_failsafe()  # the click on Start moved the mouse
        self._remeasure()
        self.tracker.start()
        self._started = time.monotonic()      # stop_after counts from each Start
        self._schedule = Schedule(self.settings().get("schedule"), self._started,
                                  datetime.datetime.now())
        self._walls_at_start = self.tracker.walls_upgraded
        self.emit("status", "Running")
        self._stop_reason = None
        self._filling, self._fill_last, self._fill_full = False, None, {}
        try:
            while not self.stop.is_set():
                self.cycle()
        except BotStopped:
            if self._stop_reason:  # stopped by itself; a Stop press (PC or phone) needs no alert
                self.alert("cocbot is done", self._stop_reason)
        except Exception as e:  # surface any failure in the dashboard instead of dying silently
            if type(e).__name__ == "UserInterrupt":  # the mouse-move emergency brake
                self.emit("log", str(e))
            else:
                log.exception("Bot stopped on an error")
                self.emit("log", f"Error: {e}")
                self.alert("cocbot stopped: needs a look", str(e))
        finally:
            self.tracker.pause()
            self.emit("status", "Stopped")

    def end_battle(self, img=None) -> None:
        """Press "End Battle" (scouting) or "Surrender" (mid-battle), same spot.

        Surrendering mid-battle asks "Surrender?" first, so press Okay when the
        game hasn't moved on to the results or home screen by itself.
        """
        img = self.d.screenshot() if img is None else img

        def press_end(shot) -> None:
            hit = (find_one(shot, self.t.get("btn_surrender", warn=False), self.thr())
                   or find_one(shot, self.t.get("bb_btn_surrender", warn=False), self.thr())
                   or find_one(shot, self.t.get("btn_end_battle"), self.thr()))
            self.d.tap(*(hit or self.c.p("end_battle")), wait=1.2)

        press_end(img)
        # A tap can land while the dialog is still popping in and get ignored, so
        # keep checking until the battle is really over instead of tapping once.
        # The dialog after a star ("End Battle") isn't always the one btn_okay.png was
        # cut from, so when the template misses, fall back to the measured Okay spot.
        # It's the dialog we just opened, and the spot is mid-map, away from the Shop.
        blind_okays = 0
        home_reads = 0
        for attempt in range(8):
            name, img = self.screen()
            if name == "results":
                return
            # A single "home" read right after End Battle has turned out to be a
            # passing frame, and trusting it skipped the Okay. Believe it twice in a row.
            if name in ("home", "multiplayer"):
                home_reads += 1
                if home_reads >= 2:
                    return
                self.wait(0.8)
                continue
            home_reads = 0
            okay = find_one(img, self.t.get("btn_okay", warn=False), self.thr())
            if okay:
                self.emit("log", f"Pressing Okay (try {attempt + 1})")
                self.d.tap(*okay, wait=1.5)
            elif blind_okays < 3 and attempt % 2 == 0:
                blind_okays += 1
                self.emit("log", f"Pressing Okay at its usual spot (try {attempt + 1})")
                self.d.tap(*self.c.p("end_battle_confirm"), wait=1.5)
            elif name in ("scout", "battle") and attempt in (3, 7):
                self.emit("log", "No dialog yet, pressing End Battle again")
                press_end(img)  # no dialog after a while: the first press didn't register
            else:
                self.wait(1.0)
        self.check_uncovered()
        raise self.stuck("Pressed End Battle and Okay several times but the battle didn't end.",
                         img)

    def zoom_out(self) -> None:
        """Zoom fully out so the deployment edges in coords.py sit on the grass."""
        b = self.settings()["battle"]
        if not b.get("zoom_out", True) or not hasattr(self.d, "zoom_out"):
            return
        self.d.zoom_out(int(b.get("zoom_ticks", 10)),
                        bool(self.cfg["connection"].get("zoom_with_ctrl", False)))

    # -- the cycle -----------------------------------------------------------------
    def clear_popup(self, img=None) -> bool:
        """A popup over a screen the bot knows (its button still shows through the dim):
        press Not now on the "Notifications" popup, else a recognised red close X.

        Used when a tap on Battle did nothing, before giving up. Never a guessed spot."""
        img = self.d.screenshot() if img is None else img
        if find_one(img, self.t.get("notify_popup", warn=False), CONFIRM_THRESHOLD):
            hit = find_one(img, self.t.get("btn_not_now", warn=False), CONFIRM_THRESHOLD)
            if hit:
                self.emit("log", "Notifications popup (All Builders are busy): pressing Not now")
                self.d.tap(*hit, wait=1.2)
                return True
        return self.press_close_x(img, why="A popup was in the way")

    def press_close_x(self, img, why: str = "Unknown screen") -> bool:
        """On a screen the bot doesn't know: press a red close X if one is clearly there.

        Only a strong match of btn_close_x*.png (cut from the game's own X buttons) on 2
        of up to 4 frames, red around its edge, counts; never a guessed spot. The X
        buttons sit inside the gem bar's no-tap zone, so this is one of the few taps
        allowed there, and only because the X itself was recognised."""
        tpls = self.t.get("btn_close_x", warn=False)
        if not tpls:
            return False
        hit = None
        strong = 0
        for i in range(4):
            shot = img if i == 0 else self.d.screenshot()
            if i:
                self.wait(0.3)
            found = find_one(shot, tpls, CONFIRM_THRESHOLD)
            if found and _red_around(shot, found):
                strong += 1
                hit = found
                if strong >= 2:
                    break
        if strong < 2:
            return False
        self.emit("log", f"{why}: pressed its close X at {hit[0]},{hit[1]}")
        self.d.tap(*hit, wait=1.2, allow=True)
        return True

    def go_home(self, target: str | tuple = "home") -> str:
        """Get back to the village (target "home"), the builder base ("bb_home") or either
        (a tuple of both), acting only on screens the bot recognises. Returns where it is.

        An unrecognised screen gets a few seconds to change (loading, clouds,
        animations). If it stays unrecognised the bot stops rather than tapping
        somewhere and hoping: a blind tap once landed on the gem bar and opened
        the Shop. It never travels between the two villages: logan starts it in the
        one to farm.
        """
        targets = (target,) if isinstance(target, str) else tuple(target)
        unknown, remeasured, x_presses = 0, False, 0
        for _ in range(20):
            name, img = self.screen()
            if name in targets:
                # Two reads in a row: on a new account a single frame of the village has
                # shown up in the middle of scouting.
                again, img = self.screen()
                if again == name:
                    return name
                log.info("Saw %s for one frame only (then %s); looking again", name, again)
                continue
            weak = name in CLOSE_WITH_X and not self.confirmed(name, img)
            if weak:
                # These closes tap inside the no-tap zone by the gem bar, so a weak match
                # isn't enough: a dialog's brown title bar once passed for My Army and the
                # close tap hit the gem bar's + (the Shop). Treat it as unrecognised.
                log.warning("'%s' matched only weakly; not tapping its close X", name)
            if name == "unknown" or weak:
                unknown += 1
                if unknown >= 4 and not remeasured and self._remeasure():
                    # a wrong game-picture measurement crops every screenshot: try once more
                    self.emit("log", "Screen not recognised; measured the game window again")
                    unknown, remeasured = 0, True
                    continue
                if unknown >= 4 and x_presses < MAX_X_PRESSES and self.press_close_x(img):
                    x_presses += 1
                    unknown = 0
                    continue
                if unknown >= 4:
                    raise self.stuck("Couldn't recognise the screen, so couldn't get home.", img)
                self.wait(1.5)
                continue
            if name == "ranked_confirm":
                cancel = find_one(img, self.t.get("btn_cancel"), CONFIRM_THRESHOLD)
                if not cancel:  # never guess near an Attack! button
                    unknown += 1
                    if unknown >= 4:
                        raise self.stuck("A Confirm Attack dialog is open but its Cancel button "
                                         "wasn't found.", img)
                    self.wait(1.0)
                    continue
                self.d.tap(*cancel, wait=1)  # the army window behind is closed next time round
                unknown = 0
                continue
            unknown = 0
            if name == "reward_crate":
                # the crate sits below its "Tap!" label; a few taps open it
                x, y = find_one(img, self.t.get("reward_tap"), self.thr())
                y += self.c.scale(0, REWARD_CRATE_BELOW)[1]
                for i in range(REWARD_CRATE_TAPS):  # it takes four taps: no need to look between
                    self.d.tap(x, y, wait=0.35 if i < REWARD_CRATE_TAPS - 1 else 1.0)
                continue
            if name == "idle_reload":
                if not self.reload_game(img):
                    unknown += 1
                    if unknown >= 4:
                        raise self.stuck("The game asks to reload but its Reload button "
                                         "wasn't clearly found.", img)
                    self.wait(1.0)
                continue
            if name == "notify_popup":
                if not self.clear_popup(img):
                    unknown += 1
                    if unknown >= 4:
                        raise self.stuck("A Notifications popup is open but neither Not now nor "
                                         "its close X was found.", img)
                    self.wait(1.0)
                continue
            if name == "bb_star_bonus":
                ok = find_one(img, self.t.get("bb_star_bonus_okay", warn=False), CONFIRM_THRESHOLD)
                if ok:
                    self.emit("log", "Builder base Star Bonus collected; pressing Okay")
                    self.d.tap(*ok, wait=1.2)
                else:
                    self.wait(1.0)  # the button pops in after the title
                continue
            if name == "reward_done":
                self.emit("log", "Opened the star bonus reward; pressing Continue")
                self.d.tap(*find_one(img, self.t.get("btn_continue"), self.thr()), wait=1.5)
                continue
            if name == "results":
                hit = find_one(img, self.t.get("bb_btn_return_home", warn=False), self.thr())
                if hit:
                    self.d.tap(*hit, wait=2)
                else:
                    self.tap_tpl("btn_return_home", "return_home", img, wait=2)
            elif name in ("scout", "battle"):
                self.end_battle(img)
            elif name == "upgrade":
                self.d.tap(*self.c.p("upgrade_close"), wait=1, allow=True)
            elif name in ("builder", "bb_builder", "lab"):
                self.d.tap(*self.c.p("builder_close"), wait=1, allow=True)
            elif name == "bb_upgrade":
                self.d.tap(*self.c.p("bb_upgrade_close"), wait=1, allow=True)
            elif name == "shop":
                self.emit("log", "The Shop was open; closing it.")
                self.d.tap(*self.c.p("shop_close"), wait=1, allow=True)
            elif name == "train":
                self.d.tap(*self.c.p("close_window"), wait=1, allow=True)
            elif name == "multiplayer":
                self.d.tap(*self.c.p("multiplayer_close"), wait=1)
            elif name == "bb_match":
                self.d.tap(*self.c.p("bb_match_close"), wait=1, allow=True)
            elif name == "bb_cart":
                self.d.tap(*self.c.p("bb_cart_close"), wait=1, allow=True)
            elif name in ("home", "bb_home"):  # the other village: never switched by the bot
                raise self.stuck("The bot is in the " + ("village" if name == "home" else
                                 "builder base") + " but needed the other one. Start it in "
                                 "the village you want to farm.", img)
        raise self.stuck("Couldn't get back to the home screen.")

    def train(self, army: config.Army) -> None:
        """Quick Train, for game versions that still queue troops.

        Current versions refill your army instantly, so this is off unless
        battle.quick_train is true.
        """
        if not self.cfg["battle"].get("quick_train", False):
            return
        self.emit("status", f"Training: {army.name}")
        self.d.tap(*self.c.p("army_button"), wait=1)
        if self.screen()[0] != "train":
            raise self.stuck("The army window didn't open.")
        self.d.tap(*self.c.p("quick_train_tab"), wait=0.8)
        self.d.tap(*self.c.quick_train(army.quick_train_slot), wait=0.8)
        self.d.tap(*self.c.p("close_window"), wait=0.8, allow=True)
        self.wait(self.cfg["battle"].get("train_wait", 0))

    def walls_left(self) -> int | None:
        """Wall upgrades left before stop_after.walls is reached (None = no limit)."""
        limit = int(self.settings().get("stop_after", {}).get("walls") or 0)
        if limit <= 0:
            return None
        return max(0, limit - (self.tracker.walls_upgraded - self._walls_at_start))

    def check_stop_after(self) -> None:
        """Stop once stop_after.walls upgrades or stop_after.minutes have passed since Start.
        Checked between steps, so an attack that's under way finishes first."""
        mins = float(self.settings().get("stop_after", {}).get("minutes") or 0)
        if self.walls_left() == 0:
            self.finish("Reached the wall upgrade limit (stop_after: walls), so the bot stops.")
        if mins > 0 and time.monotonic() - self._started >= mins * 60:
            self.finish(f"Ran for {mins:g} minutes (stop_after: minutes), so the bot stops.")

    def walls(self) -> None:
        s = self.settings()
        if not s["walls"].get("enabled"):
            return
        if self._saving and (s.get("upgrades") or {}).get("save_loot", True):
            full = self.storages_full()
            if not (full["gold"] or full["elixir"]):
                return   # keep the loot for the upgrade a builder is waiting on
        if self._filling:  # no walls left to open the builder menu for
            self.check_storages_full()
            return
        left = self.walls_left()
        if left is not None:  # don't go past the limit inside one pass either
            s["walls"]["max_per_cycle"] = min(int(s["walls"].get("max_per_cycle", 5)), left)
        self.tracker.phase("walls")
        self.emit("status", "Checking walls")
        w = WallUpgrader(self.d, self.c, self.t, s, note=lambda m: self.emit("log", m),
                         wait=self.wait, next_resource=self._wall_next)
        try:
            n = w.run(on_upgrade=self.tracker.record_wall, stop=self.stop)
        except UnsafeTap as e:  # the tap was refused, so nothing was pressed: skip this pass
            self.emit("log", f"Walls: skipped this pass. {e}")
            n = 0
        self._wall_next = w.next_resource
        self.tracker.record_walls_seen(getattr(w, "walls_count", None), getattr(w, "row_price", None))
        if n:
            self.emit("log", f"Upgraded {n} wall(s)")
        self._no_wall_rows = self._no_wall_rows + 1 if w.no_wall_row else 0
        if getattr(w, "walls_count", None) is not None:
            self._walls_seen = w.walls_count
        self.go_home()
        if self._no_wall_rows >= NO_WALL_ROW_PASSES and self._walls_seen is not None \
                and self._walls_seen >= WALLS_SEEN_NOT_DONE and self._no_wall_rows % 3 == 0:
            self.emit("log", f"Walls: no Wall row found {self._no_wall_rows} times in a row, but "
                             f"the last one read showed {self._walls_seen} walls left, so the "
                             "bot keeps upgrading walls")
        if self._no_wall_rows >= NO_WALL_ROW_PASSES and s["walls"].get("stop_when_done", True) \
                and (self._walls_seen is None or self._walls_seen < WALLS_SEEN_NOT_DONE):
            # The builder menu only lists what can still be upgraded: no Wall row three
            # passes in a row means every wall is maxed for this Town Hall.
            if not s["walls"].get("fill_when_done", True):
                self.finish("No walls left to upgrade (no Wall row in the builder menu "
                            "3 times in a row), so the bot stops.")
            self.emit("log", "No walls left to upgrade (no Wall row in the builder menu 3 times "
                             "in a row). Farming until the gold and elixir storages are full, "
                             "then stopping.")
            self._filling = True
            self.check_storages_full()
        self.check_stop_after()

    # -- scheduled runs ------------------------------------------------------------
    def schedule_info(self) -> dict:
        """For the dashboards: farming or resting, until when, and the stop time."""
        sch = self._schedule
        state, left = sch.state(self.settings().get("schedule"), time.monotonic(),
                                datetime.datetime.now())
        until = None
        if state != sch.phase:
            left = 0.0      # due now: the step under way finishes first
        if left is not None and self.running:
            until = (datetime.datetime.now() + datetime.timedelta(seconds=left)).strftime("%H:%M")
        return {"phase": sch.phase if self.running else None, "until": until,
                "stop_at": sch.stop_at.strftime("%H:%M") if sch.stop_at and self.running else None}

    def check_schedule(self) -> None:
        """Between steps: stop at schedule.stop_at, rest once farm_minutes have passed."""
        state, _ = self._schedule.state(self.settings().get("schedule"), time.monotonic(),
                                        datetime.datetime.now())
        if state == "stop":
            self.finish(f"It's {self._schedule.stop_at:%H:%M} (schedule: stop at), "
                        "so the bot stops.")
        if state == "rest":
            self.rest()

    def rest(self, seconds: float | None = None, why: str = "schedule") -> None:
        """Leave the game on the home screen, then carry on: for schedule.rest_minutes, or
        for `seconds` (every builder busy and the storages full). The stop time still
        applies. Rest time isn't farming time, so the loot/hr clock is paused meanwhile."""
        where = self.go_home(("home", "bb_home"))
        end = time.monotonic() + seconds if seconds is not None else None
        if end is None:
            self._schedule.begin_rest(time.monotonic())
        self.tracker.pause()
        announced = False
        try:
            while True:
                state, left = self._schedule.state(self.settings().get("schedule"),
                                                   time.monotonic(), datetime.datetime.now())
                if state == "stop":
                    self.finish(f"It's {self._schedule.stop_at:%H:%M} (schedule: stop at), "
                                "so the bot stops.")
                if end is not None:
                    left = end - time.monotonic()
                    if left <= 0:
                        break
                elif state != "rest":
                    break
                if not announced:
                    until = datetime.datetime.now() + datetime.timedelta(seconds=left or 0)
                    self.emit("status", f"Resting until {until:%H:%M}")
                    self.emit("log", f"Resting until {until:%H:%M} ({why})")
                    announced = True
                self.wait(min(5.0, left or 5.0))
        finally:
            if end is None:
                self._schedule.end_rest(time.monotonic())
        self.tracker.start()
        self.emit("status", "Running")
        self.emit("log", "Rest over, back to farming")
        self.wake_game(where)

    # -- building, hero and lab upgrades ---------------------------------------------
    def upgrades(self) -> None:
        """Between attacks: read the builders (and the lab) and start upgrades from the
        priority lists while any is free. Only opens the menu when it's worth a look."""
        s = self.settings()
        u = s.get("upgrades") or {}
        if not u.get("enabled"):
            self._saving = None
            return
        from .upgrades import BuildingUpgrader
        now = time.monotonic()
        stale = now - self._upgrades_checked >= float(u.get("check_minutes", 30)) * 60
        for panel, key, state in (("builders", "builders", self._builders),
                                  ("lab", "lab", self._lab)):
            wanted = [x for x in (u.get(key) or [])]
            place_new = panel == "builders" and bool(u.get("place_new", True))
            if not wanted and not place_new:
                continue
            free_in = state.free_in(now)
            if not (stale or free_in is None or free_in <= 0
                    or (panel == "builders" and self._saving)):
                continue
            self.tracker.phase("walls")
            self.emit("status", "Checking upgrades" if panel == "builders" else "Checking the lab")
            if self._names is None:
                from . import buildermenu
                self._glyphs, self._names = buildermenu.Glyphs(), buildermenu.Names()
            up = BuildingUpgrader(self.d, self.c, self.t, s, wanted,
                                  note=lambda m: self.emit("log", m), wait=self.wait,
                                  glyphs=self._glyphs, names=self._names, panel=panel,
                                  place_new=place_new)
            try:
                up.run_pass(on_upgrade=lambda slug, cost, k=key: self._record_upgrade(
                                slug, cost, k), stop=self.stop,
                            on_place=self._record_place)
            except UnsafeTap as e:
                self.emit("log", f"Upgrades: skipped this pass. {e}")
            if up.builders.free is not None:
                state.free, state.busy, state.read_at = (up.builders.free, up.builders.busy,
                                                        up.builders.read_at)
                if up.upgraded or up.placed:   # each one started takes a builder: look again next time
                    state.free = None
            if panel == "builders":
                if up.saving_for != self._saving and up.saving_for:
                    self.emit("log", f"Saving loot for {pretty_name(up.saving_for)} (a "
                                     "builder is free but it costs more than there is)")
                self._saving = up.saving_for if (up.builders.free or 0) > 0 else None
            self.go_home()
        self._upgrades_checked = now

    def _record_upgrade(self, slug: str, cost: Loot, key: str | None = None) -> None:
        self.tracker.record_upgrade(pretty_name(slug), cost)
        if key:
            self.tick_off(key, slug)
        self.emit("log", f"Upgraded {pretty_name(slug)}"
                         + (f" ({cost.gold:,} g / {cost.elixir:,} e / {cost.dark:,} d)"
                            if (cost.gold or cost.elixir or cost.dark) else ""))

    def tick_off(self, key: str, slug: str) -> None:
        """An upgrade from the queue was started: take it off (the first one of that name)
        and save, so the dashboard shows what's left."""
        with self.cfg_lock:
            q = (self.cfg.get("upgrades") or {}).get(key) or []
            if slug in q:
                q.remove(slug)
                if not self.cfg.get("_no_save"):
                    try:
                        config.save(self.cfg)
                    except Exception as e:   # the upgrade itself went fine
                        log.warning("Couldn't save config.yaml: %s", e)

    def _record_place(self, slug, cost: Loot) -> None:
        name = pretty_name(slug) if slug else "building"
        self.tracker.record_upgrade(f"New {name}", cost)
        self.emit("log", f"Placed new {name}"
                         + (f" ({cost.gold:,} g / {cost.elixir:,} e)"
                            if (cost.gold or cost.elixir) else ""))

    def storages_full(self, img=None) -> dict:
        from .upgrades import storage_full
        img = self.d.screenshot() if img is None else img
        return storage_full(img)

    def rest_if_full(self) -> None:
        """Gold and elixir storages full after upgrades and walls had their go: another
        attack can't bring anything home, so rest. Until the first busy builder is free
        when that's known, else max_rest_minutes; then upgrade and farm again."""
        u = self.settings().get("upgrades") or {}
        if not u.get("rest_when_full", True):
            return
        name, img = self.screen()
        if name != "home":
            return
        full = self.storages_full(img)
        if not (full["gold"] and full["elixir"]):
            return
        secs = float(u.get("max_rest_minutes", 180)) * 60
        why = "storages full"
        free_in = self._builders.free_in(time.monotonic()) if u.get("enabled") else None
        if free_in is not None and free_in > 0:
            secs = min(secs, free_in + 30)
            why = "storages full, every builder busy"
        elif u.get("enabled") and not (u.get("builders") or u.get("lab")):
            why = "storages full, upgrade queue done"
        self.emit("log", "The gold and elixir storages are full: another attack brings "
                         "nothing home")
        self.rest(secs, why=why)

    def builders_info(self) -> dict:
        """For the dashboards: free builders, when the next one is free, the lab, saving."""
        now = time.monotonic()

        def one(b):
            return {"free": b.free, "free_in": b.free_in(now),
                    "busy": [None if x is None else max(0.0, x - (now - b.read_at))
                             for x in b.busy]}
        return {"builders": one(self._builders), "lab": one(self._lab),
                "saving_for": pretty_name(self._saving) if self._saving else None}

    def wake_game(self, where: str = "home") -> None:
        """After a rest: the game may show "Anyone there?" or be loading. Wait for a screen
        the bot knows (pressing Reload when it's recognised), then go home as usual."""
        end = time.monotonic() + RELOAD_SECONDS
        while time.monotonic() < end:
            name, img = self.screen()
            if name in ("home", "bb_home"):
                return
            if name == "idle_reload":
                self.reload_game(img)
                continue
            if name != "unknown":
                break       # a window or popup go_home knows how to close
            self.wait(2.0)
        self.go_home(("home", "bb_home"))

    def reload_game(self, img) -> bool:
        """Press Reload on the "Anyone there?" dialog: a strong match on 2 of 4 frames."""
        if not self.confirmed("idle_reload", img):
            return False
        hit = find_one(img, self.t.get("btn_reload", warn=False), CONFIRM_THRESHOLD) \
            or find_one(self.d.screenshot(), self.t.get("btn_reload", warn=False),
                        CONFIRM_THRESHOLD)
        if not hit:
            return False
        self.emit("log", "The game went idle during the rest: pressing Reload")
        self.d.tap(*hit, wait=5.0)
        return True

    def check_storages_full(self) -> None:
        """On the home screen, after walls are done: stop once gold and elixir are full.

        The bot doesn't know the storages' capacity, so "full" means an attack won a fair
        amount of a resource but the storage barely grew (the game throws away what
        doesn't fit). Twice in a row for each, so one misread number can't stop it.
        """
        img = self.d.screenshot()
        have = {"gold": self.number(img, "home_gold"), "elixir": self.number(img, "home_elixir")}
        won = self.tracker.snapshot()["won"]
        now = {k: (have[k], int(won[k])) for k in have}
        last, self._fill_last = self._fill_last, now
        if last is None:
            return
        for k in have:
            gained, looted = now[k][0] - last[k][0], now[k][1] - last[k][1]
            if looted < FILL_MIN_LOOT or not now[k][0]:
                continue  # too little won (or an unreadable number) to tell anything
            if gained < looted * FILL_GROWTH:
                self._fill_full[k] = self._fill_full.get(k, 0) + 1
            else:
                self._fill_full[k] = 0
        if all(self._fill_full.get(k, 0) >= 2 for k in have):
            self.finish(f"Storages are full ({have['gold']:,} gold, {have['elixir']:,} elixir) "
                        "and no walls are left, so the bot stops.")

    def builder_walls(self) -> None:
        """Builder base walls, with builder base gold/elixir above builder_base.walls' keep
        amounts: the same builder menu as the village's, with its own templates and spots
        (walls.BUILDER_UI)."""
        from .walls import BUILDER_UI
        s = self.settings()
        w = dict(s["builder_base"].get("walls") or {})
        if not w.get("enabled") or not self.t.has(BUILDER_UI["builder_window"]):
            return
        self.tracker.phase("walls")
        self.emit("status", "Builder base: checking walls")
        up = WallUpgrader(self.d, self.c, self.t, s, note=lambda m: self.emit("log", m),
                          wait=self.wait, next_resource=getattr(self, "_bb_wall_next", "gold"),
                          ui=BUILDER_UI, walls_cfg=w)
        try:
            n = up.run(on_upgrade=self.tracker.record_bb_wall, stop=self.stop)
        except UnsafeTap as e:  # the tap was refused, so nothing was pressed: skip this pass
            self.emit("log", f"Builder base walls: skipped this pass. {e}")
            n = 0
        self._bb_wall_next = up.next_resource
        if n:
            self.emit("log", f"Upgraded {n} builder base wall(s)")
        self.go_home("bb_home")

    def tap_find_match(self, img) -> None:
        """Press Find a Match on the regular Battle card, the left one.

        The Multiplayer screen has a second Find a Match on the Ranked Battle card
        to its right, which uses up one of the limited ranked attacks. Only matches in
        the left quarter of the screen count.
        """
        left = [h for h in find_all(img, self.t.get("btn_find_match"), self.thr())
                if h[0] < img.shape[1] * 0.25]
        hit = min(left, key=lambda h: h[0])[:2] if left else self.c.p("find_match")
        self.d.tap(*hit, wait=1.5)

    def _open_scouting(self):
        """Battle -> Find a Match -> the scouting screen. Returns its screenshot, or None
        if the game ended up back on the village (a press it ignored)."""
        img = None
        for attempt in range(3):  # a tap right after the builder menu closes is sometimes ignored
            name, shot = self.screen()
            if name == "scout":  # already scouting (a frame of the village fooled go_home)
                log.info("Already on the scouting screen")
                return shot
            # Only on the Battle button itself: its spot is End Battle on the scouting screen.
            hit = find_one(shot, self.t.get("btn_attack"), self.thr()) if name == "home" else None
            if hit:
                self.d.tap(*hit, wait=1.5)
            else:
                self.wait(1.0)
            img = self.wait_for("multiplayer", timeout=10)
            if img is not None:
                break
            name, shot = self.screen()
            if name == "scout":
                return shot
            if name == "multiplayer":   # it opened just as the wait ran out
                img = shot
                break
            if name == "notify_popup" or (name == "home" and attempt > 0):
                self.clear_popup(shot)   # a popup over the village can swallow the tap
            elif name != "home":
                break
        if img is None:
            raise self.stuck("Pressed Battle but the Multiplayer screen didn't show.")
        self.tap_find_match(img)
        end = time.monotonic() + 25
        seen = {"home": 0, "multiplayer": 0}
        while time.monotonic() < end:
            name, shot = self.screen()
            if name == "scout":
                return shot
            if name == "ranked_confirm":  # that was the Ranked Battle card: never use one
                self.emit("log", "A Ranked Battle attack asked to be confirmed; pressed Cancel")
                self.go_home()
                return None
            if name == "train":  # current versions show My Army first: press its "Attack!"
                self.tap_tpl("btn_army_attack", "attack_confirm", shot, wait=1.5)
            # Count only steady reads: a single frame of either has turned out to be a
            # passing capture.
            for k in seen:
                seen[k] = seen[k] + 1 if name == k else 0
            if seen["multiplayer"] >= 2:  # Find a Match didn't register
                log.info("Still on Multiplayer, pressing Find a Match again")
                self.tap_find_match(shot)
                seen["multiplayer"] = 0
            if seen["home"] >= 3:
                log.info("Back on the village instead of scouting; pressing Battle again")
                return None
            self.wait(1.0)
        # Not the village, not scouting: don't press Battle here (its spot is End Battle
        # on the scouting screen, which sent the bot home in a loop). Stop and show it.
        raise self.stuck("Pressed Find a Match but the scouting screen never appeared.")

    def find_target(self, army: config.Army):
        """Open matchmaking and press Next until a base passes `evaluate`."""
        s = self.settings()["scouting"]
        self.tracker.phase("searching")
        started = time.monotonic()
        self.emit("status", "Searching for a base")
        img = None
        for _ in range(3):  # back on the village after Find a Match: start over
            img = self._open_scouting()
            if img is not None:
                break
        if img is None:
            raise self.stuck("The scouting screen never appeared.")

        for skip in range(int(s.get("max_skips", 60)) + 1):
            self.wait(1.5)  # let clouds clear and numbers settle
            self.zoom_out()  # the drop edges assume full zoom-out
            img = self.d.screenshot()
            base = read_base(img, self.c, self.t, self.cfg["connection"].get("tesseract_cmd"))
            v = evaluate(base, s)
            label = f"{base.gold:,}g {base.elixir:,}e {base.dark:,}d"
            if v.attack or skip == int(s.get("max_skips", 60)):
                self.emit("log", f"Attack: {label}" if v.attack
                          else f"Max skips reached, attacking: {label}")
                self.tracker.record_search(skip, time.monotonic() - started)
                self._skips = skip
                return base
            self.emit("status", f"Skipped {skip + 1}: {v.reason}")
            self.tap_tpl("btn_next", "next_base", img, wait=1.0)
        return None

    def watch_battle(self, b: dict) -> str | None:
        """Wait while the battle is going somewhere. Returns why to end it, or None if it ended.

        Ends on the first star (end_on_star, needs the star_earned template),
        when the damage box and the available-loot numbers stop changing for
        idle_seconds (troops are dead or stuck), or after wait_after_deploy.
        """
        start = time.monotonic()
        cap = b.get("wait_after_deploy", 120)
        idle_for = b.get("idle_seconds", 10)
        last, still_since = None, time.monotonic()
        while time.monotonic() - start < cap:
            name, img = self.screen()
            if name == "results":
                return None
            if b.get("end_on_star", True) and find_one(
                    crop(img, self.c.r("star_box")), self.t.get("star_earned", warn=False),
                    self.thr()):
                return "first star earned"
            now = progress_signature(img, self.c)
            if last is not None and changed(last, now):
                still_since = time.monotonic()
            last = now
            if time.monotonic() - still_since >= idle_for:
                return f"no damage or loot change for {idle_for}s"
            self.wait(2)
        return f"time limit ({cap}s)"

    def fight(self, army: config.Army, base) -> None:
        b = self.settings()["battle"]
        self.tracker.phase("attacking")
        started = time.monotonic()
        if not self.still_scouting():
            return
        n = self._attacks.get(army.name, 0)
        self._attacks[army.name] = n + 1
        side = attack.side_for(army, n)
        army, cards, empty = self.read_troop_bar(army, b)
        if army is None:   # the scouting screen closed while the bar was read
            return
        steps = attack.plan_attack(army, self.c, n, side=side,
                                   hero_ability_after=b.get("hero_ability_after", 1.0))
        self.emit("status", f"Attacking ({army.strategy}"
                            + (f", from {side.replace('_', ' ')})" if army.strategy == "one_side"
                               else ")"))
        attack.execute(self.d, self.c, steps, self.stop,
                       tap_interval=config.range_setting(b, "tap_interval", attack.TAP_INTERVAL, top=5),
                       cards=cards, empty=empty,
                       max_extra=int(b.get("max_extra_drops", 60)),
                       drag={"hold": float(b.get("drag_hold", attack.DRAG_HOLD)),
                             "end_hold": float(b.get("drag_end_hold", attack.DRAG_END_HOLD))}
                       if b.get("drag", True) else None)

        reason = self.watch_battle(b)
        if reason:
            self.emit("log", f"Ending battle: {reason}")
            self.end_battle()

        img = self.wait_for("results", timeout=b.get("max_seconds", 150))
        if img is None:
            raise RuntimeError("Results screen never appeared")
        seconds = time.monotonic() - started
        won, img = self.read_results(img)
        self.tracker.record_attack(
            won, available=Loot(base.gold, base.elixir, base.dark),
            side=side.replace("_", " ") if army.strategy == "one_side" else "all sides",
            star=True if reason == "first star earned" else None, seconds=seconds,
            skips=getattr(self, "_skips", None))
        self.emit("log", f"Won {won.gold:,}g {won.elixir:,}e {won.dark:,}d")
        if img is not None:  # else the game already left the results; go_home sorts it out
            self.tap_tpl("btn_return_home", "return_home", img, wait=2)

    def still_scouting(self) -> bool:
        """Right before dropping: is the game still on the scouting screen? If it went
        back to the village (it has on a new account, a few seconds after the base was
        read), nothing is dropped and the next cycle starts over from the village."""
        for look in range(3):   # one odd frame mustn't call off the attack
            name, _ = self.screen()
            if name in ("scout", "battle"):
                self._left_scouting = 0
                return True
            if look < 2:
                self.wait(0.7)
        self._left_scouting_once(name)
        return False

    def _left_scouting_once(self, name: str) -> None:
        """The scouting screen closed before anything was dropped: log it and let the
        next cycle go home, but stop after 3 in a row instead of looping."""
        self._left_scouting += 1
        if self._left_scouting >= 3:
            raise self.stuck("The scouting screen closed before the attack 3 times in a "
                             f"row (now on: {name}). Is an army trained on this account?")
        self.emit("log", f"The scouting screen closed before the attack (now on: {name}); "
                         "nothing dropped, starting over", "warn")

    def read_troop_bar(self, army: config.Army, b: dict):
        """Read the troop bar (battle.read_troop_bar) and fit the army to it: which cards are
        there, where, and what kind. Returns (army, slot -> tap spot, slot -> card grey?);
        the last two are None when it's off or nothing was read, and the army's own slots
        and counts are used as before."""
        detect = army.name == config.DETECT
        if detect:   # the Detect army is whatever the bar holds, each card dropped till grey
            b = {**b, "read_troop_bar": True, "drop_until_empty": True}
        if not b.get("read_troop_bar", False):
            return army, None, None
        shot = self.d.screenshot()
        cards = troopbar.read(shot)
        if not cards and detect:   # one more look: clouds or a passing frame
            self.wait(1.0)
            if not self.still_scouting():
                return None, None, None
            shot = self.d.screenshot()
            cards = troopbar.read(shot)
            if not cards:
                raise self.stuck("Army is set to Detect but the scouting screen shows no "
                                 "troop bar cards. Is an army trained on this account?", shot)
        if not cards:
            self.emit("log", "Couldn't read the troop bar; using the army's slots and counts",
                      "warn")
            return army, None, None
        self.emit("log", f"Troop bar: {troopbar.describe(cards)}")
        fitted, notes = attack.fit_to_bar(army, cards, quiet=detect)
        for line in notes:
            self.emit("log", line)
        if any(t.slot >= len(cards) for t in army.troops):
            self._save_once(self.d.screenshot(), "troop_bar_short",
                            "The troop bar had fewer cards than the army lists")
        by_slot = {c.index: c for c in cards}
        spots = {c.index: troopbar.tap_point(c, self.c) for c in cards}
        empty = None
        if b.get("drop_until_empty", False):
            said = set()

            def empty(slot: int):
                """True: card grey. False: still in colour. "unknown": the card can't be
                seen but the battle is on (drop its planned count, nothing extra).
                "gone": the battle screen is gone, so nothing more is dropped."""
                card = by_slot.get(slot)
                if card is None:
                    return False
                shot = self.d.screenshot()
                now = troopbar.state(shot, card)
                if now in ("colour", "grey"):
                    return now == "grey"
                name, shot = self.screen()      # one odd frame mustn't end the attack
                if name in ("scout", "battle"):
                    if now == "unsure-grey":    # used up, its outline faded into the ground
                        return True
                    if slot not in said:
                        said.add(slot)
                        self.emit("log", f"Couldn't see slot {slot}'s card: dropping its "
                                         "planned count only", "warn")
                        self._save_once(shot, "troop_bar_unseen", "Couldn't see a troop bar card")
                    return "unknown"
                self.emit("log", f"The battle screen is gone ({name}): stopped dropping", "warn")
                return "gone"
        return fitted, spots, empty

    def results_loot(self, img) -> Loot:
        """Gold, elixir and dark on the results screen."""
        if has_digit_templates(self.t, "scout_digit"):
            rows = read_rows(crop(img, self.c.r("result_band")), self.t, "scout_digit")
            won = Loot(*(rows + [0, 0, 0])[:3])
            if won == Loot(0, 0, 0):
                self._save_once(img, "results_unread")
            return won
        return Loot(self.number(img, "result_gold"), self.number(img, "result_elixir"),
                    self.number(img, "result_dark"))

    def _keep_results_shot(self, img, won: Loot, keep: int = 30) -> None:
        """Save each results screen with what was read in its name (the last `keep`), so
        a misread can be checked against the picture: screenshots/results/."""
        try:
            import cv2
            from pathlib import Path
            out = Path(__file__).resolve().parent.parent / "screenshots" / "results"
            out.mkdir(parents=True, exist_ok=True)
            name = f"{time.strftime('%Y%m%d_%H%M%S')}_{won.gold}g_{won.elixir}e_{won.dark}d.png"
            cv2.imwrite(str(out / name), img)
            for old in sorted(out.glob("*.png"))[:-keep]:
                old.unlink()
        except Exception:
            log.exception("Could not save the results screenshot")

    def _save_once(self, img, what: str,
                   say: str = "Couldn't read the loot on the results screen") -> None:
        """Save one screenshot of `what` per run, to send in when a read keeps failing
        (only with debug: screenshots: true; otherwise `say` is logged once)."""
        saved = getattr(self, "_saved", set())
        if what in saved:
            return
        self._saved = saved | {what}
        if not self.settings().get("debug", {}).get("screenshots"):
            self.emit("log", say)
            return
        try:
            import cv2
            from pathlib import Path
            out = Path(__file__).resolve().parent.parent / "screenshots"
            out.mkdir(exist_ok=True)
            path = out / f"{what}_{time.strftime('%Y%m%d_%H%M%S')}.png"
            cv2.imwrite(str(path), img)
            self.emit("log", f"{say} (screenshot: {path})")
        except Exception:
            log.exception("Could not save a screenshot")

    def read_results(self, img, loot=None):
        """The loot on the results screen, once it has stopped counting up.

        One read a second in sometimes caught the count-up mid-way (or a frame
        that wasn't the results screen and read 0), so read until two reads agree.
        """
        last = None
        for _ in range(6):
            self.wait(0.8)
            name, shot = self.screen()
            if name != "results":
                continue
            img = shot
            won = (loot or self.results_loot)(img)
            if won == last:
                if self.settings().get("debug", {}).get("save_results"):
                    self._keep_results_shot(img, won)
                return won, img
            last = won
        if last is None:
            log.warning("Couldn't read the results screen; counting this attack as 0 loot")
            return Loot(0, 0, 0), None
        return last, img

    def check_uncovered(self) -> None:
        """Stop if another window lies over the game: it would hide buttons and eat clicks."""
        cover = getattr(self.d, "covering_window", None)
        title = cover() if cover else None
        if title:
            raise RuntimeError(f"The window '{title}' is covering part of the game, so the bot "
                               "can't see or click everything there. Move it off the game "
                               "window (put the cocbot dashboard beside it) and press Start.")

    def cycle(self) -> None:
        self.tracker.phase("other")
        self.check_stop_after()
        self.check_schedule()
        self.check_uncovered()
        # Farm whichever village the game is showing: start the bot in the builder base to
        # farm it, in the village for the village.
        where = self.go_home(("home", "bb_home"))
        self.tracker.set_mode("builder" if where == "bb_home" else "home")
        if where == "bb_home":
            from .builder import BuilderBase
            BuilderBase(self).cycle()
            return
        army = config.active_army(self.settings())
        self.train(army)
        self.upgrades()
        self.walls()
        self.rest_if_full()
        base = self.find_target(army)
        if base is not None:
            self.fight(army, base)
