"""Minimal Tkinter dashboard: loot per hour, a few settings, start/stop.

Threading model: Tk must only be touched from the main thread. The bot
thread never calls Tk; it pushes events into a queue.Queue, and `_poll`
drains it every 500 ms with `after()`. Settings go the other way through the
shared cfg dict guarded by `cfg_lock`, which the bot snapshots every cycle.
"""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import ttk

from . import config

BG, PANEL, FG, MUTED, ACCENT = "#16181d", "#1f2229", "#e8e8e8", "#8a8f98", "#4caf50"
COLOURS = {"gold": "#f2c94c", "elixir": "#d16ad8", "dark": "#9b8cff"}


def short(n: float) -> str:
    n = float(n)
    for div, suf in ((1e6, "M"), (1e3, "k")):
        if abs(n) >= div:
            return f"{n / div:.1f}{suf}"
    return f"{n:.0f}"


class Dashboard:
    def __init__(self, bot, cfg: dict, cfg_lock: threading.Lock, events: queue.Queue, tracker,
                 title: str = "cocbot"):
        self.bot, self.cfg, self.lock, self.events, self.tracker = bot, cfg, cfg_lock, events, tracker
        self.root = tk.Tk()
        self.root.title(title)
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground=BG, background=PANEL, foreground=FG,
                        arrowcolor=FG, bordercolor=PANEL)
        style.map("TCombobox", fieldbackground=[("readonly", BG)], foreground=[("readonly", FG)],
                  selectbackground=[("readonly", BG)], selectforeground=[("readonly", FG)])
        self._build()
        self._poll()

    # -- layout --------------------------------------------------------------------
    def _label(self, parent, text="", size=10, colour=FG, bold=False, **kw):
        return tk.Label(parent, text=text, bg=parent["bg"], fg=colour,
                        font=("Segoe UI", size, "bold" if bold else "normal"), **kw)

    def _build(self) -> None:
        pad = {"padx": 14, "pady": 6}
        top = tk.Frame(self.root, bg=BG)
        top.pack(fill="x", **pad)
        self.status = self._label(top, "Stopped", 11, MUTED)
        self.status.pack(side="left")
        self.btn = tk.Button(top, text="Start", width=8, command=self.toggle, bg=ACCENT, fg="white",
                             relief="flat", font=("Segoe UI", 10, "bold"), activebackground=ACCENT)
        self.btn.pack(side="right")

        # per-hour rates
        rates = tk.Frame(self.root, bg=PANEL)
        rates.pack(fill="x", **pad)
        self.rate = {}
        for col, (key, name) in enumerate((("gold", "Gold / hr"), ("elixir", "Elixir / hr"),
                                           ("dark", "Dark / hr"))):
            cell = tk.Frame(rates, bg=PANEL)
            cell.grid(row=0, column=col, padx=16, pady=10, sticky="w")
            self._label(cell, name, 9, MUTED).pack(anchor="w")
            self.rate[key] = self._label(cell, "0", 20, COLOURS[key], bold=True)
            self.rate[key].pack(anchor="w")
        self.summary = self._label(self.root, "", 9, MUTED)
        self.summary.pack(anchor="w", padx=14)

        # settings
        box = tk.Frame(self.root, bg=PANEL)
        box.pack(fill="x", **pad)
        s, w = self.cfg["scouting"], self.cfg["walls"]
        self._label(box, "Army", 9, MUTED).grid(row=0, column=0, sticky="w", padx=10, pady=(10, 4))
        self.army = tk.StringVar(value=config.active_army(self.cfg).name)
        names = [a.name for a in self.cfg["_armies"]]
        cb = ttk.Combobox(box, textvariable=self.army, values=names, state="readonly", width=22)
        cb.grid(row=0, column=1, columnspan=3, sticky="w", pady=(10, 4))
        cb.bind("<<ComboboxSelected>>", lambda e: self.apply())
        self.strategy = self._label(box, "", 9, MUTED)
        self.strategy.grid(row=0, column=4, sticky="w", padx=8)

        self.vars = {}
        fields = [("Min gold", "scouting", "min_gold", s), ("Min elixir", "scouting", "min_elixir", s),
                  ("Min dark", "scouting", "min_dark", s),
                  ("Keep gold", "walls", "keep_gold", w), ("Keep elixir", "walls", "keep_elixir", w),
                  # 0 = no limit; counted from each Start
                  ("Stop after walls", "stop_after", "walls", self.cfg["stop_after"]),
                  ("Stop after min", "stop_after", "minutes", self.cfg["stop_after"])]
        for i, (label, section, key, src) in enumerate(fields):
            r, c = 1 + i // 2, (i % 2) * 2
            self._label(box, label, 9, MUTED).grid(row=r, column=c, sticky="w", padx=10, pady=3)
            v = tk.StringVar(value=str(src.get(key, 0)))
            e = tk.Entry(box, textvariable=v, width=12, bg=BG, fg=FG, insertbackground=FG,
                         relief="flat")
            e.grid(row=r, column=c + 1, sticky="w", pady=3)
            e.bind("<FocusOut>", lambda ev: self.apply())
            e.bind("<Return>", lambda ev: self.apply())
            self.vars[(section, key)] = v
        self.walls_on = tk.BooleanVar(value=bool(w.get("enabled")))
        tk.Checkbutton(box, text="Dump excess loot into walls", variable=self.walls_on,
                       command=self.apply, bg=PANEL, fg=FG, selectcolor=BG,
                       activebackground=PANEL, activeforeground=FG
                       ).grid(row=5, column=0, columnspan=2, sticky="w", padx=6, pady=(4, 10))
        self.star_on = tk.BooleanVar(value=bool(self.cfg["battle"].get("end_on_star", True)))
        tk.Checkbutton(box, text="End battle at first star", variable=self.star_on,
                       command=self.apply, bg=PANEL, fg=FG, selectcolor=BG,
                       activebackground=PANEL, activeforeground=FG
                       ).grid(row=5, column=2, columnspan=2, sticky="w", padx=6, pady=(4, 10))

        self.log = self._label(self.root, "", 9, MUTED, justify="left", anchor="w", width=60)
        self.log.pack(anchor="w", padx=14, pady=(0, 12))
        self._lines: list[str] = []
        self._show_strategy()

    # -- actions ---------------------------------------------------------------------
    def _show_strategy(self) -> None:
        a = config.active_army(self.cfg)
        self.strategy.config(text=a.strategy.replace("_", " "))

    def apply(self) -> None:
        """Copy widget values into the shared config and save it to disk."""
        with self.lock:
            self.cfg["active_army"] = self.army.get()
            for (section, key), v in self.vars.items():
                try:
                    self.cfg[section][key] = int(v.get().replace(",", "").replace(" ", ""))
                except ValueError:
                    v.set(str(self.cfg[section].get(key, 0)))
            self.cfg["walls"]["enabled"] = self.walls_on.get()
            self.cfg["battle"]["end_on_star"] = self.star_on.get()
            if not self.cfg.get("_no_save"):
                config.save(self.cfg)
        self._show_strategy()

    def toggle(self) -> None:
        if self.bot.running:
            self.bot.request_stop()
            self.status.config(text="Stopping after this step...")
            self.root.after(8000, self._report_if_hung)
        else:
            self.apply()
            self.bot.start()

    def _report_if_hung(self) -> None:
        """Stop should take effect within a step. If it hasn't, log where the bot is stuck."""
        stack = self.bot.where()
        if stack:
            import logging
            logging.getLogger("cocbot").warning("Bot didn't stop; it is stuck here:\n%s", stack)
            last = [l.strip() for l in stack.strip().splitlines() if l.strip().startswith("File")]
            self.events.put({"type": "log", "time": "--:--:--",
                             "text": "Didn't stop. Stuck at " + (last[-1][:70] if last else "?")
                                     + " (full trace in cocbot.log)"})

    def close(self) -> None:
        self.bot.request_stop()
        self.root.destroy()

    # -- refresh -------------------------------------------------------------------
    def _poll(self) -> None:
        try:
            while True:
                ev = self.events.get_nowait()
                if ev["type"] == "status":
                    self.status.config(text=ev["text"])
                else:
                    self._lines = (self._lines + [f"{ev['time']}  {ev['text']}"])[-5:]
                    self.log.config(text="\n".join(self._lines))
        except queue.Empty:
            pass
        running = self.bot.running
        self.btn.config(text="Stop" if running else "Start", bg="#c0392b" if running else ACCENT,
                        activebackground="#c0392b" if running else ACCENT)
        ph, won, t = self.tracker.per_hour(), self.tracker.total(), self.tracker
        for k in ("gold", "elixir", "dark"):
            self.rate[k].config(text=short(getattr(ph, k)))
        h = t.hours()
        self.summary.config(
            text=f"{t.attacks} attacks · {t.walls_upgraded} walls · {int(h)}h {int(h * 60) % 60:02d}m"
                 f" · won {short(won.gold)} / {short(won.elixir)} / {short(won.dark)}")
        self.root.after(500, self._poll)

    def run(self) -> None:
        self.root.mainloop()
