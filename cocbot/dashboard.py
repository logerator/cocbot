"""Tkinter dashboard: a Home village tab and a Builder base tab, each with every one of its
stats and settings at once, plus start/stop.

Nothing here needs a click while the bot runs (moving the mouse stops it): the tab
follows the village the bot is farming, and the newest attacks and log lines are on top,
so nothing needs scrolling either.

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
from .schedule import parse_clock

BG, PANEL, FG, MUTED, ACCENT = "#16181d", "#1f2229", "#e8e8e8", "#8a8f98", "#4caf50"
COLOURS = {"gold": "#f2c94c", "elixir": "#d16ad8", "dark": "#9b8cff"}
LEVEL_COLOURS = {"info": FG, "good": "#5fd38d", "warn": "#f0a35e", "error": "#ff6b6b"}
SIDES = ["random", "rotate", "bottom_left", "bottom_right", "top_left", "top_right"]
ROLES = ["tank", "siege", "support", "main", "hero", "cleanup", "spell"]
PHASE_COLOURS = {"searching": "#5b9cf0", "attacking": "#f0a35e", "walls": "#5fd38d",
                 "other": "#555b66"}


def schedule_bits(sch: dict) -> list[str]:
    """"rest at 21:00" / "stops at 23:30" for the status line."""
    out = []
    # (a rest's end is in the status itself: "Resting until 21:30")
    if sch.get("phase") == "farm" and sch.get("until") and sch["until"] != sch.get("stop_at"):
        out.append(f"rest at {sch['until']}")
    if sch.get("stop_at"):
        out.append(f"stops at {sch['stop_at']}")
    return out


def builder_bits(b: dict) -> list[str]:
    """"builder free" / "next builder in 2h 14m" / "saving for Mortar"."""
    out = []
    nf = (b.get("builders") or {}).get("free_in")
    if nf is not None:
        out.append("builder free" if nf <= 0 else f"next builder in {dur(nf)}")
    if b.get("saving_for"):
        out.append(f"saving for {b['saving_for']}")
    return out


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
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        # header: status, auto-stop countdown, phone address, Start/Stop
        top = tk.Frame(root, bg=BG)
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 0))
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

        # tabs: one page per village, stacked in the same spot
        bar = tk.Frame(root, bg=BG)
        bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(8, 0))
        self.pages, self.tab_btns = {}, {}
        for key, name in (("home", "Home village"), ("builder", "Builder base"),
                          ("upgrades", "Upgrades")):
            self.tab_btns[key] = tk.Button(bar, text=name, relief="flat", padx=16, pady=4,
                                           font=("Segoe UI", 10, "bold"), bd=0,
                                           command=lambda k=key: self.show_tab(k))
            self.tab_btns[key].pack(side="left", padx=(0, 4))
            page = tk.Frame(root, bg=BG)
            page.grid(row=2, column=0, sticky="nsew", padx=6)
            for c, w in enumerate((5, 4, 4)):
                page.columnconfigure(c, weight=w, uniform="col")
            page.rowconfigure(2, weight=1)
            self.pages[key] = page
        self._build_home(self.pages["home"])
        self._build_builder(self.pages["builder"])
        self._build_upgrades(self.pages["upgrades"])
        self._tab, self._seen_mode = None, None
        self.show_tab("home")

    def show_tab(self, key: str) -> None:
        self._tab = key
        self.pages[key].tkraise()
        for k, b in self.tab_btns.items():
            on = k == key
            b.config(bg=ACCENT if on else PANEL, fg="white" if on else MUTED,
                     activebackground=ACCENT if on else PANEL, activeforeground="white",
                     highlightthickness=0, relief="flat")

    def _log_box(self, parent) -> tk.Text:
        box = tk.Text(parent, bg=PANEL, fg=FG, relief="flat", wrap="word", height=12,
                      font=("Segoe UI", 10), highlightthickness=0, cursor="arrow")
        for lvl, c in LEVEL_COLOURS.items():
            box.tag_configure(lvl, foreground=c)
        box.tag_configure("time", foreground=MUTED)
        box.pack(fill="both", expand=True)
        box.config(state="disabled")
        return box

    def _history_table(self, parent, cols, widths, names) -> ttk.Treeview:
        style = ttk.Style(self.root)
        style.configure("Dark.Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG,
                        rowheight=22, borderwidth=0, bordercolor=PANEL, lightcolor=PANEL,
                        darkcolor=PANEL, font=("Segoe UI", 10))
        style.configure("Dark.Treeview.Heading", background=BG, foreground=MUTED,
                        relief="flat", font=("Segoe UI", 9, "bold"))
        style.map("Dark.Treeview", background=[("selected", PANEL)])
        t = ttk.Treeview(parent, columns=cols, show="headings", style="Dark.Treeview",
                         selectmode="none")
        for c, wdt, name in zip(cols, widths, names):
            t.heading(c, text=name)
            t.column(c, width=wdt, anchor="w" if c in ("time", "side") else "e", stretch=True)
        t.pack(fill="both", expand=True)
        return t

    def _build_home(self, r) -> None:
        # per-hour rates and session totals
        rates = tk.Frame(r, bg=PANEL, padx=12, pady=10)
        rates.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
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

        tm = self._panel(r, "Time & searching", row=0, column=1)
        self.tbar = tk.Canvas(tm, height=12, bg=BG, highlightthickness=0)
        self.tbar.pack(fill="x", pady=(0, 6))
        self.time_rows = self._rows(tm, list(PHASE_COLOURS))
        for k, c in PHASE_COLOURS.items():
            self.time_rows[k].config(fg=c)
        # Searching shares this panel so the bottom row isn't cut off on a 1080p screen.
        tk.Frame(tm, bg=BG, height=1).pack(fill="x", pady=4)
        self.search_rows = self._rows(tm, ["Bases skipped", "Avg search", "Avg skips"])

        life = self._panel(r, "Lifetime (all runs)", row=0, column=2)
        self.life = self._rows(life, ["Since", "Attacks", "Walls", "Gold", "Elixir", "Dark",
                                      "Time"])

        # loot over time
        armies = self._panel(r, "Armies", row=1, column=0, columnspan=2)
        self._build_army_maker(armies)

        # settings
        box = self._panel(r, "Settings", row=1, column=2)
        self._build_settings(box)

        # bottom row: attack history, walls/search/time, log
        hist = self._panel(r, "Attacks", row=2, column=0)
        self.hist = self._history_table(
            hist, ("time", "side", "available", "gold", "elixir", "dark", "star", "took"),
            (48, 86, 104, 60, 60, 50, 36, 56),
            ("Time", "Side", "Available g/e", "Gold", "Elixir", "Dark", "Star", "Took"))

        walls = self._panel(r, "Walls", row=2, column=1)
        self.walls_rows = self._rows(walls, ["Upgraded", "Paid gold / elixir", "Spent",
                                             "Walls left", "Next wall", "Done in"])

        logp = self._panel(r, "Log", row=2, column=2)
        self.log = self._log_box(logp)
        self._show_strategy()

    # -- builder base tab ---------------------------------------------------------------
    def _build_builder(self, r) -> None:
        rates = tk.Frame(r, bg=PANEL, padx=12, pady=10)
        rates.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        self.bb_rate, self.bb_sub = {}, {}
        for col, (key, name, colour) in enumerate((
                ("gold", "Gold / hr", COLOURS["gold"]),
                ("elixir", "Cart elixir / hr", COLOURS["elixir"]),
                ("attacks", "Attacks / hr", COLOURS["dark"]))):
            cell = tk.Frame(rates, bg=PANEL)
            cell.grid(row=0, column=col, padx=(4, 28), sticky="w")
            self._label(cell, name, 10, MUTED).pack(anchor="w")
            self.bb_rate[key] = self._label(cell, "0", 26, colour, bold=True)
            self.bb_rate[key].pack(anchor="w")
            self.bb_sub[key] = self._label(cell, "", 10, MUTED)
            self.bb_sub[key].pack(anchor="w")
        self.bb_summary = self._label(rates, "", 10, MUTED)
        self.bb_summary.grid(row=1, column=0, columnspan=3, sticky="w", padx=4, pady=(8, 0))

        sess = self._panel(r, "This session", row=0, column=1)
        self.bb_rows = self._rows(sess, ["Attacks", "Reached stage 2", "Trophies",
                                         "Avg battle", "Cart collected", "Walls upgraded",
                                         "Time here"])
        life = self._panel(r, "Builder base lifetime", row=0, column=2)
        self.bb_life = self._rows(life, ["Attacks", "Gold", "Trophies", "Cart elixir", "Time"])

        ab = self._panel(r, "Troop abilities and drop spot", row=1, column=0, columnspan=2)
        self._build_abilities(ab)
        box = self._panel(r, "Builder base settings", row=1, column=2)
        self._build_bb_settings(box)

        hist = self._panel(r, "Attacks", row=2, column=0)
        self.bb_hist = self._history_table(
            hist, ("time", "side", "gold", "trophies", "stage2", "took"),
            (48, 110, 70, 70, 60, 56), ("Time", "Side", "Gold", "Trophies", "Stage 2", "Took"))
        logp = self._panel(r, "Log", row=2, column=1, columnspan=2)
        self.bb_log = self._log_box(logp)

    # -- upgrades tab ------------------------------------------------------------------
    def _build_upgrades(self, r) -> None:
        """Building, hero and lab upgrades: what the builders are doing, and the priority
        lists (only names the bot can find in the game's lists are offered)."""
        from . import buildermenu
        from .upgrades import pretty
        self._pretty = pretty
        names = buildermenu.Names()
        u = self.cfg["upgrades"]

        st = self._panel(r, "Builders and lab", row=0, column=0)
        self.up_rows = self._rows(st, ["Free builders", "Next builder free", "Under way",
                                       "Lab", "Saving for", "Started this session"])
        rec = self._panel(r, "Started", row=1, column=0)
        self.up_recent = self._label(rec, "-", 10, FG, justify="left", anchor="w")
        self.up_recent.pack(anchor="w", fill="x")
        opts = self._panel(r, "Settings", row=2, column=0)
        self.up_on = tk.BooleanVar(value=bool(u.get("enabled")))
        self.up_save = tk.BooleanVar(value=bool(u.get("save_loot", True)))
        self.up_rest = tk.BooleanVar(value=bool(u.get("rest_when_full", True)))
        self.up_new = tk.BooleanVar(value=bool(u.get("place_new", True)))
        for var, text in ((self.up_on, "Do the upgrades in these queues between attacks"),
                          (self.up_new, "Place New buildings after a Town Hall upgrade"),
                          (self.up_save, "No walls while saving for a wanted upgrade"),
                          (self.up_rest, "Rest while the gold and elixir storages are full")):
            tk.Checkbutton(opts, text=text, variable=var, command=self.apply, bg=PANEL, fg=FG,
                           selectcolor=BG, activebackground=PANEL, activeforeground=FG,
                           font=("Segoe UI", 10)).pack(anchor="w", pady=(2, 0))
        self._label(opts, "Each queued upgrade is done once and then taken off its queue; "
                          "nothing else is upgraded. Add a name twice for two of them. "
                          "Never: gems, Hammers or Books, rows with a red price, or a dialog "
                          "whose title doesn't name the pick.", 9, MUTED,
                    wraplength=420, justify="left").pack(anchor="w", pady=(8, 0))

        self.up_lists = {}
        for col, (key, title, panel) in enumerate((
                ("builders", "Buildings and heroes queue", "builders"),
                ("lab", "Lab queue: troops and spells", "lab")), start=1):
            box = self._panel(r, title, row=0, column=col, rowspan=3)
            self.up_lists[key] = self._priority_editor(box, key, names.known(panel))

    def _priority_editor(self, box, key: str, choices: list[str]):
        """Two lists: what can be picked (left) and the queue (right), done top first
        (a later one goes first while the top one costs more than there is)."""
        frame = tk.Frame(box, bg=PANEL)
        frame.pack(fill="both", expand=True)
        lb_kw = dict(bg=BG, fg=FG, selectbackground=ACCENT, relief="flat", height=26,
                     highlightthickness=0, font=("Segoe UI", 10), exportselection=False)
        left = tk.Listbox(frame, width=20, **lb_kw)
        right = tk.Listbox(frame, width=20, **lb_kw)
        mid = tk.Frame(frame, bg=PANEL)
        left.grid(row=1, column=0, sticky="nsew")
        mid.grid(row=1, column=1, padx=6)
        right.grid(row=1, column=2, sticky="nsew")
        self._label(frame, "Can pick", 9, MUTED).grid(row=0, column=0, sticky="w")
        self._label(frame, "Queue", 9, MUTED).grid(row=0, column=2, sticky="w")
        frame.columnconfigure(0, weight=1)
        frame.columnconfigure(2, weight=1)
        frame.rowconfigure(1, weight=1)
        chosen = [c for c in (self.cfg["upgrades"].get(key) or []) if c in choices]
        state = {"choices": choices, "chosen": chosen, "left": left, "right": right}

        def fill():
            left.delete(0, "end")
            right.delete(0, "end")
            for c in state["choices"]:
                left.insert("end", self._pretty(c))
            for i, c in enumerate(state["chosen"], 1):
                right.insert("end", f"{i}. {self._pretty(c)}")

        def picked(lb, items):
            sel = lb.curselection()
            return sel[0] if sel else None

        def stale():
            """The bot took an entry off since the list was drawn: redraw, don't act."""
            with self.lock:
                now = [c for c in (self.cfg["upgrades"].get(key) or []) if c in choices]
            if now != state["chosen"]:
                state["chosen"][:] = now
                fill()
                return True
            return False

        def commit():
            with self.lock:
                self.cfg["upgrades"][key] = list(state["chosen"])
            self.apply()

        def add():
            i = picked(left, state["choices"])
            if i is not None:
                stale()
                state["chosen"].append(state["choices"][i])
                fill()
                right.selection_set(len(state["chosen"]) - 1)
                commit()

        def remove():
            i = picked(right, state["chosen"])
            if i is not None and not stale():
                state["chosen"].pop(i)
                fill()
                commit()

        def move(d):
            i = picked(right, state["chosen"])
            if i is None or stale() or not 0 <= i + d < len(state["chosen"]):
                return
            ch = state["chosen"]
            ch[i], ch[i + d] = ch[i + d], ch[i]
            fill()
            right.selection_set(i + d)
            commit()

        for text, cmd in (("Add >", add), ("< Remove", remove), ("Up", lambda: move(-1)),
                          ("Down", lambda: move(1))):
            self._button(mid, text, cmd).pack(fill="x", pady=3)
        left.bind("<Double-Button-1>", lambda e: add())
        right.bind("<Double-Button-1>", lambda e: remove())
        fill()
        state["fill"] = fill
        return state

    def _apply_upgrades(self) -> None:
        """Upgrades tab values into cfg["upgrades"] (call under the cfg lock)."""
        if not hasattr(self, "up_lists"):
            return
        u = self.cfg.setdefault("upgrades", {})
        u["enabled"] = bool(self.up_on.get())
        u["save_loot"] = bool(self.up_save.get())
        u["rest_when_full"] = bool(self.up_rest.get())
        u["place_new"] = bool(self.up_new.get())
        # the queues are written by their editors (the bot also takes entries off them)

    def _refresh_upgrades(self, s: dict) -> None:
        # the bot takes an upgrade off its queue once it's started: show what's left
        with self.lock:
            queues = {k: list((self.cfg.get("upgrades") or {}).get(k) or [])
                      for k in getattr(self, "up_lists", {})}
        for key, st in getattr(self, "up_lists", {}).items():
            now = [c for c in queues[key] if c in st["choices"]]
            if now != st["chosen"]:
                st["chosen"][:] = now
                st["fill"]()
        b = s.get("builders") or {}
        bl, lab = b.get("builders") or {}, b.get("lab") or {}
        r = self.up_rows

        def free_text(x):
            return "-" if x.get("free") is None else str(x["free"])

        r["Free builders"].config(text=free_text(bl))
        nf = bl.get("free_in")
        r["Next builder free"].config(text="-" if nf is None else ("now" if nf <= 0 else dur(nf)))
        busy = [dur(x) for x in bl.get("busy") or [] if x is not None]
        r["Under way"].config(text=", ".join(busy) or "-")
        lf = lab.get("free_in")
        r["Lab"].config(text="-" if lab.get("free") is None else
                        ("free" if lab.get("free") else f"busy, free in {dur(lf)}" if lf else "busy"))
        r["Saving for"].config(text=b.get("saving_for") or "-")
        up = s.get("upgrades") or {}
        r["Started this session"].config(text=str(up.get("done", 0)))
        recent = up.get("recent") or []
        self.up_recent.config(text="\n".join(f"{x['time']}  {x['name']}" for x in reversed(recent))
                              or "-")

    def _build_abilities(self, box) -> None:
        """When each troop bar card fires its ability (tapping the card again once it's
        deployed). Saved to builder_base.abilities in config.yaml."""
        self._label(box, "Card 0 is the hero (Battle Machine / Copter), then troop cards "
                         "left to right. Stage 2's new cards carry on the numbering.", 9,
                    MUTED).pack(anchor="w", pady=(0, 6))
        grid = tk.Frame(box, bg=PANEL)
        grid.pack(fill="x")
        names = list(config.ABILITY_WHEN.values())
        abilities = self.cfg["builder_base"].get("abilities") or {}
        placement = self.cfg["builder_base"].get("placement") or {}
        places = list(config.PLACEMENT.values())
        self.ab_vars = {}
        self.place_vars = {}
        for i in range(10):
            when, secs = config.ability_for(abilities, i)
            col = (i // 5) * 4
            row = i % 5
            self._label(grid, "Hero" if i == 0 else f"Card {i}", 10, MUTED).grid(
                row=row, column=col, sticky="w", padx=(0 if col == 0 else 24, 8), pady=2)
            wv = tk.StringVar(value=config.ABILITY_WHEN[when])
            sv = tk.StringVar(value=f"{secs:g}" if secs else "")
            cb = ttk.Combobox(grid, textvariable=wv, values=names, state="readonly", width=13)
            cb.grid(row=row, column=col + 1, sticky="w", pady=2)
            cb.bind("<<ComboboxSelected>>", lambda e: self.apply())
            e = self._entry(grid, sv, 5)
            e.grid(row=row, column=col + 2, sticky="w", padx=(6, 0), pady=2)
            e.bind("<FocusOut>", lambda ev: self.apply())
            e.bind("<Return>", lambda ev: self.apply())
            self.ab_vars[i] = (wv, sv)
            pv = tk.StringVar(value=config.PLACEMENT[config.placement_for(placement, i)])
            pc = ttk.Combobox(grid, textvariable=pv, values=places, state="readonly", width=9)
            pc.grid(row=row, column=col + 3, sticky="w", padx=(6, 0), pady=2)
            pc.bind("<<ComboboxSelected>>", lambda e: self.apply())
            self.place_vars[i] = pv
        self._label(box, "The seconds box is for \"After N s\" and \"Every N s\". \"At first "
                         "star\" fires when the first star lights up.", 9, MUTED).pack(anchor="w",
                                                                                pady=(6, 0))
        self._label(box, "Last box: where the card drops. Map edge = the edge of the map; Red "
                         "line = just outside the red line around the base.", 9,
                    MUTED).pack(anchor="w")

    def _build_bb_settings(self, box) -> None:
        bb = self.cfg["builder_base"]
        grid = tk.Frame(box, bg=PANEL)
        grid.pack(fill="x")
        spacing = config.range_setting(bb, "spacing", (0.06, 0.14))
        self.bb_vars = {
            "cart_every_minutes": tk.StringVar(value=str(bb.get("cart_every_minutes", 30))),
            "wait_after_deploy": tk.StringVar(value=str(bb.get("wait_after_deploy", 200))),
            "stall_seconds": tk.StringVar(value=str(bb.get("stall_seconds", 10))),
            "spacing_lo": tk.StringVar(value=f"{spacing[0] * 100:g}"),
            "spacing_hi": tk.StringVar(value=f"{spacing[1] * 100:g}"),
            "keep_gold": tk.StringVar(value=str((bb.get("walls") or {}).get("keep_gold", 0))),
            "keep_elixir": tk.StringVar(value=str((bb.get("walls") or {}).get("keep_elixir", 0))),
        }
        rows = [("Check Elixir Cart every (min, 0 = never)", "cart_every_minutes"),
                ("End battle after (s)", "wait_after_deploy"),
                ("End if damage % stalls for (s, 0 = never)", "stall_seconds"),
                ("Drop spacing from (% of edge)", "spacing_lo"),
                ("Drop spacing to (% of edge)", "spacing_hi"),
                ("Walls: keep gold", "keep_gold"),
                ("Walls: keep elixir", "keep_elixir")]
        for i, (label, key) in enumerate(rows):
            self._label(grid, label, 10, MUTED).grid(row=i, column=0, sticky="w", pady=3)
            e = self._entry(grid, self.bb_vars[key], 8)
            e.grid(row=i, column=1, sticky="w", padx=(10, 0), pady=3)
            e.bind("<FocusOut>", lambda ev: self.apply())
            e.bind("<Return>", lambda ev: self.apply())
        # the same boxes as on the Home village tab: one limit and one schedule for whichever
        # village runs
        shared = [("Stop after min (0 = never)", self.vars[("stop_after", "minutes")]),
                  ("Farm min, then rest (0 = no rests)", self.vars[("schedule", "farm_minutes")]),
                  ("Rest min", self.vars[("schedule", "rest_minutes")]),
                  ("Stop at (hh:mm, blank = never)", self.stop_at)]
        for i, (label, var) in enumerate(shared, start=len(rows)):
            self._label(grid, label, 10, MUTED).grid(row=i, column=0, sticky="w", pady=3)
            e = self._entry(grid, var, 8)
            e.grid(row=i, column=1, sticky="w", padx=(10, 0), pady=3)
            e.bind("<FocusOut>", lambda ev: self.apply())
            e.bind("<Return>", lambda ev: self.apply())
        self.bb_walls_on = tk.BooleanVar(value=bool((bb.get("walls") or {}).get("enabled")))
        tk.Checkbutton(box, text="Upgrade walls above the keep amounts",
                       variable=self.bb_walls_on, command=self.apply, bg=PANEL, fg=FG,
                       selectcolor=BG, activebackground=PANEL, activeforeground=FG,
                       font=("Segoe UI", 10)).pack(anchor="w", pady=(4, 0))
        self._label(box, "The bot farms whichever village the game shows when you press "
                         "Start.", 9, MUTED).pack(anchor="w", pady=(8, 0))

    @staticmethod
    def _bb_walls_text(q: dict) -> str:
        n, spent = q.get("walls", 0), q.get("walls_spent") or {}
        if not n:
            return "0"
        return f"{n} ({short(spent.get('gold', 0))} g / {short(spent.get('elixir', 0))} e)"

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
        self._label(box, "Slot = the card's place in the game's troop bar, 0 = leftmost. Rows "
                         "drop top to bottom (▲▼ to reorder), after the role order: tank, "
                         "siege, support, main, hero, cleanup, spell. Spells go deeper in the "
                         "order listed (rage before freeze).", 9, MUTED, wraplength=820,
                    justify="left").pack(anchor="w", pady=(4, 0))
        self.ed_rows: list[dict] = []
        self._refresh_army_lists()
        self._load_army(self._editable_army())

    def _editable_army(self) -> str:
        """The preset the army maker opens on: the active one, or the first with Detect."""
        name = config.active_army(self.cfg).name
        if name == config.DETECT:
            return self.cfg["armies"][0].get("name") if self.cfg.get("armies") else ""
        return name

    def _refresh_army_lists(self) -> None:
        names = [a.get("name") for a in self.cfg.get("armies", [])]
        self.ed_pick_cb.config(values=names)
        if hasattr(self, "army_cb"):
            self.army_cb.config(values=[config.DETECT] + names)
            if self.army.get() not in [config.DETECT] + names:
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
                for c, (text, step) in enumerate((("▲", -1), ("▼", 1))):
                    tk.Button(col, text=text, command=lambda k=idx, d=step: self._move_troop(k, d),
                              bg=PANEL, fg=MUTED, relief="flat", activebackground=PANEL, bd=0
                              ).grid(row=i + 1, column=4 + c, padx=1)
                tk.Button(col, text="✕", command=lambda k=idx: self._remove_troop(k), bg=PANEL,
                          fg=MUTED, relief="flat", activebackground=PANEL, bd=0
                          ).grid(row=i + 1, column=6, padx=2)

    def _add_troop(self) -> None:
        if len(self.ed_rows) >= 14:
            self.ed_msg.config(text="14 troop slots at most", fg=LEVEL_COLOURS["warn"])
            return
        used = {r["slot"].get() for r in self.ed_rows}
        slot = next(i for i in range(20) if str(i) not in used)
        self.ed_rows.append({"slot": tk.StringVar(value=str(slot)), "count": tk.StringVar(value="1"),
                             "role": tk.StringVar(value="main"), "name": tk.StringVar()})
        self._draw_troops()

    def _move_troop(self, idx: int, step: int) -> None:
        """Move a row up or down: rows drop top to bottom (within the role order)."""
        j = idx + step
        if 0 <= j < len(self.ed_rows):
            self.ed_rows[idx], self.ed_rows[j] = self.ed_rows[j], self.ed_rows[idx]
            self._draw_troops()
            self.ed_msg.config(text="Order changed: Save army to keep it", fg=MUTED)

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
            self._load_army(self._editable_army())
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
        self._load_army(self._editable_army())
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
        grid = tk.Frame(box, bg=PANEL)
        grid.pack(fill="x")
        self._label(grid, "Army", 10, MUTED).grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.army = tk.StringVar(value=config.active_army(self.cfg).name)
        names = config.army_names(self.cfg)   # Detect (troop bar) first, then the presets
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
                  ("Stop after min", "stop_after", "minutes", self.cfg["stop_after"]),
                  # scheduled runs: farm this long, rest that long (0 = no rests)
                  ("Farm min", "schedule", "farm_minutes", self.cfg["schedule"]),
                  ("Rest min", "schedule", "rest_minutes", self.cfg["schedule"])]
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
        row = 2 + len(fields) // 2
        self._label(grid, "Stop at (hh:mm)", 10, MUTED).grid(row=row, column=0, sticky="w",
                                                             padx=(0, 6), pady=3)
        self.stop_at = tk.StringVar(value=str(self.cfg["schedule"].get("stop_at") or ""))
        e = tk.Entry(grid, textvariable=self.stop_at, width=9, bg=BG, fg=FG,
                     insertbackground=FG, relief="flat")
        e.grid(row=row, column=1, sticky="w", padx=(0, 12), pady=3)
        e.bind("<FocusOut>", lambda ev: self.apply())
        e.bind("<Return>", lambda ev: self.apply())
        self._label(grid, "Farm 0 = no rests", 9, MUTED).grid(row=row, column=2, columnspan=2,
                                                              sticky="w")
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
        # Detect: the strategy is detect_army's in config.yaml (one side by default)
        self.strategy.config(text="from the bar" if a.name == config.DETECT
                             else a.strategy.replace("_", " "))

    def apply(self) -> None:
        """Copy widget values into the shared config and save it to disk."""
        with self.lock:
            self.cfg["active_army"] = self.army.get()
            for (section, key), v in self.vars.items():
                try:
                    self.cfg[section][key] = int(v.get().replace(",", "").replace(" ", ""))
                except ValueError:
                    v.set(str(self.cfg[section].get(key, 0)))
            text = self.stop_at.get().strip()
            try:
                hm = parse_clock(text)
                self.cfg["schedule"]["stop_at"] = f"{hm[0]:02d}:{hm[1]:02d}" if hm else ""
            except ValueError:
                pass
            self.stop_at.set(self.cfg["schedule"].get("stop_at") or "")
            self._apply_builder()
            self._apply_upgrades()
            self.cfg["walls"]["enabled"] = self.walls_on.get()
            self.cfg["battle"]["end_on_star"] = self.star_on.get()
            if not self.cfg.get("_no_save"):
                config.save(self.cfg)
        self._show_strategy()

    def _apply_builder(self) -> None:
        """Builder base tab values into cfg["builder_base"] (call under the cfg lock)."""
        bb = self.cfg.setdefault("builder_base", {})
        v = self.bb_vars
        walls = bb.setdefault("walls", {})
        walls["enabled"] = bool(self.bb_walls_on.get())
        for key in ("keep_gold", "keep_elixir"):
            try:
                walls[key] = max(0, int(v[key].get().strip().replace(",", "").replace(" ", "")
                                        or 0))
            except ValueError:
                v[key].set(str(walls.get(key, 0)))
        for key in ("cart_every_minutes", "wait_after_deploy", "stall_seconds"):
            try:
                bb[key] = max(0, int(v[key].get().strip() or 0))
            except ValueError:
                v[key].set(str(bb.get(key, 0)))
        try:
            lo, hi = sorted(float(v[k].get()) / 100 for k in ("spacing_lo", "spacing_hi"))
            if not 0 <= lo <= hi <= 1:
                raise ValueError
            bb["spacing"] = [round(lo, 4), round(hi, 4)]
        except ValueError:
            lo, hi = config.range_setting(bb, "spacing", (0.06, 0.14))
            v["spacing_lo"].set(f"{lo * 100:g}")
            v["spacing_hi"].set(f"{hi * 100:g}")
        by_name = {n: k for k, n in config.ABILITY_WHEN.items()}
        abilities = {}
        for card, (wv, sv) in self.ab_vars.items():
            when = by_name.get(wv.get(), "never")
            try:
                secs = max(0.0, float(sv.get().strip() or 0))
            except ValueError:
                secs = 0.0
                sv.set("")
            if when != "never":
                abilities[card] = {"when": when, "seconds": secs} if when in ("after", "every") \
                    else {"when": when}
        bb["abilities"] = abilities
        by_place = {n: k for k, n in config.PLACEMENT.items()}
        bb["placement"] = {card: by_place[pv.get()] for card, pv in self.place_vars.items()
                           if by_place.get(pv.get(), "edge") != "edge"}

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
        bits += schedule_bits(s.get("schedule") or {})
        bits += builder_bits(s.get("builders") or {})
        if stop["walls_left"] is not None:
            bits.append(f"{stop['walls_left']} walls to the limit")
        self.sub.config(text="   ·   ".join(bits))

        # The tab follows the village the bot finds itself in (only when that changes, so
        # a tab picked by hand stays put otherwise).
        if running and s.get("mode") != self._seen_mode:
            self._seen_mode = s.get("mode")
            self.show_tab(self._seen_mode or "home")
        self._refresh_builder(s)
        self._refresh_upgrades(s)

        v = s.get("village", s)   # per_hour/won are the builder base's while farming it
        for k in ("gold", "elixir", "dark"):
            self.rate[k].config(text=short(v["per_hour"][k]))
            self.won[k].config(text=f"won {short(v['won'][k])}")
        self.summary.config(text=f"{v.get('attacks', s['attacks'])} attacks · "
                                 f"{s['walls']['done']} walls · "
                                 f"running {dur(s['hours'] * 3600)}")

        L = s["lifetime"]
        for k, v in (("Since", L["since"]), ("Attacks", f"{L['attacks']:,}"),
                     ("Walls", f"{L['walls']:,}"), ("Gold", short(L["gold"])),
                     ("Elixir", short(L["elixir"])), ("Dark", short(L["dark"])),
                     ("Time", dur(L["hours"] * 3600))):
            self.life[k].config(text=v)
        for k in ("Gold", "Elixir", "Dark"):
            self.life[k].config(fg=COLOURS[k.lower()])


        rows = [a for a in s["history"] if a.get("base", "home") == "home"][-30:][::-1]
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
            for box in (self.log, self.bb_log):
                box.config(state="normal")
                box.delete("1.0", "end")
                for when, text, lvl in reversed(log):   # newest on top: nothing to scroll
                    box.insert("end", when + "  ", "time")
                    box.insert("end", text + "\n", lvl)
                box.config(state="disabled")

    def _refresh_builder(self, s: dict) -> None:
        q, h = s["builder"], s["builder"]["hours"]
        self.bb_rate["gold"].config(text=short(q["per_hour"]["gold"]))
        self.bb_sub["gold"].config(text=f"won {short(q['won']['gold'])}")
        self.bb_rate["elixir"].config(text=short(q["per_hour"]["elixir"]))
        self.bb_sub["elixir"].config(text=f"collected {short(q['cart_elixir'])}")
        self.bb_rate["attacks"].config(text=f"{q['attacks'] / h:.0f}" if h > 0.01 else "-")
        self.bb_sub["attacks"].config(text=f"{q['attacks']} attacks")
        self.bb_summary.config(text=f"{q['trophies']:+d} trophies · on the builder base for "
                                    f"{dur(h * 3600)}")
        rows = [a for a in s["history"] if a.get("base") == "builder"]
        took = [a["seconds"] for a in rows if a.get("seconds")]
        for k, val in (("Attacks", str(q["attacks"])),
                       ("Reached stage 2", str(sum(1 for a in rows if a.get("stage2")))),
                       ("Trophies", f"{q['trophies']:+d}"),
                       ("Avg battle", dur(sum(took) / len(took)) if took else "-"),
                       ("Cart collected", f"{short(q['cart_elixir'])} ({q.get('carts', 0)}×)"),
                       ("Walls upgraded", self._bb_walls_text(q)),
                       ("Time here", dur(h * 3600))):
            self.bb_rows[k].config(text=val)
        L = s["lifetime"]
        for k, val in (("Attacks", f"{L.get('bb_attacks', 0):,}"),
                       ("Gold", short(L.get("bb_gold", 0))),
                       ("Trophies", f"{L.get('bb_trophies', 0):+,}"),
                       ("Cart elixir", short(L.get("cart_elixir", 0))),
                       ("Time", dur(L.get("bb_hours", 0) * 3600))):
            self.bb_life[k].config(text=val)
        self.bb_life["Gold"].config(fg=COLOURS["gold"])
        self.bb_life["Cart elixir"].config(fg=COLOURS["elixir"])
        rows = rows[-30:][::-1]
        key = [(a["time"], a["won"]["gold"], a.get("trophies")) for a in rows]
        if key != getattr(self, "_bb_hist_key", None):
            self._bb_hist_key = key
            self.bb_hist.delete(*self.bb_hist.get_children())
            for a in rows:
                self.bb_hist.insert("", "end", values=(
                    a["time"], a["side"], short(a["won"]["gold"]),
                    f"{a.get('trophies') or 0:+d}", "yes" if a.get("stage2") else "-",
                    dur(a["seconds"])))

    def run(self) -> None:
        self.root.mainloop()
