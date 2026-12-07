# cocbot

A farming bot for Clash of Clans running in Google Play Games for PC on Windows, plus a
built-in simulator so you can develop and test the whole thing without the game.

> **Heads up:** automating Clash of Clans breaks Supercell's Terms of Service,
> and accounts caught botting get banned. This project doesn't try to hide
> from detection: input runs at plain, fixed timing. If you point it at the
> real game, use an account you're willing to lose.

![dashboard](docs/dashboard.png)

What it does:

- **Scouts for loot.** It reads the available loot on each base and only
  attacks when gold, elixir and dark elixir are all above your minimums.
- **Tracks loot per hour.** Gold, elixir and dark elixir won per hour show on
  the dashboard and go to `loot_log.csv`.
- **Upgrades walls with excess loot.** When gold or elixir is above your keep
  threshold, it upgrades walls through the builder menu.
- **Army maker on the dashboard.** Pick an army to edit, or press New or Copy: set its
  name, strategy, side and troops (slot, count, role, and a name of your own), then
  Save army. It's written to config.yaml, and the Army box in Settings picks which one
  attacks. Spell delay/depth and spacing settings from config.yaml are kept.
- **Shows everything on one big dashboard.** Loot per hour, every
  attack (side, loot available and won, star, how long it took), walls (done, gold vs
  elixir, walls left and an estimated finish), search stats, where the time goes, an
  auto-stop countdown, lifetime totals across runs (`stats_lifetime.json`) and a coloured
  log. Nothing on it needs clicking while the bot runs (moving the mouse stops the bot).
- **Phone view.** The same stats at `http://<your PC>:8765` on any phone on
  the same home network (the PC can be on Ethernet). Away from home, install Tailscale
  (free) on the PC and the phone and sign in to the same account on both: the dashboard
  then shows the PC's Tailscale address, which works on mobile data and stays private
  to your devices. The address shows at the top of the dashboard. Windows may ask once
  whether Python can use the network: allow it on private networks. Set
  `dashboard: {phone_port: 0}` in config.yaml to turn it off, or another number to move it.
  Over Tailscale the page also has a **Start/Stop** button (it works like the PC's button).
  Only your Tailscale devices and the PC itself get it: other devices on the home Wi-Fi
  see the stats only, and no website can press it for you. `dashboard: {phone_controls:
  false}` removes it.
- **Done alert on your phone.** When the bot stops by itself (a stop_after limit, no walls
  left) or gets stuck, it sends a notification through [ntfy](https://ntfy.sh), a free
  app with no account needed. Pressing Stop yourself sends nothing. To set it up:
  1. Install the **ntfy** app on the phone (App Store / Google Play).
  2. In the app, tap **+** and subscribe to a topic name that's hard to guess, such as
     `cocbot-7f3k9q2x`. Anyone who knows the name can read the alerts, so don't use
     plain `cocbot`.
  3. Add the same name to config.yaml and restart the bot:
     ```yaml
     notify:
       ntfy_topic: cocbot-7f3k9q2x
     ```
  The alert says why it stopped plus the run's attacks, loot and walls. With no topic set,
  nothing is sent.
- **Switches armies and strategies.** Three presets ship in
  `config.yaml` (two edge spreads and a one-side push). You can add your own.

## Quick start: simulator (no game needed)

```bat
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py --sim
```

Press **Start**. The bot plays a simple stand-in game: a home screen,
matchmaking, random bases, battles, results and a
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
   `connection.window_title` ("Clash of Clans"). The window can be any size
   (maximised is fine): screenshots are scaled to `game_size` (1600x900) and
   clicks scaled back. It's left alone unless you set
   `connection.resize_window: true`, which resizes it so the game picture is
   exactly `game_size` (never while maximised). The Play Games title
   bar, sidebar and any black bars are measured fresh every time you run
   `python main.py` (the same as `--capture --remeasure`), so have the game on
   the home screen when you start it. Play Games changes them with the
   window's state. Only flat black/grey edges count. Pressing Start measures
   again, and so does a screen the bot doesn't recognise, once, before it
   stops; those two keep the last good result (`window_insets.json`) when the
   new one isn't 16:9. The window is never moved.
   **The game has to be 16:9.** Play Games picks the game's shape from your
   *main display* when the game starts, and never changes it after: on a
   16:9 monitor that's 16:9, but on a 3:2 laptop screen (2736x1824, Surface)
   or a 16:10 one the game is 3:2 or 16:10, and resizing the window only adds
   black bars. The bot then logs "not 16:9". Fix: set the main display to a
   16:9 resolution (Settings > System > Display, e.g. 1920x1080), quit Play
   Games fully (tray icon > Quit), start Clash of Clans, then set the display
   back; the game keeps its 16:9 shape until it's restarted.
4. **Keep the window visible.** Screenshots are copied from the screen, so
   the game can't be minimised, covered, or hanging off the edge of a
   monitor. It can be on any monitor and doesn't need a screen to itself.
   Clicks move your real mouse, so don't use the PC while the bot runs.
5. **Tesseract** (only if you skip digit templates): install it from
   github.com/UB-Mannheim/tesseract/wiki and set `connection.tesseract_cmd`.
6. **Templates:** they ship in `templates/` (cut from logan's 1600x900 screenshots),
   so a fresh clone runs. Replace one with your own crop only if it stops matching
   (see `templates/README.md`).
7. **Coordinates:** run `python main.py --capture` on each screen, check the
   points in `cocbot/coords.py` against the screenshot, and fix any that are off.
   You can also override them in `config.yaml` under `coords:`.
8. **Armies:** in `config.yaml` (or the dashboard's army maker), fill in each army's
   troop bar slots, counts and roles. Use the army you set in the game. Current versions refill it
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
| All templates | `templates/` | Shipped from logan's screenshots; recapture one if it stops matching |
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
  only the game picture inside, scaled to `game_size`. With `resize_window: true`,
  `SetWindowPos` resizes the window, measures, and corrects until the game picture
  is exactly `game_size`.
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
- `evaluate(base, settings)` is a pure function: a base has to pass every
  loot minimum (gold, elixir, dark). The reason for each skip shows on the dashboard.
- Strategies turn the army into a list of `DropStep(slot, [(point, count)], pause)`:
  - `edge_spread` spreads every troop evenly around all four edges.
  - `one_side` drops tanks, siege, support, damage and heroes on the army's `side`
    (default `bottom_left`, or `rotate` or `random`), then cleanup on the other edges, then spells.

  Planning and execution are separate, so strategies can be unit tested without a device.

### Bot to dashboard communication
| Direction | Mechanism |
|---|---|
| Bot → UI: status, log lines, stats | `LootTracker` guarded by a lock keeps them all. `bot.snapshot()` returns them (plus the auto-stop countdown) as one dict; the UI redraws from it every second with `root.after`, because Tk can only be touched from the main thread |
| Bot → phone | `web.py` serves a read-only page and `bot.snapshot()` as `/api/stats` on the local network |
| UI → Bot: settings | Shared `cfg` dict plus `cfg_lock`. The bot takes a snapshot each cycle, so changes apply on the next base |
| UI → Bot: stop | `threading.Event`. Every wait uses `stop.wait(seconds)`, so Stop takes effect within one step |

### Loot per hour
To check a wrong "Won" line, add this to config.yaml. Each results screen is then saved
to `screenshots/results/` (the last 30), with what was read in the file name:

```yaml
debug:
  save_results: true
```

Debug screenshots of walls problems (`screenshots/walls_*.png`) and of an unreadable
results screen are off by default too. Turn them on to send in a bug report:

```yaml
debug:
  screenshots: true
```

A `stuck_*.png` is still always saved when the bot stops because it doesn't recognise
the screen.

Time only counts while the bot is running, so pausing doesn't lower the
rate. Loot is what you won from battle results (training is free). Wall
spending is tracked separately (measured as the storage change around each
upgrade), because it's an investment, not a loss.

## Adding an army

```yaml
- name: Dragon push
  quick_train_slot: 3
  strategy: one_side
  side: random                 # any edge each attack (rotate goes round in order, or a fixed edge)
  spacing: [0.02, 0.05]        # damage troops: a spot each, 2-5% of the edge apart (default)
  spell_depth: [0.60, 0.75]    # first spell type lands 60-75% of the way to the centre (default)
  spell_depth_step: [0.12, 0.18]  # each later type (freeze after rage) this much deeper (default)
  hero_spacing: [0.05, 0.10]   # heroes: a spot each, 5-10% of the edge apart (default)
  drop_areas:                  # optional: change any role's stretch of the edge (see below)
    main: [0.15, 0.85]
  troops:                      # slot = position in the battle bar, 0 = leftmost
    - {slot: 0, count: 12, role: main}     # balloons
    - {slot: 1, count: 12, role: main}     # dragons
    - {slot: 2, count: 1, role: siege}
    - {slot: 3, count: 1, role: hero}      # king
    - {slot: 4, count: 1, role: hero}      # queen
    - {slot: 5, count: 1, role: hero}      # warden
    - {slot: 6, count: 1, role: hero}      # champion
    - {slot: 7, count: 4, role: spell}     # rage
    - {slot: 8, count: 3, role: spell}     # freeze
```
Roles set the drop order: `tank` → `siege` → `support` → `main` → `hero` →
`cleanup` → `spell`.
- **Drop areas** (one_side): each role drops on its own stretch of the attacked edge,
  given as shares of the edge's length (0 = one end, 1 = the other). Defaults:
  `tank` 0.35-0.65 (three spots), `siege` 0.45-0.55 (a random spot), `support`
  0.40-0.60, `main` 0.15-0.85, `hero` 0.30-0.70. `cleanup` uses the other edges and
  spells keep their own spread. Change any of them per army with `drop_areas:`. No
  stretch reaches the edge's very ends: the bottom-right edge ends under the Shop
  button, which the bot never taps. If a drop spot still lands in a no-tap zone, it's
  moved a few pixels toward the base, or skipped, instead of stopping the bot.
- **Heroes** each drop where the troops go in, on their own spot a random
  `hero_spacing` apart (one_side; with edge_spread each hero gets its own edge). About a second later the bot taps
  their card again, which fires the ability right away (`battle.hero_ability_after`,
  default 1.0 s).
- **Damage troops** (`main`, one_side) each get their own spot in their stretch, around
  its middle, a random `spacing` apart (default 2-5% of the edge's length, new gaps
  every attack). With more troops than fit, the extra ones share the spots.
- **Spells** are cast a few seconds after the troops (`delay`, default 4 s per spell
  type), a little way into the base from the attacked edge. The first spell type lands
  at a random depth in `spell_depth` (0 is the edge, 1 is the centre; default 60-75%),
  and each later type a random `spell_depth_step` deeper (default 0.12-0.18), so freezes
  listed after rage always land past the rages. All of it is picked again every attack.
  Each spell gets its own spot across the lane (the first type over 70% of the lane's
  width, each later type 0.25 narrower), nudged a little at random so the spots don't
  sit in a straight line. Override the depth per spell
  like this: `{slot: 8, count: 3, role: spell, delay: 6, depth: 0.5}`. The bot doesn't
  read the base, so spells go where the troops walk in.
- **Drop order:** roles go in the order above; within a role, the army's rows drop top
  to bottom. In the dashboard's army maker, ▲▼ move a row. `slot` is always the card's
  place in the game's troop bar (0 = leftmost), whatever the row order.
- **Dragging:** troops are dropped by dragging, not one tap each: the bot presses on the
  first spot, holds `battle.drag_hold` seconds (default 0.5) so the troops start coming
  out, drags through the rest of the troop's spots, holds `battle.drag_end_hold`
  (default 0.3) on the last one and lets go. The drag takes about `tap_interval` per unit
  (random, like the taps). Spots on another edge get a drag of their own (the button is
  let go in between, never dragged across the base). Every point of a drag is checked:
  on the battlefield and outside the gem/Shop no-tap zones, moved toward the base if it
  isn't, and the drag never starts on a point that isn't safe. Spells, heroes and other
  single units are still tapped. `battle: {drag: false}` goes back to tapping each unit.
  If troops are left over after a drag, raise `drag_end_hold`; if too many bunch up on
  the first spot, lower `drag_hold`.
- **Detect army:** pick **Detect (troop bar)** in the Army box instead of a preset and the
  bot uses whatever army is in the game: before each attack it reads the troop bar
  (troops, siege machine, heroes, spells), drags each troop along its spots like a preset
  army, then taps whatever is left on the card until it goes grey. Nothing to keep up to
  date when army camps grow. Heroes fire their ability as usual; spells land inside the
  base. Strategy and side come from `detect_army` in config.yaml (default
  `{strategy: one_side, side: random}`). If no troop bar is found, the bot stops with a
  screenshot rather than guess. Presets work exactly as before.
- **Troop bar reading (off by default):** `battle: {read_troop_bar: true}` makes the
  bot read the troop bar before dropping (where each card is, its kind, whether it's
  grey) and fit the army to it; `drop_until_empty: true` then also keeps dropping each
  card until it goes grey (taps only). Both are off: the army's slots and counts are used.
- **Tap interval:** after each drop tap the bot waits a random time in
  `battle.tap_interval` (default `[0.1, 0.2]` seconds). Set it to one number, such as
  `0.08`, for a fixed, fast drop. Each drop spot shows in the log as `drop N at x,y`.
- `spacing`, `spell_depth`, `spell_depth_step` and `hero_spacing` take `[low, high]` for a random value each attack, or one
  number to keep it fixed.
- **`side: rotate`** (one_side) attacks from bottom left, top left, top right, then
  bottom right, then starts over. **`side: random`** picks any of the four each attack.

To add a new strategy, write a `plan_*` function in `attack.py` and register it in
`STRATEGIES` and `config.VALID_STRATEGIES`.

## Walls

```yaml
walls:
  resource: alternate   # gold | elixir | both (gold first) | alternate (gold, elixir, gold...)
  stop_when_done: true  # stop the bot once no Wall row shows in the builder menu 3 times in a row
  fill_when_done: true  # ...but first keep farming until the gold and elixir storages are full
```
To stop on its own, set a limit (0 = keep going). Both count from each press of
Start and can also be set on the dashboard:

```yaml
stop_after:
  walls: 50      # stop once this many walls are upgraded
  minutes: 120   # stop after this long; an attack under way finishes first
```

`alternate` and `both` skip a resource the wall's price would push below its
`keep_` amount. The builder menu only lists things that can still be upgraded,
so if there's no Wall row 3 times in a row, every wall is maxed for this Town Hall.
That's never concluded while the last Wall row the bot read still showed 10 or more
walls ("Wall x 259"): a missed row then just means it tries again next pass.
The bot then keeps farming with no more wall passes and stops once the gold and
elixir storages are full, so they're topped up for the next Town Hall. It can't see
the storages' capacity, so a storage counts as full when an attack won at least
50 000 of it but it grew by less than a fifth of that, twice in a row. Set
`fill_when_done: false` to stop right away instead.
The bot scrolls the whole list for it, first up to the top and then down to the end: the
game reopens the list wherever it was left, and when neither resource covers a wall it
moves the Wall row down under "Other upgrades". A miss right after an upgrade (the panel
stays open then) gets a second look in a freshly opened panel before it counts.

## Scheduled runs

Farm for a while, rest for a while, and stop at a set time. On the dashboard: Farm min,
Rest min and Stop at (both village tabs show the same boxes).

```yaml
schedule:
  farm_minutes: 120   # farm this long, then rest. 0 = no rests
  rest_minutes: 30    # rest this long
  stop_at: "23:30"    # stop at this local time (24 h clock). "" = never
```

A rest starts between steps, so an attack under way finishes first. The bot goes to the
home screen and leaves the game alone; rest time doesn't count toward loot/hr. The game
disconnects after a few idle minutes ("Anyone there?"), so after a rest the bot presses
RELOAD GAME (`btn_reload.png`, cut from your screenshots) and waits up to 90 s for the
village to load. A stop time earlier than when you press Start means tomorrow.
`stop_after: minutes` still counts from Start, rests included.

## Building, hero and lab upgrades

The **Upgrades** tab on the dashboard has two queues: buildings and heroes, and the lab's
troops and spells. Add the upgrades you want on the right, in order, and tick "Do the
upgrades in these queues between attacks". Each entry is one upgrade: once it's started
it comes off the queue (and config.yaml). Add a name twice for two of them (two Cannons,
or one Cannon two levels). Nothing that isn't queued is ever upgraded.

Between attacks the bot opens Buildings & Heroes, reads how many builders are free (the
"4/6" tab) and the time left on each upgrade under way (the green rows at the top), and
while a builder is free it starts the first upgrade in the queue whose price isn't red
(a later one goes first while the top one costs more than there is). The lab works the same through its Army Upgrades tab. It only opens the menu when a
builder (or the lab) should be free, when it's saving for something, or every
`check_minutes`.

Safety: a row is only tapped when its name matches one cut from your screenshots
(`templates/names/`); the dialog's title must name that same building ("Upgrade Mortar to
Level 16?"); only the green Confirm (gold, elixir or dark elixir) is pressed, never the
Hammer/Book Confirm beside it, never a blue Hammer Upgrade button, never a red price, and
never the gem-priced "Builder's Hut New" row.

New buildings: after a Town Hall upgrade the list has rows with a green name and "New"
under it. While a builder is free the bot taps one, lets the game put it on a free spot,
and presses the green check. It only places rows paid with gold or elixir (never gems,
so never the Builder's Hut), and it presses the red X instead if the check is grey (no
room anywhere). The gem "Finish Now" button that shows afterwards is never tapped. Walls
keep offering the next one after the first: the bot places one and cancels the rest.
Turn it off with `place_new: false` or the checkbox on the Upgrades tab.

Planning around the builders:
- **Saving loot**: a builder is free but the top wanted upgrade costs more than there is,
  so walls wait (unless a storage is full) and the loot goes to that upgrade.
- **Resting**: the gold and elixir storages are full once upgrades and walls have had
  their go, so another attack brings nothing home. The bot rests until the first busy
  builder is free (at most `max_rest_minutes`), then upgrades and farms again. With the
  queue done and the storages full it rests `max_rest_minutes` at a time. This works with
  upgrades off too; turn it off with `rest_when_full: false`. Dark elixir isn't looked
  at.

```yaml
upgrades:
  enabled: false
  builders: [town_hall, archer_queen, mortar]   # names from templates/names/, in order
  lab: [rage_spell, golem]
  check_minutes: 30
  place_new: true      # place New buildings after a Town Hall upgrade
  save_loot: true
  rest_when_full: true
  max_rest_minutes: 180
```

Only names the bot has a picture of can be picked. To add one, send a screenshot of the
list with that row in it.

## Builder base mode

Start the bot on the **builder base** and it farms the builder base; start it in the
village and it farms the village. It never takes the boat between them: it looks at
which village is on screen at the start of each cycle. Try it without the game with
`python main.py --sim --builder`.

Each builder base attack:

1. **Battle** (crossed axes) -> **Find Now!** in the Start Attack window.
2. Zooms all the way out (before each stage's drop), then drops **every troop card in
   colour** in the troop bar, so the army is whatever you set in the game: no army preset
   needed. All cards go on one random side, each a random `spacing` apart. The camera sits
   differently on each map, so the edge of the deployable ground moves around the screen:
   the hero (your tank) goes first, starting near the screen's edge and walking in 35 px at
   a time until it lands (the "Battle starts in" countdown goes away), and the troops go at
   that distance (starting 50 px further out, and going again a bit further in if they
   don't land). With no countdown to go by, the first troop finds the edge instead and the
   hero goes last onto a spot a troop landed on. Cards set to **Red line** go just outside the red no-deploy line
   instead. If the "Battle starts in" countdown is still up after all that (nothing landed),
   it tries another side, and if they still don't land it saves the screen to
   `screenshots/bb_drop_missed.png`. Each card's ability fires
   when you set it (see below).
3. When **stage 2** starts ("Battle starts in" shows again), it drops the cards that
   are left (the hero and the new cards), then taps every other card too, grey ones
   included, in case the game lets it go down again. For 8 s after each stage's drop it
   keeps dropping any card that comes up in colour late.
4. Ends the battle once the **Overall Damage %** hasn't gone up for `stall_seconds`
   (default 10; 10 s more before the stage's first damage, while troops walk in; never
   while "Battle starts in" shows). Otherwise it waits for the results (the game ends
   the battle once every troop is down).
5. Reads the **gold and trophies** and presses Return Home.

Every `cart_every_minutes` (default 30) it also opens the **Elixir Cart** before an
attack and presses Collect when the button is green. The cart fills with defense
rewards (elixir for your village, up to 1.6M; the lower other players score on your
builder base, the more), so collecting it feeds the village walls. A grey Collect button
means it's empty and nothing is tapped. The elixir collected is read off the window and shown on the dashboard. The cart is only in view zoomed all the way
out and scrolled up, so when it isn't found the bot zooms out, drags the view up and
looks again; still nothing, and it's skipped until next time. A miss logs how close the
best match came and keeps that screen as `screenshots/cart_not_found.png`, to send in.

**Walls** (Builder base tab, or `builder_base.walls`): between attacks the bot opens the
builder base's Buildings & Heroes list (the "1/3" builders button), taps the cheapest Wall
row, presses Upgrade and confirms, paying with builder base gold or elixir above the keep
amounts (default 1,000,000 each). A red price (not enough) is never confirmed. Its
templates (`bb_builder_window`, `bb_wall_entry`, `bb_upgrade_window`, `bb_dialog_wall`,
`bb_btn_confirm`) ship in `templates/`.

There is no scouting on the builder base. Builder base gold is counted
apart from the village's: on the builder base the dashboard shows BB gold per hour,
Elixir Cart elixir per hour, and attacks per hour with the trophies, and the per-hour rates only count time spent in that mode.

The dashboard has a **Home village** tab and a **Builder base** tab, each with its own
stats and settings; while the bot runs, the tab follows the village it's farming.

**Troop abilities** (Builder base tab, or `builder_base.abilities`): for each troop bar
card (0 = the hero, then the troop cards left to right), when to tap its card again to
fire its ability: Never, On deploy, After N s, Every N s, or At first star (when the
first gold star lights up in the Overall Damage panel, bottom right). By default the hero fires every 6 s and the rest never.

**Drop spot** (the last box on each card's row, or `builder_base.placement`): **Map edge**
drops the card at the edge of the map (good for Night Witches); **Red line** drops it just
outside the red no-deploy line around the base (good for Baby Dragons). Every card starts
on Map edge. When the red line isn't on screen, every card uses the map edge.

```yaml
builder_base:
  spacing: [0.06, 0.14]    # gap between drop spots, as a share of the edge (random)
  wait_after_deploy: 200   # end the battle after this long at the latest
  stall_seconds: 10        # end it once the damage % hasn't gone up this long (0 = never)
  max_seconds: 240         # wait this long at most for the results screen
  cart_every_minutes: 30   # open the Elixir Cart this often (0 = never)
  walls: {enabled: true, resource: both, keep_gold: 1000000, keep_elixir: 1000000,
          max_per_cycle: 5}
  abilities:               # card: when (never | deploy | after | every | star) [+ seconds]
    0: {when: every, seconds: 6}
    1: {when: deploy}
    2: {when: after, seconds: 5}
  placement:               # card: edge | red_line (cards not listed: edge)
    3: red_line
```

The builder base templates (`bb_*.png`) ship in `templates/`, cut from screenshots at
1600x900.

## Files

```
main.py              entry point and CLI flags
config.yaml          settings and army presets
cocbot/builder.py    builder base mode: Find Now, drop every card, stage 2, results
cocbot/window.py     Google Play Games window capture and mouse input
cocbot/winmath.py    window coordinate maths
cocbot/sim.py        simulator and its templates
cocbot/vision.py     template matching and OCR
cocbot/coords.py     screen coordinates (guesses, check these)
cocbot/scout.py      base evaluation
cocbot/attack.py     strategies and deployment
cocbot/walls.py      wall upgrades
cocbot/loot.py       loot tracking and dashboard stats
cocbot/bot.py        state machine and thread
cocbot/dashboard.py  Tk dashboard
cocbot/web.py        phone view (read-only page on the local network)
templates/           the templates the bot matches (see README inside)
tests/               unit tests (run against the simulator)
```
