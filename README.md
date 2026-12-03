# cocbot

A farming bot for Clash of Clans running in Google Play Games for PC on Windows, plus a
built-in simulator so you can develop and test the whole thing without the game.

> **Heads up:** automating Clash of Clans breaks Supercell's Terms of Service,
> and accounts caught botting get banned. This project doesn't try to hide
> from detection: input runs at plain, fixed timing. If you point it at the
> real game, use an account you're willing to lose.

![dashboard](docs/dashboard.png)

What it does:

- **Scouts for full collectors.** It reads the available loot and counts
  collectors that look full, then only attacks when loot is worth at least N times
  your army's cost.
- **Tracks loot per hour.** Gold, elixir and dark elixir per hour (net of
  army cost) show on the dashboard and go to `loot_log.csv`.
- **Upgrades walls with excess loot.** When gold or elixir is above your keep
  threshold, it upgrades walls through the builder menu.
- **Switches armies and strategies.** Three presets ship in
  `config.yaml` (collector snipe, edge spread, one-side push). You can add your own.

## Quick start: simulator (no game needed)

```bat
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py --sim
```

Press **Start**. The bot plays a simple stand-in game: a home screen,
matchmaking, random bases with full and empty collectors, battles, results and a
builder menu. It uses the same detection, OCR, taps and decisions it would use
on the real game. Sim battles last seconds, so the per-hour numbers come out
much higher than real ones.

`python main.py --sim --headless 5` runs 5 cycles with no window and prints stats.
`python -m pytest tests` runs the unit tests.

## Setup: Google Play Games for PC

1. **Python 3.10+** from python.org, then the `pip install` above. Nothing
   else is needed for the window control, which uses built-in Windows APIs.
2. **Google Play Games:** install it from play.google.com/googleplaygames,
   install Clash of Clans, and start the game. Run it **windowed, not full
   screen**.
3. **Window:** the bot finds the window whose title contains
   `connection.window_title` ("Clash of Clans"). On start it resizes the window
   so the game picture is exactly `game_size` (1600x900). The Play Games title
   bar, sidebar and any black bars are measured on every start. Play Games
   changes them with the window's state. Only flat black/grey edges count,
   and a result that isn't 16:9 is ignored in favour of the last good one
   (`window_insets.json`). The window is only resized if the size is wrong,
   and it's never moved. If a capture ever shows the sidebar, run
   `python main.py --capture --remeasure` on the home screen.
   If your screen is too small for 1600x900, set `game_size: [1280, 720]`
   (it has to stay 16:9).
4. **Keep the window visible.** Screenshots are copied from the screen, so
   the game can't be minimised, covered, or hanging off the edge of a
   monitor. It can be on any monitor and doesn't need a screen to itself.
   Clicks move your real mouse, so don't use the PC while the bot runs.
5. **Tesseract** (only if you skip digit templates): install it from
   github.com/UB-Mannheim/tesseract/wiki and set `connection.tesseract_cmd`.
6. **Templates:** capture your own (see `templates/README.md`). The bot can't
   recognize anything until you do.
7. **Coordinates:** run `python main.py --capture` on each screen, check the
   points in `cocbot/coords.py` against the screenshot, and fix any that are off.
   You can also override them in `config.yaml` under `coords:`.
8. **Armies:** in `config.yaml`, fill in each army's troop bar slots, counts and
   real cost. Use the army you set in the game. Current versions refill it
   instantly, so the bot doesn't train. If yours still queues training, set
   `battle.quick_train: true` and match `quick_train_slot` to your saved Quick
   Train armies.
9. `python main.py`

**Safety:** the bot only taps on screens it recognises from your templates,
and it refuses any tap near the resource/gem bars or the Shop button, since
those open the Shop. When it can't tell where it is, it stops and saves a
screenshot to `screenshots/stuck_*.png`.

**To stop:** press Stop, or just **move the mouse yourself**. The bot notices
the cursor isn't where it left it and stops, which is easier than catching
the Stop button while it's clicking.

If clicks don't register, the game may be running as administrator. Start
your terminal as administrator too, since Windows blocks input from a normal
process into an elevated window.

### Things that are guesses and need your input

| What | Where | Why |
|---|---|---|
| Dark elixir rows | `cocbot/coords.py` (marked GUESS) | Everything else was measured from real screenshots |
| Window title | `config.yaml` `window_title` | Check that it matches the title Google Play Games actually gives the game window |
| Deployment edge lines | `coords.py` `EDGES` | Measured fully zoomed out. The bot scrolls the wheel down on every base (`battle.zoom_out`). If scrolling doesn't zoom in your Play Games, set `connection.zoom_with_ctrl: true` |
| Troop costs per army | `config.yaml` | Depend on your troop levels |
| All templates | `templates/` | Have to come from your screenshots |
| Training | `battle.quick_train` | Off: current versions refill your army instantly. Turn it on only if yours queues training |
| End-battle point | `coords.py` `end_battle` | Assumes "End Battle" sits bottom-left during a battle |

## How it works

```
main.py ── builds ──> Device (window.py or sim.py)
                      Templates (vision.py)
                      LootTracker (loot.py)
                      Bot (bot.py) ─── runs in its own thread
                      Dashboard (dashboard.py) ─── Tk main thread
```

### Device layer: `window.py`, `sim.py`
Google Play Games has no ADB, so `WindowDevice` works at the Windows level
through `ctypes`:
- **Find:** `EnumWindows` + `GetWindowTextW` find the game window by title.
  Play Games draws its own title bar and sidebar *inside* the client area, and
  sometimes black bars too, so `winmath.detect_insets` measures them. Rows and
  columns at the edges count as chrome when most of their pixels are flat,
  neutral near-black, after stepping over the 1px grey window border. Dark game
  areas like the battle troop bar are tinted, so they don't count. Everything else (screenshots, clicks, `resolution()`) uses
  only the game picture inside. `SetWindowPos` then resizes the window, measures,
  and corrects until the game picture is exactly `game_size`.
- **Capture:** `GetClientRect` + `ClientToScreen` locate the game picture on
  screen. `BitBlt` copies it from the desktop DC into a bitmap, and `GetDIBits`
  writes the pixels straight into a numpy array (BGRA → BGR). Copying from the
  desktop rather than the window works for GPU-rendered games, which is why
  the window has to be visible.
- **Click:** game coordinates are client pixels, so the bot adds the client
  origin, then converts to `SendInput`'s absolute 0..65535 units across the
  whole virtual desktop (so multi-monitor setups with negative coordinates
  work). The click is move → down → up, and a swipe is down, evenly spaced
  moves, then up. Timing is fixed.
- **DPI:** the process declares itself per-monitor DPI aware, so Windows
  display scaling (125%, 150%) doesn't shift clicks.

`SimDevice` has the same methods, so everything above it can't tell the two
apart. This is the seam that makes the bot testable. The pure coordinate maths
is in `winmath.py`, so it gets unit tested on any OS.

### Vision: `vision.py`
- **Template matching:** `cv2.matchTemplate(TM_CCOEFF_NORMED)` gives a 0..1
  similarity map. Every point above `match_threshold` counts as a hit, and
  non-maximum suppression collapses neighbouring hits into one.
- **Digit OCR:** each digit template gets matched inside the number region, then
  overlapping hits from different digits are suppressed (a "3" often also
  matches "8" a little), and what's left is sorted by x and joined. This is
  exact on a fixed game font. Tesseract is the fallback, using a bright-pixel
  threshold and a digits-only whitelist.
- **Resolution:** coordinates and templates are written for 1600x900 and get
  scaled by `actual_width / 1600`.

### State detection: `bot.py`
Every screen has one template that only appears there (`SCREENS`). The bot
takes a screenshot and checks them in order. The order matters because the
scouting screen also shows "End Battle", so "Next" gets checked first.
`go_home()` uses this to recover from any screen: results, battle, popups or
menus.

### Decisions: `scout.py`, `attack.py`
- `evaluate(base, army, settings)` is a pure function. Loot value is
  `gold + elixir + dark × dark_weight`, and the score is loot value ÷ army cost.
  A base has to pass every minimum (loot, full collectors, score). The reason
  for each skip shows on the dashboard.
- Strategies turn the army and the collector positions into a list of
  `DropStep(slot, [(point, count)], pause)`:
  - `collector_snipe` projects each full collector onto the nearest map edge
    (closest point on a segment) and drops small groups there.
  - `edge_spread` spreads every troop evenly around all four edges.
  - `one_side` picks the edge nearest to most full collectors and drops tanks,
    then support, then damage, then cleanup on the other edges.

  Planning and execution are separate, so strategies can be unit tested without a device.

### Bot to dashboard communication
| Direction | Mechanism |
|---|---|
| Bot → UI: status and log lines | `queue.Queue`. The UI drains it every 500 ms with `root.after`, because Tk can only be touched from the main thread |
| Bot → UI: stats | `LootTracker` guarded by a lock. The UI reads `per_hour()` on each poll |
| UI → Bot: settings | Shared `cfg` dict plus `cfg_lock`. The bot takes a snapshot each cycle, so changes apply on the next base |
| UI → Bot: stop | `threading.Event`. Every wait uses `stop.wait(seconds)`, so Stop takes effect within one step |

### Loot per hour
Time only counts while the bot is running, so pausing doesn't lower the
rate. Net loot is what you won from battle results minus army cost. Wall
spending is tracked separately (measured as the storage change around each
upgrade), because it's an investment, not a loss.

## Adding an army

```yaml
- name: Dragon spam
  quick_train_slot: 3
  strategy: one_side
  cost_elixir: 400000
  troops:
    - {slot: 0, count: 10, role: main}
    - {slot: 1, count: 4, role: support}
```
Roles control drop order: `tank` → `support` → `main` → `cleanup`. To add a
new strategy, write a `plan_*` function in `attack.py` and register it in
`STRATEGIES` and `config.VALID_STRATEGIES`.

## Files

```
main.py              entry point and CLI flags
config.yaml          settings and army presets
cocbot/window.py     Google Play Games window capture and mouse input
cocbot/winmath.py    window coordinate maths
cocbot/sim.py        simulator and its templates
cocbot/vision.py     template matching and OCR
cocbot/coords.py     screen coordinates (guesses, check these)
cocbot/scout.py      base evaluation
cocbot/attack.py     strategies and deployment
cocbot/walls.py      wall upgrades
cocbot/loot.py       loot tracking
cocbot/bot.py        state machine and thread
cocbot/dashboard.py  Tk dashboard
templates/           your captured templates (see README inside)
tests/               unit tests (run against the simulator)
```
