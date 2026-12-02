"""Thin wrapper around the ADB command line for talking to BlueStacks 5.

BlueStacks 5 ships its own ADB (HD-Adb.exe in the install folder). Any
platform-tools adb.exe works too. Enable ADB in BlueStacks:
Settings > Advanced > Android Debug Bridge, then note the port it shows
(usually 127.0.0.1:5555).

All input uses plain, fixed timing. There is deliberately no randomisation.
"""
from __future__ import annotations

import subprocess
import time

import cv2
import numpy as np


class AdbError(RuntimeError):
    pass


class Device:
    def __init__(self, adb_path: str = "adb", serial: str = "127.0.0.1:5555",
                 action_delay: float = 0.4):
        self.adb_path = adb_path
        self.serial = serial
        self.action_delay = action_delay

    # -- low level -----------------------------------------------------
    def _run(self, *args: str, binary: bool = False, timeout: float = 15) -> bytes | str:
        cmd = [self.adb_path, "-s", self.serial, *args]
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
        except FileNotFoundError as e:
            raise AdbError(f"adb not found at '{self.adb_path}'. Set adb_path in config.yaml.") from e
        except subprocess.TimeoutExpired as e:
            raise AdbError(f"adb timed out: {' '.join(args)}") from e
        if out.returncode != 0:
            raise AdbError(out.stderr.decode(errors="replace").strip() or f"adb failed: {args}")
        return out.stdout if binary else out.stdout.decode(errors="replace")

    def connect(self) -> None:
        try:
            res = subprocess.run([self.adb_path, "connect", self.serial],
                                 capture_output=True, timeout=10, check=False)
        except FileNotFoundError as e:
            raise AdbError(f"adb not found at '{self.adb_path}'. Set adb_path in config.yaml.") from e
        text = (res.stdout + res.stderr).decode(errors="replace")
        if "connected" not in text:
            raise AdbError(f"Could not connect to {self.serial}: {text.strip()}")

    def resolution(self) -> tuple[int, int]:
        out = self._run("shell", "wm", "size")
        # "Physical size: 1600x900" (an "Override size" line may follow; prefer it)
        lines = [l for l in out.splitlines() if "size" in l]
        w, h = lines[-1].split(":")[1].strip().split("x")
        return int(w), int(h)

    # -- screen ----------------------------------------------------------
    def screenshot(self) -> np.ndarray:
        """Return the current screen as a BGR numpy array."""
        png = self._run("exec-out", "screencap", "-p", binary=True)
        img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise AdbError("Screenshot could not be decoded")
        return img

    # -- input -------------------------------------------------------------
    def tap(self, x: int, y: int, wait: float | None = None) -> None:
        self._run("shell", "input", "tap", str(int(x)), str(int(y)))
        time.sleep(self.action_delay if wait is None else wait)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 400,
              wait: float | None = None) -> None:
        self._run("shell", "input", "swipe", str(int(x1)), str(int(y1)),
                  str(int(x2)), str(int(y2)), str(ms))
        time.sleep(self.action_delay if wait is None else wait)

    def tap_many(self, x: int, y: int, count: int, gap: float = 0.08) -> None:
        """Tap the same spot `count` times with a fixed gap (troop deployment)."""
        for _ in range(count):
            self._run("shell", "input", "tap", str(int(x)), str(int(y)))
            time.sleep(gap)
