"""Scheduled stop: stop at a set clock time.

Settings (config.yaml, `schedule:`; the dashboard edits it):
  stop_at: "23:30"    # stop at this local time (24 h clock). "" = never

Pure logic with clocks passed in, so the tests can move time freely.
"""
from __future__ import annotations

import datetime as dt

DEFAULTS = {"stop_at": ""}
# Settings that were taken out: an older config.yaml may still have them, so they're dropped
# on load.
REMOVED = ("farm_minutes", "rest_minutes", "rest_when_full", "full_rest_minutes")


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
    """The stop time, fixed at Start. `now` is time.monotonic(), `wall` a datetime."""

    def __init__(self, settings: dict, now: float, wall: dt.datetime):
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
        """("stop" | "farm", seconds until the stop time or None)."""
        self.update_stop(settings, wall)
        to_stop = (self.stop_at - wall).total_seconds() if self.stop_at else None
        if to_stop is not None and to_stop <= 0:
            return "stop", 0.0
        return "farm", to_stop
