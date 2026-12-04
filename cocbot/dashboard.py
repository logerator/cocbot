"""Tkinter dashboard: every stat at once (no tabs), a few settings, start/stop.

Nothing here needs a click while the bot runs (moving the mouse stops it): the
newest attacks and log lines are on top, so nothing needs scrolling either.

Threading model: Tk must only be touched from the main thread. The bot
thread never calls Tk; it pushes events into a queue.Queue, and `_poll`
refreshes every second with `after()` from `bot.snapshot()` (the tracker's stats). Settings go the other way through the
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
LEVEL_COLOURS = {"info": FG, "good": "#5fd38d", "warn": "#f0a35e", "error": "#ff6b6b"}
PHASE_COLOURS = {"searching": "#5b9cf0", "attacking": "#f0a35e", "walls": "#5fd38d",
                 "other": "#555b66"}


def dur(seconds) -> str:
    """1h 05m / 4m 12s / 9s"""
    if seconds is None:
        return "-"
    s = int(round(seconds))
    h, m, x = s // 3600, s % 3600 // 60, s % 60
    return f"{h}h {m:02d}m" if h else f"{m}m {x:02d}s" if m else f"{x}s"


def short(n: float) -> str:
    """1.7M / 372k / 4.2k / 950"""
    n = float(n)
    if abs(n) >= 1e6:
        return f"{n / 1e6:.2f}M" if abs(n) < 1e7 else f"{n / 1e6:.1f}M"
    if abs(n) >= 1e4:
        return f"{n / 1e3:.0f}k"
    if abs(n) >= 1e3:
        return f"{n / 1e3:.1f}k"
    return f"{n:.0f}"


class Dashboard:
    def __init__(self, bot, cfg: dict, cfg_lock: threading.Lock, events: queue.Queue, tracker,
                 title: str = "cocbot", phone_url: str | None = None):
        self.bot, self.cfg, self.lock, self.events, self.tracker = bot, cfg, cfg_lock, events, tracker
        self.phone_text = f"Phone: {phone_url}" if phone_url else ""
        self.root = tk.Tk()
        self.root.title(title)
        self.root.configure(bg=BG)
        # Big on purpose: it has the main monitor to itself.
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry(f"{min(1500, sw - 40)}x{min(900, sh - 80)}+20+20")
        self.root.minsize(1100, 720)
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

    def _panel(self, parent, title: str, **grid):
        """A titled dark box placed with grid()."""
        f = tk.Frame(parent, bg=PANEL, padx=12, pady=10)
        f.grid(sticky="nsew", padx=6, pady=6, **grid)
        self._label(f, title.upper(), 8, MUTED, bold=True).pack(anchor="w", pady=(0, 6))
        return f

    def _rows(self, parent, keys: list[str]) -> dict:
        """Name/value rows; returns the value labels by name."""
        box = tk.Frame(parent, bg=PANEL)
        box.pack(fill="x")
        out = {}
        for i, k in enumerate(keys):
            self._label(box, k, 10, MUTED).grid(row=i, column=0, sticky="w", pady=1)
            out[k] = self._label(box, "-", 10, FG)
            out[k].grid(row=i, column=1, sticky="e", pady=1)
        box.columnconfigure(1, weight=1)
        return out

    def _build(self) -> None:
        r = self.root
        for c, w in enumerate((5, 4, 4)):
            r.columnconfigure(c, weight=w, uniform="col")
        r.rowconfigure(3, weight=1)

        # header: status, auto-stop countdown, phone address, Start/Stop
        top = tk.Frame(r, bg=BG)
        top.grid(row=0, column=0, columnspan=3, sticky="ew", padx=12, pady=(10, 0))
        self.dot = tk.Canvas(top, width=14, height=14, bg=BG, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, 8))
        self.status = self._label(top, "Stopped", 16, FG, bold=True)
        self.status.pack(side="left")
        self.sub = self._label(top, "", 11, MUTED)
        self.sub.pack(side="left", padx=16)
        self.btn = tk.Button(top, text="Start", width=9, command=self.toggle, bg=ACCENT,
                             fg="white", relief="flat", font=("Segoe UI", 11, "bold"),
                             activebackground=ACCENT)
        self.btn.pack(side="right")
        self.phone = self._label(top, self.phone_text, 10, MUTED)
        self.phone.pack(side="right", padx=16)

        # per-hour rates and session totals
        rates = tk.Frame(r, bg=PANEL, padx=12, pady=10)
        rates.grid(row=1, column=0, sticky="nsew", padx=6, pady=6)
        self.rate, self.won = {}, {}
        for col, key in enumerate(("gold", "elixir", "dark")):
            cell = tk.Frame(rates, bg=PANEL)
            cell.grid(row=0, column=col, padx=(4, 28), sticky="w")
            self._label(cell, f"{key.title()} / hr", 10, MUTED).pack(anchor="w")
            self.rate[key] = self._label(cell, "0", 26, COLOURS[key], bold=True)
            self.rate[key].pack(anchor="w")
            self.won[key] = self._label(cell, "won 0", 10, MUTED)
            self.won[key].pack(anchor="w")
        self.summary = self._label(rates, "", 10, MUTED)
        self.summary.grid(row=1, column=0, columnspan=3, sticky="w", padx=4, pady=(8, 0))

        tm = self._panel(r, "Time", row=1, column=1)
        self.tbar = tk.Canvas(tm, height=12, bg=BG, highlightthickness=0)
        self.tbar.pack(fill="x", pady=(0, 6))
        self.time_rows = self._rows(tm, list(PHASE_COLOURS))
        for k, c in PHASE_COLOURS.items():
            self.time_rows[k].config(fg=c)

        life = self._panel(r, "Lifetime (all runs)", row=1, column=2)
        self.life = self._rows(life, ["Since", "Attacks", "Walls", "Gold", "Elixir", "Dark",
                                      "Time"])

        # loot over time
        chart = self._panel(r, "Loot this session", row=2, column=0, columnspan=2)
        self.chart = tk.Canvas(chart, height=230, bg=PANEL, highlightthickness=0)
        self.chart.pack(fill="both", expand=True)

        # settings
        box = self._panel(r, "Settings", row=2, column=2)
        self._build_settings(box)

        # bottom row: attack history, walls/search/time, log
        hist = self._panel(r, "Attacks", row=3, column=0)
        style = ttk.Style(self.root)
        style.configure("Dark.Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG,
                        rowheight=22, borderwidth=0, bordercolor=PANEL, lightcolor=PANEL,
                        darkcolor=PANEL, font=("Segoe UI", 10))
        style.configure("Dark.Treeview.Heading", background=BG, foreground=MUTED,
                        relief="flat", font=("Segoe UI", 9, "bold"))
        style.map("Dark.Treeview", background=[("selected", PANEL)])
        cols = ("time", "side", "available", "gold", "elixir", "dark", "star", "took")
        self.hist = ttk.Treeview(hist, columns=cols, show="headings", style="Dark.Treeview",
                                 selectmode="none")
        for c, wdt, name in zip(cols, (48, 86, 104, 60, 60, 50, 36, 56),
                                ("Time", "Side", "Available g/e", "Gold", "Elixir", "Dark",
                                 "Star", "Took")):
            self.hist.heading(c, text=name)
            self.hist.column(c, width=wdt, anchor="w" if c in ("time", "side") else "e",
                             stretch=True)
        for key in COLOURS:
            self.hist.tag_configure(key, foreground=COLOURS[key])
        self.hist.pack(fill="both", expand=True)

        mid = tk.Frame(r, bg=BG)
        mid.grid(row=3, column=1, sticky="nsew")
        mid.columnconfigure(0, weight=1)
        walls = self._panel(mid, "Walls", row=0, column=0)
        self.walls_rows = self._rows(walls, ["Upgraded", "Paid gold / elixir", "Spent",
                                             "Walls left", "Next wall", "Done in"])
        search = self._panel(mid, "Searching", row=1, column=0)
        self.search_rows = self._rows(search, ["Bases skipped", "Avg search", "Avg skips"])

        logp = self._panel(r, "Log", row=3, column=2)
        self.log = tk.Text(logp, bg=PANEL, fg=FG, relief="flat", wrap="word", height=12,
                           font=("Segoe UI", 10), highlightthickness=0, cursor="arrow")
        for lvl, c in LEVEL_COLOURS.items():
            self.log.tag_configure(lvl, foreground=c)
        self.log.tag_configure("time", foreground=MUTED)
        self.log.pack(fill="both", expand=True)
        self.log.config(state="disabled")
        self._logged = 0
        self._show_strategy()

    def _build_settings(self, box) -> None:
        s, w = self.cfg["scouting"], self.cfg["walls"]
        grid = tk.Frame(box, bg=PANEL)
        grid.pack(fill="x")
        self._label(grid, "Army", 10, MUTED).grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.army = tk.StringVar(value=config.active_army(self.cfg).name)
        names = [a.name for a in self.cfg["_armies"]]
        cb = ttk.Combobox(grid, textvariable=self.army, values=names, state="readonly", width=18)
        cb.grid(row=0, column=1, columnspan=2, sticky="w", pady=(0, 4))
        cb.bind("<<ComboboxSelected>>", lambda e: self.apply())
        self.strategy = self._label(grid, "", 10, MUTED)
        self.strategy.grid(row=0, column=3, sticky="w", padx=6)
        self.vars = {}
        fields = [("Min gold", "scouting", "min_gold", s), ("Min elixir", "scouting", "min_elixir", s),
                  ("Min dark", "scouting", "min_dark", s),
                  ("Keep gold", "walls", "keep_gold", w), ("Keep elixir", "walls", "keep_elixir", w),
                  # 0 = no limit; counted from each Start
                  ("Stop after walls", "stop_after", "walls", self.cfg["stop_after"]),
                  ("Stop after min", "stop_after", "minutes", self.cfg["stop_after"])]
        for i, (label, section, key, src) in enumerate(fields):
            row, c = 1 + i // 2, (i % 2) * 2
            self._label(grid, label, 10, MUTED).grid(row=row, column=c, sticky="w", padx=(0, 6),
                                                     pady=3)
            v = tk.StringVar(value=str(src.get(key, 0)))
            e = tk.Entry(grid, textvariable=v, width=9, bg=BG, fg=FG, insertbackground=FG,
                         relief="flat")
            e.grid(row=row, column=c + 1, sticky="w", padx=(0, 12), pady=3)
            e.bind("<FocusOut>", lambda ev: self.apply())
            e.bind("<Return>", lambda ev: self.apply())
            self.vars[(section, key)] = v
        self.walls_on = tk.BooleanVar(value=bool(w.get("enabled")))
        self.star_on = tk.BooleanVar(value=bool(self.cfg["battle"].get("end_on_star", True)))
        for var, text in ((self.walls_on, "Dump excess loot into walls"),
                          (self.star_on, "End battle at first star")):
            tk.Checkbutton(box, text=text, variable=var, command=self.apply, bg=PANEL, fg=FG,
                           selectcolor=BG, activebackground=PANEL, activeforeground=FG,
                           font=("Segoe UI", 10)).pack(anchor="w", pady=(4, 0))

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
            self.tracker.note("--:--:--", "Didn't stop. Stuck at "
                              + (last[-1][:70] if last else "?") + " (full trace in cocbot.log)",
                              "error")

    def close(self) -> None:
        self.bot.request_stop()
        self.root.destroy()

    # -- refresh -------------------------------------------------------------------
    def _poll(self) -> None:
        try:
            while True:  # the bot also keeps these in the tracker, which is what's shown
                self.events.get_nowait()
        except queue.Empty:
            pass
        try:
            self._refresh(self.bot.snapshot())
        except Exception:  # a drawing hiccup must not freeze the window
            import logging
            logging.getLogger("cocbot").exception("Dashboard refresh failed")
        self.root.after(1000, self._poll)

    def _refresh(self, s: dict) -> None:
        running = s["running"]
        self.btn.config(text="Stop" if running else "Start", bg="#c0392b" if running else ACCENT,
                        activebackground="#c0392b" if running else ACCENT)
        self.dot.delete("all")
        self.dot.create_oval(2, 2, 12, 12, fill=LEVEL_COLOURS["good"] if running else MUTED,
                             outline="")
        if not self.status.cget("text").startswith("Stopping") or not running:
            self.status.config(text=s["status"])
        bits = [s["army"]]
        stop = s["stop"]
        if stop["minutes_left"] is not None:
            bits.append(f"stops in {dur(stop['minutes_left'] * 60)}")
        if stop["walls_left"] is not None:
            bits.append(f"{stop['walls_left']} walls to the limit")
        self.sub.config(text="   ·   ".join(bits))

        for k in ("gold", "elixir", "dark"):
            self.rate[k].config(text=short(s["per_hour"][k]))
            self.won[k].config(text=f"won {short(s['won'][k])}")
        self.summary.config(text=f"{s['attacks']} attacks · {s['walls']['done']} walls · "
                                 f"running {dur(s['hours'] * 3600)}")

        L = s["lifetime"]
        for k, v in (("Since", L["since"]), ("Attacks", f"{L['attacks']:,}"),
                     ("Walls", f"{L['walls']:,}"), ("Gold", short(L["gold"])),
                     ("Elixir", short(L["elixir"])), ("Dark", short(L["dark"])),
                     ("Time", dur(L["hours"] * 3600))):
            self.life[k].config(text=v)
        for k in ("Gold", "Elixir", "Dark"):
            self.life[k].config(fg=COLOURS[k.lower()])

        self._draw_chart(s["timeline"])

        rows = s["history"][-30:][::-1]
        key = [(a["time"], a["won"]["gold"], a["won"]["elixir"]) for a in rows]
        if key != getattr(self, "_hist_key", None):
            self._hist_key = key
            self.hist.delete(*self.hist.get_children())
            for a in rows:
                av = a["available"]
                self.hist.insert("", "end", values=(
                    a["time"], a["side"], f"{short(av['gold'])} / {short(av['elixir'])}" if av else "-",
                    short(a["won"]["gold"]), short(a["won"]["elixir"]), short(a["won"]["dark"]),
                    "★" if a["star"] else "-", dur(a["seconds"])))

        w = s["walls"]
        for k, v in (("Upgraded", str(w["done"])),
                     ("Paid gold / elixir", f"{w['gold']} / {w['elixir']}"),
                     ("Spent", f"{short(w['spent']['gold'])} g · {short(w['spent']['elixir'])} e"),
                     ("Walls left", f"≈{w['left']:,}" if w["left"] is not None else "-"),
                     ("Next wall", short(w["price"]) if w["price"] else "-"),
                     ("Done in", f"≈{dur(w['finish_hours'] * 3600)}"
                      if w["finish_hours"] is not None else "-")):
            self.walls_rows[k].config(text=v)
        q = s["search"]
        self.search_rows["Bases skipped"].config(text=f"{q['skipped']:,} in {q['searches']} searches")
        self.search_rows["Avg search"].config(text=dur(q["avg_seconds"]))
        self.search_rows["Avg skips"].config(
            text=f"{q['avg_skips']:.1f}" if q["avg_skips"] is not None else "-")

        ph = s["phases"]
        total = sum(ph.values()) or 1
        self.tbar.delete("all")
        width, x = max(self.tbar.winfo_width(), 1), 0.0
        for k, c in PHASE_COLOURS.items():
            part = ph.get(k, 0) / total * width
            self.tbar.create_rectangle(x, 0, x + part, 12, fill=c, outline="")
            x += part
            self.time_rows[k].config(text=f"{dur(ph.get(k, 0))} · {ph.get(k, 0) / total:.0%}")

        log = s["log"]
        if log != getattr(self, "_shown", None):
            self._shown = log
            self.log.config(state="normal")
            self.log.delete("1.0", "end")
            for when, text, lvl in reversed(log):   # newest on top, so nothing needs scrolling
                self.log.insert("end", when + "  ", "time")
                self.log.insert("end", text + "\n", lvl)
            self.log.config(state="disabled")

    def _draw_chart(self, timeline) -> None:
        cv = self.chart
        cv.delete("all")
        w, h = max(cv.winfo_width(), 50), max(cv.winfo_height(), 50)
        left, right, top, bottom = 56, 56, 10, 22
        pts = [(0.0, {"gold": 0, "elixir": 0, "dark": 0})] + [(t, l) for t, l in timeline]
        if len(pts) < 2:
            cv.create_text(w / 2, h / 2, text="The chart fills in after the first attack",
                           fill=MUTED, font=("Segoe UI", 10))
            return
        hmax = pts[-1][0] or 1e-6
        ge = max(max(l["gold"], l["elixir"]) for _, l in pts) or 1
        dk = max(l["dark"] for _, l in pts) or 1
        for i in range(5):  # grid and the gold/elixir axis on the left, dark on the right
            y = top + (h - top - bottom) * i / 4
            cv.create_line(left, y, w - right, y, fill="#2c3039")
            cv.create_text(left - 6, y, text=short(ge * (4 - i) / 4), anchor="e", fill=MUTED,
                           font=("Segoe UI", 8))
            cv.create_text(w - right + 6, y, text=short(dk * (4 - i) / 4), anchor="w",
                           fill=COLOURS["dark"], font=("Segoe UI", 8))
        cv.create_text(left, h - 4, text="0", anchor="sw", fill=MUTED, font=("Segoe UI", 8))
        cv.create_text(w - right, h - 4, text=dur(hmax * 3600), anchor="se", fill=MUTED,
                       font=("Segoe UI", 8))
        for key, top_val in (("gold", ge), ("elixir", ge), ("dark", dk)):
            xy = []
            for t, l in pts:
                xy += [left + (w - left - right) * t / hmax,
                       h - bottom - (h - top - bottom) * l[key] / top_val]
            cv.create_line(*xy, fill=COLOURS[key], width=2)

    def run(self) -> None:
        self.root.mainloop()
