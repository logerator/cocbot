"""Scheduled runs: farm for a while, rest for a while, and stop at a set clock time.

Settings (config.yaml, `schedule:`; the dashboard edits them):
  farm_minutes: 120   # farm this long, then rest. 0 = no rests
  rest_minutes: 30    # rest this long (the game is left on the home screen)
  stop_at: "23:30"    # stop at this local time (24 h clock). "" = never
  rest_when_full: true    # rest while the gold and elixir storages are full
  full_rest_minutes: 180  # how long each of those rests is

Pure logic with clocks passed in, so the tests can move time freely.
"""
from __future__ import annotations

import datetime as dt

DEFAULTS = {"farm_minutes": 0, "rest_minutes": 30, "stop_at": "", "rest_when_full": True,
            "full_rest_minutes": 180}


def parse_clock(text) -> tuple[int, int] | None:
    """'23:30' -> (23, 30); '' or None -> None. Raises ValueError on anything else."""
    text = str(text or "").strip()
    if not text:
        return None
    try:
        h, m = text.replace(".", ":").split(":")
        h, m = int(h), int(m)
    except ValueError:
        raise ValueError(f"Stop at '{text}': use a 24 hour time like 23:30") from None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"Stop at '{text}': use a 24 hour time like 23:30")
    return h, m


def next_clock(after: dt.datetime, hm: tuple[int, int]) -> dt.datetime:
    """The first time it is hm o'clock after `after` (today, else tomorrow)."""
    t = after.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    return t if t > after else t + dt.timedelta(days=1)


class Schedule:
    """Tracks farm/rest blocks from Start. `now` is time.monotonic(), `wall` a datetime."""

    def __init__(self, settings: dict, now: float, wall: dt.datetime):
        self.phase = "farm"
        self.since = now
        hm = parse_clock((settings or {}).get("stop_at"))
        # fixed at Start: a Start at 23:45 with stop_at 23:30 runs until tomorrow 23:30
        self.stop_at = next_clock(wall, hm) if hm else None
        self._stop_text = (settings or {}).get("stop_at")

    def update_stop(self, settings: dict, wall: dt.datetime) -> None:
        """Pick up a changed stop_at from the dashboard mid-run."""
        text = (settings or {}).get("stop_at")
        if text != self._stop_text:
            self._stop_text = text
            try:
                hm = parse_clock(text)
            except ValueError:
                return
            self.stop_at = next_clock(wall, hm) if hm else None

    def state(self, settings: dict, now: float, wall: dt.datetime) -> tuple[str, float | None]:
        """What to do now: ("stop" | "rest" | "farm", seconds until that changes or None).

        Only reports; begin_rest / end_rest move between phases."""
        s = {**DEFAULTS, **(settings or {})}
        self.update_stop(s, wall)
        to_stop = (self.stop_at - wall).total_seconds() if self.stop_at else None
        if to_stop is not None and to_stop <= 0:
            return "stop", 0.0
        farm, rest = float(s["farm_minutes"] or 0) * 60, float(s["rest_minutes"] or 0) * 60
        if self.phase == "rest":
            left = max(0.0, rest - (now - self.since))
            if left > 0:
                return "rest", _soonest(left, to_stop)
            return "farm", _soonest(farm or None, to_stop)
        if farm > 0 and rest > 0:
            left = farm - (now - self.since)
            if left <= 0:
                return "rest", _soonest(rest, to_stop)
            return "farm", _soonest(left, to_stop)
        return "farm", to_stop

    def begin_rest(self, now: float) -> None:
        self.phase, self.since = "rest", now

    def end_rest(self, now: float) -> None:
        self.phase, self.since = "farm", now


def _soonest(a: float | None, b: float | None) -> float | None:
    vals = [v for v in (a, b) if v is not None]
    return min(vals) if vals else None
