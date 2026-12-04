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
SIDES = ["random", "rotate", "bottom_left", "bottom_right", "top_left", "top_right"]
ROLES = ["tank", "siege", "support", "main", "hero", "cleanup", "spell"]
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
                 title: str = "cocbot", phone_url: str | None = None,
                 remote: queue.Queue | None = None):
        self.bot, self.cfg, self.lock, self.events, self.tracker = bot, cfg, cfg_lock, events, tracker
        self.remote = remote  # "start"/"stop" from the phone page, run here on the Tk thread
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
        self.rate, self.won, self.rate_name = {}, {}, {}
        for col, key in enumerate(("gold", "elixir", "dark")):
            cell = tk.Frame(rates, bg=PANEL)
            cell.grid(row=0, column=col, padx=(4, 28), sticky="w")
            self.rate_name[key] = self._label(cell, f"{key.title()} / hr", 10, MUTED)
            self.rate_name[key].pack(anchor="w")
            self.rate[key] = self._label(cell, "0", 26, COLOURS[key], bold=True)
            self.rate[key].pack(anchor="w")
            self.won[key] = self._label(cell, "won 0", 10, MUTED)
            self.won[key].pack(anchor="w")
        self.summary = self._label(rates, "", 10, MUTED)
        self.summary.grid(row=1, column=0, columnspan=3, sticky="w", padx=4, pady=(8, 0))

        tm = self._panel(r, "Time & searching", row=1, column=1)
        self.tbar = tk.Canvas(tm, height=12, bg=BG, highlightthickness=0)
        self.tbar.pack(fill="x", pady=(0, 6))
        self.time_rows = self._rows(tm, list(PHASE_COLOURS))
        for k, c in PHASE_COLOURS.items():
            self.time_rows[k].config(fg=c)
        # Searching shares this panel so the bottom row isn't cut off on a 1080p screen.
        tk.Frame(tm, bg=BG, height=1).pack(fill="x", pady=4)
        self.search_rows = self._rows(tm, ["Bases skipped", "Avg search", "Avg skips"])

        life = self._panel(r, "Lifetime (all runs)", row=1, column=2)
        self.life = self._rows(life, ["Since", "Attacks", "Walls", "Gold", "Elixir", "Dark",
                                      "Time"])

        # loot over time
        armies = self._panel(r, "Armies", row=2, column=0, columnspan=2)
        self._build_army_maker(armies)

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

        walls = self._panel(r, "Walls", row=3, column=1)
        self.walls_rows = self._rows(walls, ["Upgraded", "Paid gold / elixir", "Spent",
                                             "Walls left", "Next wall", "Done in"])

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

    # -- army maker -----------------------------------------------------------------
    def _entry(self, parent, var, width):
        return tk.Entry(parent, textvariable=var, width=width, bg=BG, fg=FG,
                        insertbackground=FG, relief="flat", font=("Segoe UI", 10))

    def _button(self, parent, text, cmd, colour=BG):
        return tk.Button(parent, text=text, command=cmd, bg=colour, fg=FG, relief="flat",
                         activebackground=colour, activeforeground=FG, padx=8,
                         font=("Segoe UI", 9, "bold"))

    def _build_army_maker(self, box) -> None:
        """Make and edit armies here instead of in config.yaml. Save writes config.yaml."""
        top = tk.Frame(box, bg=PANEL)
        top.pack(fill="x")
        self.ed_pick = tk.StringVar()
        self.ed_pick_cb = ttk.Combobox(top, textvariable=self.ed_pick, state="readonly", width=18)
        self.ed_pick_cb.pack(side="left")
        self.ed_pick_cb.bind("<<ComboboxSelected>>", lambda e: self._load_army(self.ed_pick.get()))
        for text, cmd in (("New", self._new_army), ("Copy", self._copy_army),
                          ("Delete", self._delete_army)):
            self._button(top, text, cmd).pack(side="left", padx=(6, 0))
        self._button(top, "Save army", self._save_army, ACCENT).pack(side="right")
        self.ed_msg = self._label(top, "", 10, MUTED)
        self.ed_msg.pack(side="right", padx=10)

        form = tk.Frame(box, bg=PANEL)
        form.pack(fill="x", pady=(8, 4))
        self.ed_name, self.ed_strategy, self.ed_side = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self._label(form, "Name", 10, MUTED).pack(side="left")
        self._entry(form, self.ed_name, 20).pack(side="left", padx=(6, 16))
        self._label(form, "Strategy", 10, MUTED).pack(side="left")
        st = ttk.Combobox(form, textvariable=self.ed_strategy, state="readonly", width=12,
                          values=sorted(config.VALID_STRATEGIES))
        st.pack(side="left", padx=(6, 16))
        st.bind("<<ComboboxSelected>>", lambda e: self._side_state())
        self._label(form, "Side", 10, MUTED).pack(side="left")
        self.ed_side_cb = ttk.Combobox(form, textvariable=self.ed_side, state="readonly",
                                       width=13, values=SIDES)
        self.ed_side_cb.pack(side="left", padx=6)
        self._button(form, "+ Troop", self._add_troop).pack(side="right")

        self.ed_troops_box = tk.Frame(box, bg=PANEL)
        self.ed_troops_box.pack(fill="both", expand=True)
        self._label(box, "Slot = position in the battle troop bar, 0 = leftmost. Spells go "
                         "deeper in the order listed (rage before freeze).", 9, MUTED
                    ).pack(anchor="w", pady=(4, 0))
        self.ed_rows: list[dict] = []
        self._refresh_army_lists()
        self._load_army(config.active_army(self.cfg).name)

    def _refresh_army_lists(self) -> None:
        names = [a.get("name") for a in self.cfg.get("armies", [])]
        self.ed_pick_cb.config(values=names)
        if hasattr(self, "army_cb"):
            self.army_cb.config(values=names)
            if self.army.get() not in names:
                self.army.set(config.active_army(self.cfg).name)

    def _load_army(self, name: str | None) -> None:
        d = next((a for a in self.cfg.get("armies", []) if a.get("name") == name), None)
        d = d or {"name": "", "strategy": "one_side", "side": "random",
                  "troops": [{"slot": 0, "count": 1, "role": "main"}]}
        self.ed_original = d.get("name") or None
        self.ed_pick.set(d.get("name", ""))
        self.ed_name.set(d.get("name", ""))
        self.ed_strategy.set(d.get("strategy", "one_side"))
        self.ed_side.set(d.get("side", "random"))
        self.ed_rows = [{"slot": tk.StringVar(value=str(t.get("slot", 0))),
                         "count": tk.StringVar(value=str(t.get("count", 1))),
                         "role": tk.StringVar(value=t.get("role", "main")),
                         "name": tk.StringVar(value=str(t.get("name", "")))}
                        for t in d.get("troops", [])]
        self._side_state()
        self._draw_troops()
        self.ed_msg.config(text="", fg=MUTED)

    def _side_state(self) -> None:
        self.ed_side_cb.config(state="readonly" if self.ed_strategy.get() == "one_side"
                               else "disabled")

    def _draw_troops(self) -> None:
        box = self.ed_troops_box
        for w in box.winfo_children():
            w.destroy()
        per_col = 7
        blocks = max(1, (len(self.ed_rows) + per_col - 1) // per_col)
        for b in range(min(blocks, 2)):
            col = tk.Frame(box, bg=PANEL)
            col.grid(row=0, column=b, sticky="nw", padx=(0, 24))
            for c, head in enumerate(("Slot", "Count", "Role", "Name (yours)")):
                self._label(col, head, 9, MUTED).grid(row=0, column=c, sticky="w", padx=2)
            for i, row in enumerate(self.ed_rows[b * per_col:(b + 1) * per_col]):
                idx = b * per_col + i
                self._entry(col, row["slot"], 4).grid(row=i + 1, column=0, padx=2, pady=1)
                self._entry(col, row["count"], 5).grid(row=i + 1, column=1, padx=2, pady=1)
                ttk.Combobox(col, textvariable=row["role"], state="readonly", width=8,
                             values=ROLES).grid(row=i + 1, column=2, padx=2, pady=1)
                self._entry(col, row["name"], 14).grid(row=i + 1, column=3, padx=2, pady=1)
                tk.Button(col, text="✕", command=lambda k=idx: self._remove_troop(k), bg=PANEL,
                          fg=MUTED, relief="flat", activebackground=PANEL, bd=0
                          ).grid(row=i + 1, column=4, padx=2)

    def _add_troop(self) -> None:
        if len(self.ed_rows) >= 14:
            self.ed_msg.config(text="14 troop slots at most", fg=LEVEL_COLOURS["warn"])
            return
        used = {r["slot"].get() for r in self.ed_rows}
        slot = next(i for i in range(20) if str(i) not in used)
        self.ed_rows.append({"slot": tk.StringVar(value=str(slot)), "count": tk.StringVar(value="1"),
                             "role": tk.StringVar(value="main"), "name": tk.StringVar()})
        self._draw_troops()

    def _remove_troop(self, idx: int) -> None:
        del self.ed_rows[idx]
        self._draw_troops()

    def _new_army(self) -> None:
        self._load_army(None)
        self.ed_name.set("New army")

    def _copy_army(self) -> None:
        names = {a.get("name") for a in self.cfg.get("armies", [])}
        base = self.ed_name.get().strip() or "Army"
        n = 2
        while f"{base} {n}" in names:
            n += 1
        self.ed_original = None   # saving makes a new army; the original stays as it was
        self.ed_name.set(f"{base} {n}")
        self.ed_msg.config(text="Copy: change it, then Save army", fg=MUTED)

    def _delete_army(self) -> None:
        if not self.ed_original:
            self._load_army(config.active_army(self.cfg).name)
            return
        try:
            with self.lock:
                config.delete_army(self.cfg, self.ed_original)
                if not self.cfg.get("_no_save"):
                    config.save(self.cfg)
        except ValueError as e:
            self.ed_msg.config(text=str(e), fg=LEVEL_COLOURS["error"])
            return
        gone = self.ed_original
        self._refresh_army_lists()
        self._load_army(config.active_army(self.cfg).name)
        self.ed_msg.config(text=f"Deleted {gone}", fg=MUTED)
        self._show_strategy()

    def _save_army(self) -> None:
        try:
            troops = [{"slot": int(r["slot"].get()), "count": int(r["count"].get()),
                       "role": r["role"].get(), "name": r["name"].get().strip()}
                      for r in self.ed_rows]
        except ValueError:
            self.ed_msg.config(text="Slot and count must be whole numbers",
                               fg=LEVEL_COLOURS["error"])
            return
        army = {"name": self.ed_name.get().strip(), "strategy": self.ed_strategy.get(),
                "troops": troops}
        if self.ed_strategy.get() == "one_side":
            army["side"] = self.ed_side.get()
        try:
            with self.lock:
                config.save_army(self.cfg, self.ed_original, army)
                if not self.cfg.get("_no_save"):
                    config.save(self.cfg)
        except (ValueError, KeyError) as e:
            self.ed_msg.config(text=str(e), fg=LEVEL_COLOURS["error"])
            return
        self.ed_original = army["name"]
        self._refresh_army_lists()
        self.ed_pick.set(army["name"])
        self.ed_msg.config(text="Saved to config.yaml", fg=LEVEL_COLOURS["good"])
        self._show_strategy()

    def _build_settings(self, box) -> None:
        s, w = self.cfg["scouting"], self.cfg["walls"]
        # What to farm. A running bot switches at its next cycle (it takes the boat).
        modes = tk.Frame(box, bg=PANEL)
        modes.pack(fill="x", pady=(0, 6))
        self._label(modes, "Mode", 10, MUTED).pack(side="left")
        self.mode = tk.StringVar(value=config.MODES.get(self.cfg.get("mode", "home")))
        mcb = ttk.Combobox(modes, textvariable=self.mode, values=list(config.MODES.values()),
                           state="readonly", width=13)
        mcb.pack(side="left", padx=(6, 14))
        mcb.bind("<<ComboboxSelected>>", lambda e: self.apply())
        grid = tk.Frame(box, bg=PANEL)
        grid.pack(fill="x")
        self._label(grid, "Army", 10, MUTED).grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.army = tk.StringVar(value=config.active_army(self.cfg).name)
        names = [a.name for a in self.cfg["_armies"]]
        cb = ttk.Combobox(grid, textvariable=self.army, values=names, state="readonly", width=18)
        cb.grid(row=0, column=1, columnspan=2, sticky="w", pady=(0, 4))
        cb.bind("<<ComboboxSelected>>", lambda e: self.apply())
        self.army_cb = cb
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
            self.cfg["mode"] = next((k for k, v in config.MODES.items()
                                     if v == self.mode.get()), "home")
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
        while self.remote is not None and not self.remote.empty():
            action = self.remote.get_nowait()
            if (action == "start") != self.bot.running:  # same as pressing the button here
                self.toggle()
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

        bb = s.get("mode") == "builder"   # per_hour/won are the builder base's then
        for k in ("gold", "elixir", "dark"):
            self.rate_name[k].config(text=("BB " if bb else "") + f"{k.title()} / hr")
            self.rate[k].config(text=short(s["per_hour"][k]))
            self.won[k].config(text=f"won {short(s['won'][k])}")
        if bb:  # gold only on the builder base: trophies and the attack rate instead
            q, h = s["builder"], s["builder"]["hours"]
            self.rate_name["elixir"].config(text="Trophies")
            self.rate["elixir"].config(text=f"{q['trophies']:+d}")
            self.won["elixir"].config(text="this session")
            self.rate_name["dark"].config(text="Attacks / hr")
            self.rate["dark"].config(text=f"{q['attacks'] / h:.0f}" if h > 0.01 else "-")
            self.won["dark"].config(text=f"{q['attacks']} attacks")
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

    def run(self) -> None:
        self.root.mainloop()
