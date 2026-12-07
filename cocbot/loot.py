"""Loot tracking: totals, per-hour rates and the stats the dashboards show."""
from __future__ import annotations

import csv
import json
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path

PHASES = ("searching", "attacking", "walls", "other")
LIFETIME_KEYS = ("attacks", "walls", "gold", "elixir", "dark", "wall_gold", "wall_elixir",
                 "hours", "skipped", "bb_attacks", "bb_gold", "bb_trophies", "bb_hours", "cart_elixir")
MODES = ("home", "builder")


@dataclass
class Loot:
    gold: int = 0
    elixir: int = 0
    dark: int = 0

    def __add__(self, o: "Loot") -> "Loot":
        return Loot(self.gold + o.gold, self.elixir + o.elixir, self.dark + o.dark)

    def __sub__(self, o: "Loot") -> "Loot":
        return Loot(self.gold - o.gold, self.elixir - o.elixir, self.dark - o.dark)


class LootTracker:
    """Counts loot won from attacks and what walls spent.

    Time only counts while the bot is running, so pausing doesn't drag the
    per-hour rate down.
    """

    def __init__(self, log_path: Path | None = None, clock=time.monotonic,
                 lifetime_path: Path | None = None, wall_clock=time.time):
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock = threading.Lock()
        self.won = Loot()
        self.spent_walls = Loot()
        self.attacks = 0
        self.walls_upgraded = 0
        self.walls_gold = 0      # walls paid with gold / with elixir this session
        self.walls_elixir = 0
        self._running_since: float | None = None
        self._elapsed = 0.0
        self.log_path = log_path
        # per-attack history, newest last: time, side, available, won, star, seconds, skips
        self.history: list[dict] = []
        # cumulative loot after each attack, for the chart: (hours into the session, Loot)
        self.timeline: list[tuple[float, Loot]] = []
        self.searches = 0
        self.skipped = 0
        self.search_seconds = 0.0
        self.phase_seconds = dict.fromkeys(PHASES, 0.0)
        self._phase, self._phase_since = "other", None
        # Builder base loot is its own currency, so it gets its own totals and its own
        # time: the per-hour rates only count time spent in that mode.
        self.bb_won = Loot()
        self.bb_attacks = 0
        self.bb_walls = 0              # builder base walls upgraded
        self.bb_walls_spent = Loot()   # builder base gold/elixir they took
        self.bb_trophies = 0
        self.cart_collected = 0   # Elixir Cart collections this session
        self.cart_elixir = 0      # village elixir they brought in (when the amount was read)
        self.mode_seconds = dict.fromkeys(MODES, 0.0)
        self._mode, self._mode_since = "home", None
        self.upgrades: list[dict] = []       # building/hero/lab upgrades started, oldest first
        self.spent_upgrades = Loot()
        self.walls_seen: int | None = None   # walls left at the last count the game showed
        self.wall_price: int | None = None   # price of the last Wall row read
        self.feed: deque = deque(maxlen=200)  # (time, text, level) log lines for the dashboards
        self.status = "Stopped"
        self.lifetime_path = lifetime_path
        self._lifetime_base = self._load_lifetime()
        self._lifetime_saved_hours = 0.0

    # -- timing -------------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._running_since is None:
                self._running_since = self._clock()
                self._phase_since = self._running_since
                self._mode_since = self._running_since

    def pause(self) -> None:
        with self._lock:
            if self._running_since is not None:
                now = self._clock()
                self._elapsed += now - self._running_since
                self._running_since = None
                self._close_phase(now)
                self._phase_since = None
                self._close_mode(now)
                self._mode_since = None
        self.save_lifetime()

    def phase(self, name: str) -> None:
        """What the bot is busy with now (searching, attacking, walls or other), for the
        time breakdown. Only counts while running."""
        with self._lock:
            now = self._clock()
            if self._phase_since is not None:
                self._close_phase(now)
                self._phase_since = now
            self._phase = name if name in PHASES else "other"

    def set_mode(self, name: str) -> None:
        """Which base the bot is farming (home or builder), for the per-hour rates."""
        with self._lock:
            now = self._clock()
            if self._mode_since is not None:
                self._close_mode(now)
                self._mode_since = now
            self._mode = name if name in MODES else "home"

    def _close_mode(self, now: float) -> None:
        if self._mode_since is not None:
            self.mode_seconds[self._mode] += now - self._mode_since

    def _mode_hours(self, name: str) -> float:
        secs = self.mode_seconds[name]
        if self._mode_since is not None and self._mode == name:
            secs += self._clock() - self._mode_since
        return secs / 3600

    def _close_phase(self, now: float) -> None:
        if self._phase_since is not None:
            self.phase_seconds[self._phase] += now - self._phase_since

    def hours(self) -> float:
        with self._lock:
            return self._hours_locked()

    def _hours_locked(self) -> float:
        extra = self._clock() - self._running_since if self._running_since is not None else 0.0
        return (self._elapsed + extra) / 3600

    # -- events -------------------------------------------------------------
    def record_attack(self, won: Loot, available: Loot | None = None, side: str = "",
                      star: bool | None = None, seconds: float | None = None,
                      skips: int | None = None) -> None:
        with self._lock:
            self.won += won
            self.attacks += 1
            self.history.append({
                "time": time.strftime("%H:%M", time.localtime(self._wall_clock())),
                "side": side, "available": asdict(available) if available else None,
                "won": asdict(won), "star": star, "base": "home",
                "seconds": round(seconds) if seconds is not None else None, "skips": skips})
            self.history = self.history[-200:]
            self.timeline.append((self._hours_locked(), self.won))
        self._log("attack", won, Loot())
        self.save_lifetime()

    def record_builder_attack(self, won: Loot, side: str = "", seconds: float | None = None,
                              stage2: bool | None = None, trophies: int = 0) -> None:
        """A builder base battle: its gold counts apart from the village's."""
        with self._lock:
            self.bb_won += won
            self.bb_attacks += 1
            self.bb_trophies += trophies
            self.history.append({
                "time": time.strftime("%H:%M", time.localtime(self._wall_clock())),
                "side": "BB " + side, "available": None,
                "won": asdict(won), "star": None, "base": "builder", "stage2": stage2,
                "trophies": trophies,
                "seconds": round(seconds) if seconds is not None else None, "skips": None})
            self.history = self.history[-200:]
        self._log("builder_attack", won, Loot())
        self.save_lifetime()

    def record_cart(self, elixir: int = 0) -> None:
        with self._lock:
            self.cart_collected += 1
            self.cart_elixir += elixir
        self._log("elixir_cart", Loot(0, elixir, 0), Loot())
        self.save_lifetime()

    def builder_per_hour(self) -> Loot:
        with self._lock:
            h, n, cart = self._mode_hours("builder"), self.bb_won, self.cart_elixir
        if h <= 0:
            return Loot()
        return Loot(round(n.gold / h), round(cart / h), 0)   # elixir: the Elixir Cart

    def record_wall(self, cost: Loot) -> None:
        with self._lock:
            self.spent_walls += cost
            self.walls_upgraded += 1
            if cost.elixir > cost.gold:
                self.walls_elixir += 1
            else:
                self.walls_gold += 1
            if self.walls_seen:
                self.walls_seen -= 1
        self._log("wall", Loot(), cost)
        self.save_lifetime()

    def record_upgrade(self, name: str, cost: Loot) -> None:
        """A building, hero or lab upgrade the bot started."""
        with self._lock:
            self.upgrades.append({"time": time.strftime("%H:%M"), "name": name,
                                  "cost": asdict(cost)})
            self.spent_upgrades += cost
        self._log("upgrade", Loot(), cost)

    def record_bb_wall(self, cost: Loot) -> None:
        """A builder base wall (paid with builder base loot: kept apart from the village's)."""
        with self._lock:
            self.bb_walls += 1
            self.bb_walls_spent += cost

    def record_search(self, skipped: int, seconds: float) -> None:
        with self._lock:
            self.searches += 1
            self.skipped += skipped
            self.search_seconds += seconds

    def record_walls_seen(self, count: int | None, price: int | None) -> None:
        """What the builder menu showed: walls left on the Wall row(s), and their price."""
        with self._lock:
            if count:
                self.walls_seen = count
            if price:
                self.wall_price = price

    def note(self, when: str, text: str, level: str = "info") -> None:
        with self._lock:
            self.feed.append((when, text, level))

    def set_status(self, text: str) -> None:
        with self._lock:
            self.status = text

    # -- read ---------------------------------------------------------------
    def total(self) -> Loot:
        """Loot won from attacks (wall spending is an investment, not a loss)."""
        with self._lock:
            return self.won

    def per_hour(self) -> Loot:
        """Village loot per hour of village time (builder base time is left out)."""
        with self._lock:
            h = self._hours_locked() - self._mode_hours("builder")
        n = self.total()
        if h <= 0:
            return Loot()
        return Loot(round(n.gold / h), round(n.elixir / h), round(n.dark / h))

    def _log(self, kind: str, won: Loot, cost: Loot) -> None:
        if not self.log_path:
            return
        new = not self.log_path.exists()
        with open(self.log_path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "event", "gold", "elixir", "dark",
                            "wall_gold", "wall_elixir", "wall_dark"])
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), kind, won.gold, won.elixir,
                        won.dark, cost.gold, cost.elixir, cost.dark])

    # -- lifetime totals (kept across runs in stats_lifetime.json) ------------------
    def _load_lifetime(self) -> dict:
        base = dict.fromkeys(LIFETIME_KEYS, 0)
        base["since"] = time.strftime("%Y-%m-%d", time.localtime(self._wall_clock()))
        if self.lifetime_path and self.lifetime_path.exists():
            try:
                saved = json.loads(self.lifetime_path.read_text(encoding="utf-8"))
                base.update({k: saved[k] for k in list(LIFETIME_KEYS) + ["since"] if k in saved})
            except (OSError, ValueError):
                pass  # a broken file starts the totals over rather than stopping the bot
        return base

    def lifetime(self) -> dict:
        """Totals from every run so far, this one included."""
        with self._lock:
            b = self._lifetime_base
            out = dict(b)
            out.update(attacks=b["attacks"] + self.attacks, walls=b["walls"] + self.walls_upgraded,
                       gold=b["gold"] + self.won.gold, elixir=b["elixir"] + self.won.elixir,
                       dark=b["dark"] + self.won.dark,
                       wall_gold=b["wall_gold"] + self.spent_walls.gold,
                       wall_elixir=b["wall_elixir"] + self.spent_walls.elixir,
                       hours=round(b["hours"] + self._hours_locked(), 3),
                       skipped=b["skipped"] + self.skipped,
                       bb_attacks=b["bb_attacks"] + self.bb_attacks,
                       bb_gold=b["bb_gold"] + self.bb_won.gold,
                       bb_trophies=b["bb_trophies"] + self.bb_trophies,
                       cart_elixir=b["cart_elixir"] + self.cart_elixir,
                       bb_hours=round(b["bb_hours"] + self._mode_hours("builder"), 3))
            return out

    def save_lifetime(self) -> None:
        if not self.lifetime_path:
            return
        try:
            self.lifetime_path.write_text(json.dumps(self.lifetime(), indent=1), encoding="utf-8")
        except OSError:
            pass

    # -- everything at once, for the dashboards --------------------------------------
    def snapshot(self) -> dict:
        ph, total, hours = self.per_hour(), self.total(), self.hours()
        life = self.lifetime()
        bb_ph = self.builder_per_hour()
        with self._lock:
            phases = dict(self.phase_seconds)
            if self._phase_since is not None:
                phases[self._phase] += self._clock() - self._phase_since
            walls_per_hour = self.walls_upgraded / hours if hours > 0.01 else 0.0
            finish = (self.walls_seen / walls_per_hour
                      if self.walls_seen and walls_per_hour > 0 else None)
            return {
                "status": self.status,
                "hours": hours,
                "per_hour": asdict(ph), "won": asdict(total),
                "attacks": self.attacks,
                "history": list(self.history[-50:]),
                "timeline": [(round(h, 4), asdict(l)) for h, l in self.timeline],
                "walls": {"done": self.walls_upgraded, "gold": self.walls_gold,
                          "elixir": self.walls_elixir, "spent": asdict(self.spent_walls),
                          "left": self.walls_seen, "price": self.wall_price,
                          "per_hour": walls_per_hour, "finish_hours": finish},
                "search": {"searches": self.searches, "skipped": self.skipped,
                           "avg_seconds": (self.search_seconds / self.searches
                                           if self.searches else None),
                           "avg_skips": self.skipped / self.searches if self.searches else None},
                "phases": phases,
                "mode": self._mode,
                # elixir = what the Elixir Cart brought in (battles pay gold only)
                "builder": {"attacks": self.bb_attacks,
                            "won": asdict(Loot(self.bb_won.gold, self.cart_elixir, 0)),
                            "trophies": self.bb_trophies, "carts": self.cart_collected,
                            "cart_elixir": self.cart_elixir,
                            "walls": self.bb_walls,
                            "walls_spent": asdict(self.bb_walls_spent),
                            "per_hour": asdict(bb_ph),
                            "hours": self._mode_hours("builder")},
                "upgrades": {"done": len(self.upgrades), "recent": list(self.upgrades[-8:]),
                             "spent": asdict(self.spent_upgrades)},
                "lifetime": life,
                "log": list(self.feed)[-60:],
            }
