"""Loot tracking: totals and per-hour rates for the dashboard."""
from __future__ import annotations

import csv
import threading
import time
from dataclasses import dataclass
from pathlib import Path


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
    """Counts loot won from attacks minus what the army cost and walls spent.

    Time only counts while the bot is running, so pausing doesn't drag the
    per-hour rate down.
    """

    def __init__(self, log_path: Path | None = None, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self.won = Loot()
        self.spent_troops = Loot()
        self.spent_walls = Loot()
        self.attacks = 0
        self.walls_upgraded = 0
        self._running_since: float | None = None
        self._elapsed = 0.0
        self.log_path = log_path

    # -- timing -------------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._running_since is None:
                self._running_since = self._clock()

    def pause(self) -> None:
        with self._lock:
            if self._running_since is not None:
                self._elapsed += self._clock() - self._running_since
                self._running_since = None

    def hours(self) -> float:
        with self._lock:
            extra = self._clock() - self._running_since if self._running_since is not None else 0.0
            return (self._elapsed + extra) / 3600

    # -- events -------------------------------------------------------------
    def record_attack(self, won: Loot, army_cost: Loot) -> None:
        with self._lock:
            self.won += won
            self.spent_troops += army_cost
            self.attacks += 1
        self._log("attack", won, army_cost)

    def record_wall(self, cost: Loot) -> None:
        with self._lock:
            self.spent_walls += cost
            self.walls_upgraded += 1
        self._log("wall", Loot(), cost)

    # -- read ---------------------------------------------------------------
    def net(self) -> Loot:
        """Loot won minus army cost (wall spending is an investment, not a loss)."""
        with self._lock:
            return self.won - self.spent_troops

    def per_hour(self) -> Loot:
        h = self.hours()
        n = self.net()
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
                            "cost_gold", "cost_elixir", "cost_dark"])
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), kind, won.gold, won.elixir,
                        won.dark, cost.gold, cost.elixir, cost.dark])
