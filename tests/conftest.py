"""Shared test setup: a virtual clock, so no test waits on real time.

The bot and the simulator both read time.monotonic() for their timeouts, battle
lengths, stall checks and late cards, while the tests turn Bot.wait into a no-op.
On the real clock every `while time.monotonic() < end` loop then spins, rendering
and template-matching frames until real seconds pass: that was most of the
suite's run time, and why tests that race the sim's real-time battle were flaky
on a busy PC.

Here the bot's and the sim's `time` is a VirtualTime: monotonic() reads a clock
that moves only when the code sleeps or waits (by that long) or grabs a frame
(FRAME seconds, about what a real capture + match takes). The same steps happen
in the same order as on the real clock, just without the waiting, and every run
of a test sees the same timings.

Template matching is the other cost: each cv2.matchTemplate on a full frame takes
tens of ms, and the sim draws the same few screens again and again (every poll of
the village, in every test). find_all is pure, so its answers are remembered per
(frame pixels, template pixels, threshold, min_dist) for the whole run.
"""
import hashlib
import sys
import time as _real_time
from collections import OrderedDict
from pathlib import Path

import numpy as np

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cocbot import attack, bot, builder, sim, vision, walls  # noqa: E402

FRAME = 0.1    # virtual seconds a screenshot takes
TAP = 0.01     # ... and a tap
TICK = 1e-4    # every clock read moves it a hair, so no polling loop can stand still


class VirtualTime:
    """Stands in for the `time` module: monotonic() and sleep() are virtual, the rest real."""

    def __init__(self, start: float = 1000.0):
        self.now = start

    def monotonic(self) -> float:
        self.now += TICK
        return self.now

    def sleep(self, seconds: float) -> None:
        self.advance(seconds)

    def advance(self, seconds: float | None) -> None:
        if seconds and seconds > 0:
            self.now += seconds

    def __getattr__(self, name):          # strftime, time, perf_counter, ...
        return getattr(_real_time, name)


class _Timed:
    """A device whose screenshots and taps move the virtual clock on."""

    def __init__(self, device, vt: VirtualTime):
        self._d, self._vt = device, vt

    def __getattr__(self, name):
        return getattr(self._d, name)

    def screenshot(self):
        self._vt.advance(FRAME)
        return self._d.screenshot()

    def tap(self, x, y, *a, **k):
        self._vt.advance(TAP)
        return self._d.tap(x, y, *a, **k)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The virtual clock every test runs on; `clock.advance(s)` moves it on by hand."""
    vt = VirtualTime()
    for mod in (attack, bot, builder, sim, walls):
        monkeypatch.setattr(mod, "time", vt)

    # Every frame and tap the bot takes moves the clock on, whatever the device (the
    # sim or a test's own fake screens), so its polling loops always reach their end.
    tap = bot.GuardedDevice.tap

    def screenshot(self):
        vt.advance(FRAME)
        return self._d.screenshot()

    def guarded_tap(self, x, y, wait=None, allow=False):
        vt.advance(TAP)
        return tap(self, x, y, wait=wait, allow=allow)

    monkeypatch.setattr(bot.GuardedDevice, "screenshot", screenshot, raising=False)
    monkeypatch.setattr(bot.GuardedDevice, "tap", guarded_tap)

    # Tests also hand WallUpgrader a bare device: time its frames and taps the same way.
    init = walls.WallUpgrader.__init__

    def walls_init(self, device, *a, **k):
        init(self, device, *a, **k)
        if not isinstance(device, bot.GuardedDevice):
            self.d = _Timed(device, vt)

    monkeypatch.setattr(walls.WallUpgrader, "__init__", walls_init)

    def wait(self, seconds):             # Bot.wait takes no time, as the tests always had it
        if self.stop.is_set():          # (the sim's battle lengths assume that); Stop still works
            raise bot.BotStopped

    monkeypatch.setattr(bot.Bot, "wait", wait)
    return vt


_MATCHES: "OrderedDict[tuple, list]" = OrderedDict()
_MATCHES_MAX = 50_000
_real_find_all = vision.find_all


def _digest(img) -> tuple:
    a = np.ascontiguousarray(img)
    return a.shape, a.dtype.str, hashlib.sha1(a.data).digest()


def _cached_find_all(screen, templates, threshold=0.8, min_dist=20):
    key = (_digest(screen), tuple(_digest(t) for t in templates), threshold, min_dist)
    hit = _MATCHES.get(key)
    if hit is None:
        hit = _real_find_all(screen, templates, threshold, min_dist)
        _MATCHES[key] = hit
        if len(_MATCHES) > _MATCHES_MAX:
            _MATCHES.popitem(last=False)
    else:
        _MATCHES.move_to_end(key)
    return list(hit)


@pytest.fixture(autouse=True)
def cached_matching(monkeypatch):
    """find_all (and so find_one) remember their answers for frames seen before."""
    for mod in (vision, bot, walls):
        monkeypatch.setattr(mod, "find_all", _cached_find_all)
