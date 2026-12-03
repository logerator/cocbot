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
import time

from . import attack, config
from .coords import Coords
from .loot import Loot, LootTracker
from .scout import evaluate, read_base
from .vision import Templates, find_one, read_number
from .walls import WallUpgrader

log = logging.getLogger(__name__)

# Screen name -> template that only appears on that screen. Order matters:
# the scouting screen also shows "End battle", so it is checked before battle.
SCREENS = [
    ("results", "btn_return_home"),
    ("scout", "btn_next"),
    ("battle", "btn_surrender"),   # mid-battle the button reads "Surrender"
    ("battle", "btn_end_battle"),
    ("train", "train_window"),
    ("builder", "builder_window"),
    ("multiplayer", "btn_find_match"),
    ("home", "btn_attack"),
]


class BotStopped(Exception):
    pass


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
        w, h = device.resolution()
        self.c = Coords(w, h, cfg.get("coords"))

    # -- plumbing ----------------------------------------------------------------
    def emit(self, kind: str, text: str) -> None:
        self.events.put({"type": kind, "text": text, "time": time.strftime("%H:%M:%S")})
        log.info(text)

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
            if find_one(img, self.t.get(tpl), self.thr()):
                return name, img
        return "unknown", img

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

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _run(self) -> None:
        if hasattr(self.d, "reset_failsafe"):
            self.d.reset_failsafe()  # the click on Start moved the mouse
        self.tracker.start()
        self.emit("status", "Running")
        try:
            while not self.stop.is_set():
                self.cycle()
        except BotStopped:
            pass
        except Exception as e:  # surface any failure in the dashboard instead of dying silently
            log.exception("Bot crashed")
            self.emit("log", f"Error: {e}")
        finally:
            self.tracker.pause()
            self.emit("status", "Stopped")

    def end_battle(self, img=None) -> None:
        """Press "End Battle" (scouting) or "Surrender" (mid-battle), same spot.

        Surrendering mid-battle asks "Surrender?" first, so press Okay when the
        game hasn't moved on to the results or home screen by itself.
        """
        img = self.d.screenshot() if img is None else img
        hit = (find_one(img, self.t.get("btn_surrender", warn=False), self.thr())
               or find_one(img, self.t.get("btn_end_battle"), self.thr()))
        self.d.tap(*(hit or self.c.p("end_battle")), wait=1.2)
        name, img = self.screen()
        if name not in ("home", "results", "multiplayer"):
            self.tap_tpl("btn_okay", "end_battle_confirm", img, wait=2)

    # -- the cycle -----------------------------------------------------------------
    def go_home(self) -> None:
        for _ in range(8):
            name, img = self.screen()
            if name == "home":
                return
            if name == "results":
                self.tap_tpl("btn_return_home", "return_home", img, wait=2)
            elif name in ("scout", "battle"):
                self.end_battle(img)
            elif name == "builder":
                self.d.tap(*self.c.p("builder_close"), wait=1)
            else:  # popups, train window, unknown
                self.d.tap(*self.c.p("close_window"), wait=1)
        raise RuntimeError("Could not get back to the home screen. Check coords and templates.")

    def train(self, army: config.Army) -> None:
        """Quick Train, for game versions that still queue troops.

        Current versions refill your army instantly, so this is off unless
        battle.quick_train is true.
        """
        if not self.cfg["battle"].get("quick_train", False):
            return
        self.emit("status", f"Training: {army.name}")
        self.d.tap(*self.c.p("army_button"), wait=1)
        self.d.tap(*self.c.p("quick_train_tab"), wait=0.8)
        self.d.tap(*self.c.quick_train(army.quick_train_slot), wait=0.8)
        self.d.tap(*self.c.p("close_window"), wait=0.8)
        self.wait(self.cfg["battle"].get("train_wait", 0))

    def walls(self) -> None:
        s = self.settings()
        if not s["walls"].get("enabled"):
            return
        self.emit("status", "Checking walls")
        n = WallUpgrader(self.d, self.c, self.t, s).run(on_upgrade=self.tracker.record_wall,
                                                      stop=self.stop)
        if n:
            self.emit("log", f"Upgraded {n} wall(s)")
        self.go_home()

    def find_target(self, army: config.Army):
        """Open matchmaking and press Next until a base passes `evaluate`."""
        s = self.settings()["scouting"]
        self.emit("status", "Searching for a base")
        self.tap_tpl("btn_attack", "attack_button", wait=1.5)
        self.tap_tpl("btn_find_match", "find_match", wait=1.5)
        img = self.wait_for("scout", timeout=3)
        if img is None:  # current versions show My Army first: press its "Attack!"
            self.d.tap(*self.c.p("attack_confirm"), wait=1.5)
            img = self.wait_for("scout", timeout=20)
        if img is None:
            raise RuntimeError("Scouting screen never appeared")

        for skip in range(int(s.get("max_skips", 60)) + 1):
            self.wait(1.5)  # let clouds clear and numbers settle
            img = self.d.screenshot()
            base = read_base(img, self.c, self.t, self.thr(),
                             self.cfg["connection"].get("tesseract_cmd"))
            v = evaluate(base, army, s)
            label = f"{base.gold:,}g {base.elixir:,}e {base.dark:,}d"
            if v.attack:
                self.emit("log", f"Attack: {label} ({v.reason})")
                return base
            if skip == int(s.get("max_skips", 60)):
                self.emit("log", f"Max skips reached, attacking: {label}")
                return base
            self.emit("status", f"Skipped {skip + 1}: {v.reason}")
            self.tap_tpl("btn_next", "next_base", img, wait=1.0)
        return None

    def fight(self, army: config.Army, base) -> None:
        b = self.settings()["battle"]
        targets = [(x, y) for x, y, _ in base.full_collectors]
        steps = attack.plan_attack(army, self.c, targets)
        self.emit("status", f"Attacking ({army.strategy})")
        attack.execute(self.d, self.c, steps, self.stop)

        # Wait for the battle to end on its own, else end it after wait_after_deploy.
        end = time.monotonic() + b.get("wait_after_deploy", 60)
        while time.monotonic() < end:
            if self.screen()[0] == "results":
                break
            self.wait(2)
        else:
            self.end_battle()

        img = self.wait_for("results", timeout=b.get("max_seconds", 150))
        if img is None:
            raise RuntimeError("Results screen never appeared")
        self.wait(1.0)  # numbers count up; read once they've settled
        img = self.d.screenshot()
        won = Loot(self.number(img, "result_gold"), self.number(img, "result_elixir"),
                   self.number(img, "result_dark"))
        self.tracker.record_attack(won, Loot(0, army.cost_elixir, army.cost_dark))
        self.emit("log", f"Won {won.gold:,}g {won.elixir:,}e {won.dark:,}d")
        self.tap_tpl("btn_return_home", "return_home", img, wait=2)

    def cycle(self) -> None:
        self.go_home()
        army = config.active_army(self.settings())
        self.train(army)
        self.walls()
        base = self.find_target(army)
        if base is not None:
            self.fight(army, base)
