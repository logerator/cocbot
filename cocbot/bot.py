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

import collections
import logging
import random
import queue
import threading
import time

from . import attack, config, troopbar
from .coords import Coords
from .loot import Loot, LootTracker
from .scout import BaseInfo, evaluate, read_base
from .vision import Templates, crop, find_all, find_one, has_digit_templates, read_number, read_rows
from .walls import WallUpgrader, gem_offer_close_point

log = logging.getLogger(__name__)


class _RecentLog(logging.Handler):
    """Keeps the bot's last log lines (taps, screens seen) for the stuck_*.txt report."""

    def __init__(self, size: int = 80):
        super().__init__(logging.DEBUG)
        self.lines = collections.deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s %(name)s: %(message)s"))

    def emit(self, record) -> None:
        try:
            self.lines.append(self.format(record))
        except Exception:
            pass


RECENT_LOG = _RecentLog()
logging.getLogger("cocbot").addHandler(RECENT_LOG)

# Screen name -> template that only appears on that screen. Order matters:
# the scouting screen also shows "End battle", so it is checked before battle.
SCREENS = [
    # "End Battle?" (Cancel / Okay) over a battle: first, since End Battle shows through
    ("end_confirm", "end_battle_dialog"),
    ("results", "btn_return_home"),
    ("results", "bb_btn_return_home"),  # builder base versions, only if they look different
    ("scout", "btn_next"),
    ("battle", "btn_surrender"),   # mid-battle the button reads "Surrender"
    ("battle", "btn_end_battle"),
    ("battle", "bb_btn_surrender"),
    ("battle", "bb_battle"),           # builder base: the "Defender" label, every stage
    ("ranked_confirm", "confirm_attack"),  # "Confirm Attack": a Ranked Battle. Always Cancel
    ("train", "train_window"),
    # "You need more Elixir -- Buy the missing ...?" over a Wall dialog: its button spends
    # gems, so only its red X is ever pressed (walls.gem_offer_close_point)
    ("gem_buy", "gem_buy_dialog"),
    # Builder base versions first: the village builder_window matches the builder base
    # panel too (same title), and it shows behind the builder base wall dialog, whose X is
    # elsewhere. bb_upgrade_window matched none of logan's village screens.
    ("bb_upgrade", "bb_upgrade_window"),  # builder base wall dialog ("Upgrade to level N?")
    ("upgrade", "upgrade_window"), # an "Upgrade X to Level N?" dialog: closed, never confirmed
    ("bb_builder", "bb_builder_window"),  # Buildings & Heroes (either village: same title, same X)
    ("builder", "builder_window"),
    ("shop", "shop_window"),       # never wanted: closed with its own X if it shows up
    ("reward_crate", "reward_tap"),     # star bonus crate: "Tap!" above it until it opens
    ("reward_crate", "reward_pins"),    # the same crate while "Tap!" blinks off: the pin bar
    ("reward_done", "btn_continue"),    # what the crate held: press Continue
    ("star_bonus", "star_bonus"),       # village "Star Bonus received!" popup: press Claim
    ("bb_star_bonus", "bb_star_bonus"), # builder base "Star Bonus!" popup: press its Okay
    ("notify_popup", "notify_popup"),   # "Notifications" (All Builders are busy...): Not now
    ("multiplayer", "btn_find_match"),
    ("bb_match", "bb_btn_find_now"),  # builder base: the window after pressing Attack
    ("bb_cart", "bb_cart_window"),    # builder base: the Elixir Cart window
    ("bb_home", "bb_btn_attack"),     # builder base, checked before the village
    ("home", "btn_attack"),
]
# Templates only builder base mode uses: not warned about, or listed in stuck reports, when
# they are missing.
OPTIONAL_PREFIXES = ("bb_",)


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
CLOSE_WITH_X = ("train", "upgrade", "builder", "shop", "bb_match", "bb_cart", "bb_upgrade",
                "bb_builder")
CONFIRM_THRESHOLD = 0.9

# end_battle: press End Battle at most END_PRESSES times, END_REPRESS s apart while no
# "End Battle?" dialog shows, and give up after END_TIMEOUT s without results.
END_PRESSES = 4
END_REPRESS = 2.5
END_TIMEOUT = 15.0
# The village's Battle button darker than this share of its template's brightness means
# a popup covers the village: logan's home 1.14, Star Bonus popup 0.57, Settings 0.51.
HOME_DIMMED = 0.75
# go_home: seconds between the two reads that must both show the target screen.
HOME_RECHECK = 0.6
# _open_scouting: most loops, popups cleared included (3 Battle presses at most).
OPEN_SCOUTING_LOOPS = 8
# A button darker than this share of its template's brightness is behind a dialog.
DIMMED = 0.6


# The star bonus crate's middle, this many px (1600x900) below its "Tap!" label.
REWARD_CRATE_BELOW = 280
REWARD_CRATE_TAPS = 4  # taps that open it, done in a row
# The "Tap!" label blinks off about every second; the bar of rolling pins under the crate
# stays. The crate's middle is this many px (1600x900) above the bar's middle.
REWARD_CRATE_ABOVE_PINS = 305

# Star Bonus popups and the button that collects each: pressed only once the popup's title
# matched and the button itself matches strongly (a green button alone looks like others).
STAR_BONUS_BUTTONS = {
    "star_bonus": ("btn_claim", "Village Star Bonus received; pressing Claim"),
    "bb_star_bonus": ("bb_star_bonus_okay", "Builder base Star Bonus collected; pressing Okay"),
}
# Popups that can cover the home screen (Battle still shows through the dim). go_home
# clears each of them.
COVERING_POPUPS = ("star_bonus", "bb_star_bonus", "notify_popup", "reward_crate",
                   "reward_done")

# "Pick a Reward!" (an event: three cards over the battle at 30%, 70% and 100% damage).
# Which card to take: logan, 2026-12-14: a random one each time the cards show (it was
# left, left, then far right). battle.reward_picks, if set, still fixes the order.
REWARD_SIDES = ("left", "middle", "right")
REWARD_TRIES = 3   # taps on the card before giving up (it stopped the battle stuck)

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


class StarEarned(Exception):
    """Raised before a drop tap once the first star shows (battle.end_on_star): the
    deployment stops there and the battle is ended."""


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
        # Called before every tap, tap_many and drag while set (village battles: picks a
        # "Pick a Reward!" card first, so a drop never lands on the cards).
        self.before_tap = None
        self._in_before = False

    def _before(self) -> None:
        if self.before_tap is None or self._in_before:
            return
        self._in_before = True
        try:
            self.before_tap()
        finally:
            self._in_before = False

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
        self._before()
        log.debug("tap %d,%d", x, y)
        self._d.tap(x, y, wait=wait)
        log.debug("tap %d,%d done", x, y)

    def tap_many(self, x: int, y: int, count: int, gap: float = 0.08) -> None:
        self._check(x, y)
        self._before()
        self._d.tap_many(x, y, count, gap)

    def drag(self, path, hold: float, seconds: float, end_hold: float = 0.0) -> None:
        """Press on path[0], hold, move through the path, let go. Refused (UnsafeTap)
        if any point on it is in a no-tap zone."""
        for x, y in path:
            self._check(x, y)
        self._before()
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
        self._reward_picks = 0   # "Pick a Reward!" cards taken this battle
        self._started = time.monotonic()
        self._walls_at_start = 0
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
            if find_one(img, self.t.get(tpl, warn=not tpl.startswith(OPTIONAL_PREFIXES)),
                        self.thr()):
                if name == "home" and self.dimmed(img, tpl, HOME_DIMMED):
                    # Battle shows through a popup's dark backdrop: the Star Bonus popup
                    # and its crate read as "home" on many frames (logan's log, 2026-12-14)
                    name = "covered"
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
            if name.startswith(OPTIONAL_PREFIXES) and not self.t.has(name):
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
            recent = "\n".join(RECENT_LOG.lines)
            path.with_suffix(".txt").write_text(f"{what}\n{scores}\n\nLast log lines:\n{recent}\n",
                                                encoding="utf-8")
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

    def confirm_end_battle(self, img) -> None:
        """The "End Battle?" dialog is up: press its Okay (where btn_okay is seen, else its
        measured spot; the dialog's title was recognised, so the spot is its Okay)."""
        okay = find_one(img, self.t.get("btn_okay", warn=False), self.thr())
        self._end_okays = getattr(self, "_end_okays", 0) + 1
        if self._end_okays > 4:
            self._end_okays = 0
            raise self.stuck("The End Battle? dialog stayed open after pressing Okay 4 times.",
                             img)
        self.emit("log", "End Battle? dialog: pressing Okay")
        self.d.tap(*(okay or self.c.p("end_battle_confirm")), wait=1.5)

    def end_button_dimmed(self, img) -> bool:
        """Whether End Battle / Surrender shows darkened, as it does behind any dialog.

        Template scores don't drop when the game dims the battle behind a dialog, but the
        button's brightness does: on logan's "End Battle?" screenshot it is under half the
        template's (56 vs 127), on the stuck battle with no dialog it is the same (127).
        """
        return any(self.dimmed(img, name) for name in
                   ("btn_surrender", "bb_btn_surrender", "btn_end_battle")
                   if find_one(img, self.t.get(name, warn=False), self.thr()))

    def dimmed(self, img, name: str, ratio: float = DIMMED) -> bool:
        """Whether template `name`, where it matches, is darker than `ratio` of the
        template's own brightness: the game darkens everything behind a popup or dialog,
        and template scores don't see that."""
        for tpl in self.t.get(name, warn=False):
            hit = find_one(img, [tpl], self.thr())
            if not hit:
                continue
            th, tw = tpl.shape[:2]
            x, y = hit[0] - tw // 2, hit[1] - th // 2
            here = img[max(0, y):y + th, max(0, x):x + tw]
            return here.size > 0 and float(here.mean()) < ratio * float(tpl.mean())
        return False

    def end_battle(self, img=None) -> None:
        """Press "End Battle" (scouting) or "Surrender" (mid-battle), same spot, then Okay
        on the "End Battle?" dialog it opens.

        Okay is only pressed on a dialog the bot sees (end_battle_dialog or btn_okay): with
        no dialog up, its spot is the middle of the battlefield, where a tap drops a troop or
        a spell instead (logan's stuck screenshot, 2026-12-13, showed "No Spells left" there).
        A dialog the templates miss (another wording) still darkens the battle behind it,
        so only then is Okay pressed at its measured spot. When no dialog comes up, End
        Battle itself didn't register, so press it again, up to END_PRESSES times, then
        stop with a screenshot.
        """
        def press_end(shot) -> None:
            hit = (find_one(shot, self.t.get("btn_surrender", warn=False), self.thr())
                   or find_one(shot, self.t.get("bb_btn_surrender", warn=False), self.thr())
                   or find_one(shot, self.t.get("btn_end_battle"), self.thr()))
            log.debug("End Battle button %s", f"seen at {hit}" if hit else "not seen")
            self.d.tap(*(hit or self.c.p("end_battle")), wait=0.3)

        self._end_okays = 0
        presses = 0
        blind_okays = 0
        last_press = 0.0
        home_reads = 0
        end = time.monotonic() + END_TIMEOUT
        name = None
        while time.monotonic() < end:
            name, img = self.screen()
            log.debug("end_battle: screen %s", name)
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
            if name == "end_confirm" or find_one(img, self.t.get("btn_okay", warn=False),
                                                 self.thr()):
                self.confirm_end_battle(img)
                end = max(end, time.monotonic() + 6)   # give the results time to come
                continue
            if name in ("scout", "battle") and blind_okays < 2 and self.end_button_dimmed(img):
                blind_okays += 1
                self.emit("log", "A dialog is over the battle: pressing Okay at its usual spot")
                self.d.tap(*self.c.p("end_battle_confirm"), wait=1.5)
                continue
            if name in ("scout", "battle") and time.monotonic() - last_press >= END_REPRESS:
                if presses >= END_PRESSES:
                    break
                if presses:
                    self.emit("log", f"No End Battle? dialog, pressing End Battle again "
                                     f"(try {presses + 1})")
                press_end(img)
                presses += 1
                last_press = time.monotonic()
                continue
            self.wait(0.4)
        self.check_uncovered()
        if name in ("scout", "battle"):
            raise self.stuck(f"Pressed End Battle {presses} times but the End Battle? "
                             "dialog never came up.", img)
        raise self.stuck("Pressed End Battle but the battle didn't end.", img)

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
        unknown, remeasured, x_presses, gem_misses = 0, False, 0, 0
        for _ in range(20):
            name, img = self.screen()
            if name in targets:
                # The village reads through for a frame around the Star Bonus crate
                # (logan's log, 2026-12-14: crate, "home", crate), so believe it twice.
                self.wait(HOME_RECHECK)
                again, img = self.screen()
                if again == name:
                    return name
                continue
            weak = name in CLOSE_WITH_X and not self.confirmed(name, img)
            if weak:
                # These closes tap inside the no-tap zone by the gem bar, so a weak match
                # isn't enough: a dialog's brown title bar once passed for My Army and the
                # close tap hit the gem bar's + (the Shop). Treat it as unrecognised.
                log.warning("'%s' matched only weakly; not tapping its close X", name)
            if name in ("unknown", "covered") or weak:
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
                label = find_one(img, self.t.get("reward_tap"), self.thr())
                if label:
                    x, y = label
                    y += self.c.scale(0, REWARD_CRATE_BELOW)[1]
                else:  # "Tap!" blinked off: go by the pin bar under the crate
                    x, y = find_one(img, self.t.get("reward_pins"), self.thr())
                    y -= self.c.scale(0, REWARD_CRATE_ABOVE_PINS)[1]
                for i in range(REWARD_CRATE_TAPS):  # it takes four taps: no need to look between
                    self.d.tap(x, y, wait=0.35 if i < REWARD_CRATE_TAPS - 1 else 1.0)
                continue
            if name == "notify_popup":
                if not self.clear_popup(img):
                    unknown += 1
                    if unknown >= 4:
                        raise self.stuck("A Notifications popup is open but neither Not now nor "
                                         "its close X was found.", img)
                    self.wait(1.0)
                continue
            if name in STAR_BONUS_BUTTONS:
                button, msg = STAR_BONUS_BUTTONS[name]
                ok = find_one(img, self.t.get(button, warn=False), CONFIRM_THRESHOLD)
                if ok:
                    self.emit("log", msg)
                    self.d.tap(*ok, wait=2.5)  # the reward crate takes a moment to come in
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
            elif name in ("scout", "battle", "end_confirm"):
                self.end_battle(img)
            elif name == "gem_buy":
                x = gem_offer_close_point(img, self.t, self.c)
                if x and self.confirmed("gem_buy", img):
                    self.emit("log", "The game offered to buy missing loot with gems; closing "
                                     "that offer with its X (nothing bought)")
                    self.d.tap(*x, wait=1.2)
                else:
                    gem_misses += 1
                    if gem_misses >= 3:
                        raise self.stuck("A 'You need more ...' gem offer is open but its X "
                                         "wasn't clearly found. Close it yourself; never press "
                                         "its gem button.", img)
                    self.wait(1.0)
            elif name == "upgrade":
                self.d.tap(*self.c.p("upgrade_close"), wait=1, allow=True)
            elif name in ("builder", "bb_builder"):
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
        if self._filling:  # no walls left to open the builder menu for
            self.check_storages_full()
            return
        left = self.walls_left()
        if left is not None:  # don't go past the limit inside one pass either
            s["walls"]["max_per_cycle"] = min(int(s["walls"].get("max_per_cycle", 5)), left)
        self.tracker.phase("walls")
        self.emit("status", "Checking walls")
        for attempt in range(2):
            w = WallUpgrader(self.d, self.c, self.t, s, note=lambda m: self.emit("log", m),
                             wait=self.wait, next_resource=self._wall_next)
            try:
                n = w.run(on_upgrade=self.tracker.record_wall, stop=self.stop)
            except UnsafeTap as e:  # the tap was refused, so nothing was pressed: skip this pass
                self.emit("log", f"Walls: skipped this pass. {e}")
                n = 0
            # The Star Bonus popup comes in a few seconds after Return Home, over the
            # builder button (logan's log, 2026-12-14): clear it and open the menu again.
            if attempt or not getattr(w, "menu_failed", False) \
                    or self.screen()[0] not in COVERING_POPUPS + ("covered",):
                break
            self.emit("log", "Walls: a popup covered the village; clearing it and trying again")
            self.go_home()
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

    def my_army_attack(self, img) -> bool:
        """Press My Army's Attack! if My Army is really open: its title strongly on 2 of up
        to 4 frames and the Attack! button itself seen. On logan's second account single
        frames of the plain village and of battles read as My Army, and Attack! taps on
        them kept the bot from ever pressing Battle (2026-12-14 06:12)."""
        if not self.confirmed("train", img):
            log.info("My Army matched only weakly; not pressing its Attack!")
            return False
        shot = self.d.screenshot()
        hit = find_one(shot, self.t.get("btn_army_attack", warn=False), CONFIRM_THRESHOLD)
        if not hit:
            log.info("My Army is open but its Attack! button wasn't seen")
            return False
        self.emit("log", "My Army is open; pressing its Attack!")
        self.d.tap(*hit, wait=1.5)
        return True

    def _wait_past_battle(self, timeout: float):
        """After Battle: wait for Multiplayer, or the scouting screen if the game is already
        there. Returns (name, screenshot), or (None, None) when neither showed."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            name, img = self.screen()
            if name == "train" and not self.confirmed("train", img):
                name = "unknown"   # a single frame that only looks like My Army
            if name in ("multiplayer", "scout", "covered", "train") or name in COVERING_POPUPS:
                return name, img   # a popup (the Star Bonus crate) is cleared by the caller
            self.wait(1.0)
        return None, None

    def _open_scouting(self):
        """Battle -> Find a Match -> the scouting screen. Returns its screenshot, or None
        if the game ended up back on the village (a press it ignored)."""
        img = None
        attempt = 0
        for _ in range(OPEN_SCOUTING_LOOPS):
            if attempt >= 3:  # a tap right after the builder menu closes is sometimes ignored
                break
            name, shot = self.screen()
            if name == "train":
                # My Army, which current versions show after Find a Match, came in late
                # (logan's log, 2026-12-14): press its Attack! as the Find a Match wait does
                if self.my_army_attack(shot):
                    shot = self._wait_for_scouting()
                    if shot is not None:
                        return shot
                for _ in range(3):   # else a passing frame: look again
                    name, shot = self.screen()
                    if name != "train":
                        break
            if name in COVERING_POPUPS or name == "covered":  # e.g. Star Bonus: Claim it first
                self.go_home()
                name, shot = self.screen()
            if name == "scout":        # already past Battle: carry on from here
                log.info("Already on the scouting screen")
                return shot
            if name == "multiplayer":
                img = shot
                break
            # Press Battle only where its button is seen: its fixed spot is End Battle on
            # the scouting screen.
            hit = find_one(shot, self.t.get("btn_attack"), self.thr()) if name == "home" else None
            if hit:
                self.d.tap(*hit, wait=1.5)
            attempt += 1
            name, img = self._wait_past_battle(timeout=10)
            if name == "train":   # My Army: handled at the top of the loop, not a new press
                attempt -= 1
                continue
            if name in COVERING_POPUPS or name == "covered":
                # the Star Bonus crate came in after Battle was pressed: clear it, and
                # don't count that press, the crate swallowed it
                self.go_home()
                attempt -= 1
                img = None
                continue
            if name == "scout":
                log.info("The game went straight on to scouting")
                return img
            if name == "multiplayer":
                break
            img = None
            name, shot = self.screen()
            if name in COVERING_POPUPS and name != "notify_popup" or name in ("unknown",
                                                                              "covered"):
                # e.g. the Star Bonus crate came in after Battle was pressed (its "Tap!"
                # blinks, so it can also read as unknown): clear it, then Battle again
                self.go_home()
            elif name == "notify_popup" or (name == "home" and attempt > 1):
                self.clear_popup(shot)   # a popup over the village can swallow the tap
            elif name != "home":
                break
        if img is None:
            raise self.stuck("Pressed Battle but the Multiplayer screen didn't show.")
        self.tap_find_match(img)
        return self._wait_for_scouting()

    def _wait_for_scouting(self):
        """After Find a Match (or My Army's Attack!): the scouting screen's screenshot, or
        None when the game went back to the village. Presses My Army's Attack! and Find a
        Match again where they show."""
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
                if not self.my_army_attack(shot):
                    self.wait(1.0)   # a passing frame: it neither counts nor resets anything
                    continue
            # Count only steady reads: a single frame of either has turned out to be a
            # passing capture.
            for k in seen:
                seen[k] = seen[k] + 1 if name == k else 0
            if seen["multiplayer"] >= 2:  # Find a Match didn't register
                log.info("Still on Multiplayer, pressing Find a Match again")
                self.tap_find_match(shot)
                seen["multiplayer"] = 0
            # 5 reads: My Army took over 5 s to come in once, and the village read through
            # until then (logan's log, 2026-12-14 04:16)
            if seen["home"] >= 5:
                log.info("Back on the village instead of scouting; pressing Battle again")
                return None
            self.wait(1.0)
        # Not the village, not scouting: don't press Battle here (its spot is End Battle
        # on the scouting screen, which sent the bot home in a loop). Stop and show it.
        raise self.stuck("Pressed Find a Match but the scouting screen never appeared.")

    def read_scouted_loot(self, tries: int = 3):
        """Read the available loot, only from a frame that shows the scouting screen's Next
        button. A 0 (often a passing frame of the village, or numbers still coming in)
        is read again from fresh frames, keeping the highest read of each resource."""
        tess = self.cfg["connection"].get("tesseract_cmd")
        img, best = None, None
        for attempt in range(tries):
            shot = self.d.screenshot()
            if find_one(shot, self.t.get("btn_next"), self.thr()):
                img = shot
                b = read_base(shot, self.c, self.t, tess)
                best = b if best is None else BaseInfo(max(best.gold, b.gold),
                                                       max(best.elixir, b.elixir),
                                                       max(best.dark, b.dark))
                if best.gold and best.elixir:
                    break
            if attempt < tries - 1:
                self.wait(0.6)
        if best is None:  # Next never showed: read the last frame as before
            img = shot
            best = read_base(img, self.c, self.t, tess)
        return img, best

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
            img, base = self.read_scouted_loot()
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

    def reward_showing(self, img) -> bool:
        """Whether the "Pick a Reward!" banner is over the battle."""
        return bool(find_one(crop(img, self.c.r("reward_banner")),
                             self.t.get("reward_pick", warn=False), self.thr()))

    def reward_side(self, n: int) -> str:
        """Which card the n-th pick (0 = first) of a battle takes: a random one, unless
        battle.reward_picks lists them."""
        picks = self.settings()["battle"].get("reward_picks")
        if not picks:
            return random.choice(REWARD_SIDES)
        side = str(picks[min(n, len(picks) - 1)]).lower()
        if side not in REWARD_SIDES:
            raise ValueError(f"battle.reward_picks: {side!r} isn't one of {REWARD_SIDES}")
        return side

    def pick_reward(self, img=None) -> bool:
        """If "Pick a Reward!" is up, tap the card for this pick (see reward_side) and wait
        for the cards to go. Returns whether there was one. Only ever taps once the banner
        matched; if the cards stay after REWARD_TRIES taps, stops with a screenshot."""
        img = self.d.screenshot() if img is None else img
        if not self.reward_showing(img):
            return False
        n = self._reward_picks
        side = self.reward_side(n)
        for attempt in range(REWARD_TRIES):
            self.emit("log", f"Pick a Reward #{n + 1}: taking the {side} card"
                             + (f" (try {attempt + 1})" if attempt else ""))
            self.d.tap(*self.c.p(f"reward_{side}"), wait=0.6)
            for _ in range(5):
                img = self.d.screenshot()
                if not self.reward_showing(img):
                    self._reward_picks = n + 1
                    return True
                self.wait(0.4)
        raise self.stuck(f"Tapped the {side} reward card {REWARD_TRIES} times but "
                         "\"Pick a Reward!\" stayed up.", img)

    def star_earned(self, img) -> bool:
        return bool(find_one(crop(img, self.c.r("star_box")),
                             self.t.get("star_earned", warn=False), self.thr()))

    def _guard_rewards(self) -> None:
        """GuardedDevice.before_tap during a village battle. While troops are still going
        down, a first star (end_on_star) stops the deployment: logan saw the bot carry on
        dropping heroes and spells after the star instead of ending the battle."""
        img = self.d.screenshot()
        if getattr(self, "_deploying", False) and self.star_earned(img):
            raise StarEarned
        self.pick_reward(img)

    def wait_results(self, timeout: float):
        """wait_for("results"), picking any reward shown on the way (the 100% one comes
        as the battle ends)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            name, img = self.screen()
            if name == "results":
                return img
            if name == "end_confirm":
                self.confirm_end_battle(img)
                continue
            if self.pick_reward(img):
                continue
            self.wait(1.0)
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
            if name == "end_confirm":   # the battle is being ended already: finish that
                return "End Battle? dialog open"
            if self.pick_reward(img):
                still_since = time.monotonic()   # the cards hid the damage box meanwhile
                last = None
                continue
            if b.get("end_on_star", True) and self.star_earned(img):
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
        n = self._attacks.get(army.name, 0)
        self._attacks[army.name] = n + 1
        self._reward_picks = 0
        self._end_okays = 0
        self.d.before_tap = self._guard_rewards
        try:
            self._fight(army, base, b, n, started)
        finally:
            self.d.before_tap = None

    def _fight(self, army: config.Army, base, b: dict, n: int, started: float) -> None:
        side = attack.side_for(army, n)
        army, cards, empty = self.read_troop_bar(army, b)
        steps = attack.plan_attack(army, self.c, n, side=side,
                                   hero_ability_after=b.get("hero_ability_after", 1.0))
        self.emit("status", f"Attacking ({army.strategy}"
                            + (f", from {side.replace('_', ' ')})" if army.strategy == "one_side"
                               else ")"))
        self._deploying = bool(b.get("end_on_star", True))
        try:
            attack.execute(self.d, self.c, steps, self.stop,
                           tap_interval=config.range_setting(b, "tap_interval", attack.TAP_INTERVAL,
                                                             top=5),
                           cards=cards, empty=empty,
                           max_extra=int(b.get("max_extra_drops", 60)),
                           drag={"hold": float(b.get("drag_hold", attack.DRAG_HOLD)),
                                 "end_hold": float(b.get("drag_end_hold", attack.DRAG_END_HOLD))}
                           if b.get("drag", True) else None)
            reason = None
        except StarEarned:
            reason = "first star earned"
            self.emit("log", "First star earned while deploying; the rest stays in the bar")
        finally:
            self._deploying = False

        reason = reason or self.watch_battle(b)
        if reason:
            self.emit("log", f"Ending battle: {reason}")
            self.end_battle()

        img = self.wait_results(timeout=b.get("max_seconds", 150))
        if img is None:
            raise self.stuck("The results screen never appeared after the battle.")
        self.d.before_tap = None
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

    def read_troop_bar(self, army: config.Army, b: dict):
        """Read the troop bar (battle.read_troop_bar) and fit the army to it: which cards are
        there, where, and what kind. Returns (army, slot -> tap spot, slot -> card grey?);
        the last two are None when it's off or nothing was read, and the army's own slots
        and counts are used as before."""
        if not b.get("read_troop_bar", False):
            return army, None, None
        cards = troopbar.read(self.d.screenshot())
        if not cards:
            self.emit("log", "Couldn't read the troop bar; using the army's slots and counts",
                      "warn")
            return army, None, None
        self.emit("log", f"Troop bar: {troopbar.describe(cards)}")
        fitted, notes = attack.fit_to_bar(army, cards)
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
        self.walls()
        base = self.find_target(army)
        if base is not None:
            self.fight(army, base)
