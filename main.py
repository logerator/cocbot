"""cocbot entry point.

  python main.py              dashboard, driving the game in Google Play Games
  python main.py --sim        dashboard, connected to the built-in simulator
  python main.py --sim --builder   the simulator, started on the builder base
  python main.py --capture    save one screenshot of the game window to screenshots/
  python main.py --sim --headless 5   run 5 cycles without a window, print stats
"""
from __future__ import annotations

import argparse
import logging
import queue
import threading
import time
from pathlib import Path

from cocbot import config
from cocbot.loot import LootTracker
from cocbot.vision import Templates

ROOT = Path(__file__).resolve().parent


def build(args):
    cfg = config.load()
    if args.sim:
        from cocbot.sim import SimDevice, make_templates
        device = SimDevice(seed=args.seed, start="builder" if args.builder else "home")
        tpl_dir = make_templates(ROOT / "sim_templates")
        # the sim's battles last seconds, not minutes
        cfg["battle"].update(wait_after_deploy=6, max_seconds=20, train_wait=0)
        cfg["_no_save"] = True
        log_path = lifetime_path = None
    else:
        device = window_device(cfg)
        # Measure the game picture fresh on every start (what --capture --remeasure does),
        # instead of falling back to the border saved last time.
        device.connect(remeasure=True)
        tpl_dir = ROOT / "templates"
        log_path = ROOT / "loot_log.csv"
        lifetime_path = ROOT / "stats_lifetime.json"   # lifetime totals, kept across runs
    w, _ = device.resolution()
    templates = Templates(tpl_dir, scale=w / 1600)
    tracker = LootTracker(log_path, lifetime_path=lifetime_path)
    events: queue.Queue = queue.Queue()
    lock = threading.Lock()
    from cocbot.bot import Bot
    bot = Bot(device, cfg, templates, tracker, events, lock)
    return cfg, lock, events, tracker, bot


def window_device(cfg: dict):
    from cocbot.window import WindowDevice
    c = cfg["connection"]
    size = c.get("game_size", c.get("client_size"))
    insets = c.get("game_insets")
    return WindowDevice(c.get("window_title", "Clash of Clans"), float(c.get("action_delay", 0.4)),
                        tuple(size) if size else None, tuple(insets) if insets else None,
                        cache_path=ROOT / "window_insets.json",
                        resize=bool(c.get("resize_window", False)))


def capture(remeasure: bool = False) -> None:
    import cv2
    d = window_device(config.load())
    d.connect(remeasure=remeasure)
    out = ROOT / "screenshots"
    out.mkdir(exist_ok=True)
    path = out / f"screen_{time.strftime('%Y%m%d_%H%M%S')}.png"
    cv2.imwrite(str(path), d.screenshot())
    w, h = d.resolution()
    aw, ah = d.actual_size()
    l, t, r, b = d.insets
    from cocbot.winmath import aspect_name
    print(f"Saved {path} ({w}x{h}; game picture on screen is {aw}x{ah}, "
          f"{aspect_name(aw, ah)}; cut off Play Games chrome: left {l}, top {t}, right {r}, "
          f"bottom {b} px)")
    if aspect_name(aw, ah) != "16:9":
        print("The game picture isn't 16:9, so the bot won't work: see the error above.")


def headless(bot, tracker, events, cycles: int) -> None:
    from cocbot.bot import BotStopped
    tracker.start()
    try:
        for _ in range(cycles):
            bot.cycle()
            while not events.empty():
                ev = events.get()
                if ev["type"] == "log":
                    print(ev["time"], ev["text"])
    except BotStopped:
        pass
    tracker.pause()
    ph, won = tracker.per_hour(), tracker.total()
    print(f"\n{tracker.attacks} attacks, {tracker.walls_upgraded} walls upgraded")
    print(f"loot won: {won.gold:,} gold, {won.elixir:,} elixir, {won.dark:,} dark")
    print(f"per hour: {ph.gold:,} gold, {ph.elixir:,} elixir, {ph.dark:,} dark")
    if tracker.bb_attacks:
        bb = tracker.builder_per_hour()
        print(f"builder base: {tracker.bb_attacks} attacks, {tracker.bb_won.gold:,} gold, "
              f"{tracker.bb_trophies} trophies ({bb.gold:,} gold per hour)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--sim", action="store_true", help="use the built-in simulator")
    ap.add_argument("--builder", action="store_true",
                    help="with --sim: start the simulator on the builder base")
    ap.add_argument("--seed", type=int, default=None, help="simulator random seed")
    ap.add_argument("--capture", action="store_true", help="save a screenshot of the game window")
    ap.add_argument("--remeasure", action="store_true",
                    help="with --capture: measure the Play Games title bar/sidebar again")
    ap.add_argument("--headless", type=int, metavar="N", help="run N cycles without a window")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not args.capture:
        # Everything the bot does (every tap, every screen it saw, every dashboard line)
        # also goes to cocbot.log, so a stuck run can be traced afterwards.
        from logging.handlers import RotatingFileHandler
        fh = RotatingFileHandler(ROOT / "cocbot.log", maxBytes=2_000_000, backupCount=1,
                                 encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s "
                                          "%(name)s: %(message)s"))
        clog = logging.getLogger("cocbot")
        clog.setLevel(logging.DEBUG)
        clog.addHandler(fh)
    if args.capture:
        return capture(args.remeasure)
    cfg, lock, events, tracker, bot = build(args)
    if args.headless:
        return headless(bot, tracker, events, args.headless)
    phone_url = None
    remote: queue.Queue = queue.Queue()  # Start/Stop presses from the phone page
    port = int(cfg.get("dashboard", {}).get("phone_port", 8765) or 0)
    if port:  # 0 turns the phone page off
        from cocbot import web
        controls = cfg.get("dashboard", {}).get("phone_controls", True)
        if web.serve(bot.snapshot, port, control=remote.put if controls else None):
            ip, how = web.phone_address()
            phone_url = f"http://{ip}:{port}"
            print(f"Phone view: {phone_url} ({how})")
            others = [a for a in web.addresses() if a != ip]
            if others:
                print("Other addresses of this PC: " + ", ".join(others))
    from cocbot.dashboard import Dashboard
    Dashboard(bot, cfg, lock, events, tracker,
              title="cocbot (simulator)" if args.sim else "cocbot", phone_url=phone_url,
              remote=remote).run()


if __name__ == "__main__":
    main()
