# cocbot

A farming bot for Clash of Clans running in BlueStacks 5 on Windows, plus a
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

## Quick start: simulator (no BlueStacks needed)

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

## Setup: BlueStacks 5

1. **Python 3.10+** from python.org, then the `pip install` above.
2. **BlueStacks:** go to Settings > Display and set **1600x900** landscape.
   Then go to Settings > Advanced and turn on **Android Debug Bridge**, and note the
   address (usually `127.0.0.1:5555`).
3. **ADB:** BlueStacks ships `HD-Adb.exe` in its install folder. Put that path
   (or Google platform-tools `adb.exe`) in `config.yaml` under `connection.adb_path`.
4. **Tesseract** (only if you skip digit templates): install it from
   github.com/UB-Mannheim/tesseract/wiki and set `connection.tesseract_cmd`.
5. **Templates:** capture your own (see `templates/README.md`). The bot can't
   recognize anything until you do.
6. **Coordinates:** run `python main.py --capture` on each screen, check the
   points in `cocbot/coords.py` against the screenshot, and fix any that are off.
   You can also override them in `config.yaml` under `coords:`.
7. **Quick Train:** in the game, save your armies as Quick Train Army 1/2/3 and
   match them to `quick_train_slot` in `config.yaml`. Fill in each army's
   troop bar slots, counts and real cost.
8. `python main.py`

### Things that are guesses and need your input

| What | Where | Why |
|---|---|---|
| Every tap point and OCR region | `cocbot/coords.py` | Estimated for 1600x900 but never checked against a real screen |
| Deployment edge lines | `coords.py` `EDGES` | Depend on zoom. Zoom fully out before starting |
| Troop costs per army | `config.yaml` | Depend on your troop levels |
| All templates | `templates/` | Have to come from your screenshots |
| Training time | `battle.train_wait` | Set it if your army isn't ready right after Quick Train |
| End-battle point | `coords.py` `end_battle` | Assumes "End Battle" sits bottom-left during a battle |

## How it works

```
main.py ── builds ──> Device (adb.py or sim.py)
                      Templates (vision.py)
                      LootTracker (loot.py)
                      Bot (bot.py) ─── runs in its own thread
                      Dashboard (dashboard.py) ─── Tk main thread
```

### Device layer: `adb.py`, `sim.py`
`Device` wraps the adb CLI: `exec-out screencap -p` returns a PNG that gets
decoded straight into a numpy array (no file round trip), and
`shell input tap/swipe` handles input. `SimDevice` has the same five methods,
so everything above it can't tell the two apart. This is the seam that makes
the bot testable.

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
cocbot/adb.py        BlueStacks over ADB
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
