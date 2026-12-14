import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cocbot import attack, sim, vision  # noqa: E402
from cocbot.config import Army, TroopDrop, load  # noqa: E402
from cocbot.coords import Coords  # noqa: E402
from cocbot.loot import Loot, LootTracker  # noqa: E402
from cocbot.scout import BaseInfo, evaluate, read_base  # noqa: E402
from cocbot.walls import resources_to_use  # noqa: E402

SETTINGS = {"min_gold": 200_000, "min_elixir": 200_000, "min_dark": 1000}


@pytest.fixture(scope="module")
def templates(tmp_path_factory):
    return vision.Templates(sim.make_templates(tmp_path_factory.mktemp("tpl")))


def test_config_loads():
    cfg = load()
    assert cfg["_armies"] and all(a.strategy in attack.STRATEGIES for a in cfg["_armies"])


def test_evaluate_accepts_good_base():
    assert evaluate(BaseInfo(400_000, 400_000, 3000), SETTINGS).attack


@pytest.mark.parametrize("base,word", [
    (BaseInfo(100_000, 400_000, 3000), "gold"),
    (BaseInfo(400_000, 100_000, 3000), "elixir"),
    (BaseInfo(400_000, 400_000, 500), "dark"),
])
def test_evaluate_rejects(base, word):
    v = evaluate(base, SETTINGS)
    assert not v.attack and word in v.reason


def test_old_cost_and_collector_settings_are_dropped(tmp_path):
    import yaml
    from cocbot.config import save
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump({
        "scouting": {"min_gold": 1, "min_full_collectors": 3, "min_loot_to_cost": 4.0,
                     "dark_weight": 100},
        "armies": [{"name": "a", "strategy": "collector_snipe", "cost_elixir": 60000,
                    "cost_dark": 0, "troops": []}]}))
    cfg = load(p)
    assert cfg["_armies"][0].strategy == "edge_spread"
    save(cfg, p)
    text = p.read_text()
    assert "cost" not in text and "collector" not in text and "dark_weight" not in text


def test_loot_tracker_rate_ignores_paused_time():
    now = [0.0]
    t = LootTracker(clock=lambda: now[0])
    t.start(); now[0] = 1800; t.pause()          # 30 min running
    now[0] = 9999                                 # paused time should not count
    t.record_attack(Loot(500_000, 300_000, 2000))
    assert t.per_hour() == Loot(1_000_000, 600_000, 4000)


def test_split_and_spread_drop_every_unit():
    assert attack.split(10, 3) == [4, 3, 3]
    c = Coords()
    for strat in attack.STRATEGIES:
        army = Army("a", 1, strat, troops=[TroopDrop(0, 37, "tank"), TroopDrop(1, 53, "main"),
                                          TroopDrop(2, 11, "cleanup")])
        steps = attack.plan_attack(army, c)
        assert sum(n for s in steps for _, n in s.drops) == 101
        assert steps[0].slot == 0  # tanks go first


def test_drop_points_avoid_troop_bar():
    c = Coords()
    army = Army("a", 1, "edge_spread", troops=[TroopDrop(0, 200, "main")])
    for s in attack.plan_attack(army, c):
        for (x, y), _ in s.drops:
            assert y < 785


def test_walls_resource_choice():
    w = {"resource": "both", "keep_gold": 1000, "keep_elixir": 1000}
    assert resources_to_use(2000, 500, w) == ["gold"]
    assert resources_to_use(2000, 2000, dict(w, resource="elixir")) == ["elixir"]


def test_vision_reads_sim_bases(templates):
    d, c = sim.SimDevice(seed=7), Coords()
    d.tap(*c.p("attack_button")); d.tap(*c.p("find_match"))
    for _ in range(15):
        info = read_base(d.screenshot(), c, templates)
        assert (info.gold, info.elixir, info.dark) == (d.base.gold, d.base.elixir, d.base.dark)
        d.tap(*c.p("next_base"))


def test_digit_ocr_numbers(templates):
    import numpy as np
    for n in [0, 7, 10, 1_000_001, 987_654, 12_345_678]:
        img = np.full((60, 260, 3), sim.NUM_BG, np.uint8)
        import cv2
        cv2.putText(img, sim.fmt(n), (6, 40), sim.FONT, 1.0, (255, 255, 255), 2, cv2.LINE_AA)
        assert vision.read_digits(img, templates) == n


def test_client_to_screen_offsets_and_clamps():
    from cocbot.winmath import client_to_screen
    assert client_to_screen(100, 50, 300, 200, 1600, 900) == (400, 250)
    assert client_to_screen(-5, 2000, 300, 200, 1600, 900) == (300, 1099)


def test_to_absolute_covers_virtual_desktop():
    from cocbot.winmath import to_absolute
    assert to_absolute(0, 0, 0, 0, 1920, 1080) == (0, 0)
    assert to_absolute(1919, 1079, 0, 0, 1920, 1080) == (65535, 65535)
    # second monitor to the left of the main one: negative origin
    assert to_absolute(-1920, 0, -1920, 0, 3840, 1080) == (0, 0)


def _play_games_frame(game=(60, 160, 90)):
    """A stand-in for the Google Play Games window: grey border, dark title bar and sidebar."""
    import numpy as np
    img = np.full((910, 1610, 3), 20, np.uint8)
    img[0, :] = img[:, 0] = 76                         # 1px window border
    img[39:, 64:] = game                               # game picture
    img[5:30, 100:400] = 230                           # title text
    for y in range(100, 900, 70):                      # sidebar icons
        img[y:y + 20, 20:44] = 200
    img[400:420, 300:340] = 10                         # some dark pixels inside the game
    return img


def test_detect_insets_finds_play_games_chrome():
    from cocbot.winmath import detect_insets
    assert detect_insets(_play_games_frame()) == (64, 39, 0, 0)


def test_detect_insets_steps_over_a_2px_tinted_border():
    """Laptop at 200% scaling: the window border is 2px of warm grey, not 1px."""
    from cocbot.winmath import detect_insets
    img = _play_games_frame()
    img[:2, :] = img[:, :2] = (41, 35, 31)
    assert detect_insets(img) == (64, 39, 0, 0)
    img[:3, :] = img[:, :3] = (41, 35, 31)
    assert detect_insets(img) == (64, 39, 0, 0)


def test_detect_insets_without_chrome_and_on_dark_screens():
    import numpy as np
    from cocbot.winmath import detect_insets
    assert detect_insets(np.full((900, 1600, 3), (60, 160, 90), np.uint8)) == (0, 0, 0, 0)
    l, t, r, b = detect_insets(np.zeros((900, 1600, 3), np.uint8))
    assert l <= 400 and t <= 225   # an all-black screen can't swallow the whole picture


def test_detect_insets_letterbox_counts_but_tinted_dark_bar_does_not():
    import numpy as np
    from cocbot.winmath import detect_insets
    img = _play_games_frame()
    img[-13:, 64:] = 0                                  # flat black letterbox bar at the bottom
    assert detect_insets(img) == (64, 39, 0, 13)
    game = np.full((900, 1600, 3), (60, 160, 90), np.uint8)
    game[760:, :] = (14, 30, 18)                        # translucent troop bar over grass: tinted
    assert detect_insets(game) == (0, 0, 0, 0)


def test_detect_insets_on_a_3_2_game_in_a_16_9_window():
    """Laptop case: Play Games started the game at 3:2, then the window was made 16:9."""
    import numpy as np
    from cocbot.winmath import aspect_name, detect_insets
    img = _play_games_frame()                           # 1610x910, chrome 64 left / 39 top
    img[39:, 64:300] = 0                                # black bar left of the game
    img[39:, 300:] = (60, 160, 90)                      # 1310x871 game picture: about 3:2
    l, t, r, b = detect_insets(img)
    assert (l, t, r, b) == (300, 39, 0, 0)
    gw, gh = 1610 - l - r, 910 - t - b
    assert not 1.75 <= gw / gh <= 1.805                 # rejected as not 16:9
    assert aspect_name(gw, gh) == "3:2"


def test_aspect_names():
    from cocbot.winmath import aspect_name
    assert aspect_name(1600, 900) == "16:9"
    assert aspect_name(2736, 1824) == "3:2"
    assert aspect_name(1920, 1200) == "16:10"
    assert aspect_name(1000, 610) == "1.64:1"


def test_bot_surrenders_mid_battle_through_the_dialog(templates):
    import queue
    import threading
    from cocbot import config as cfgmod
    from cocbot.bot import Bot
    cfg = load()
    cfg["battle"].update(wait_after_deploy=1, max_seconds=10)
    cfg["walls"]["enabled"] = False
    dev = sim.SimDevice(seed=2, battle_seconds=999)   # battle never ends on its own
    tracker = LootTracker()
    bot = Bot(dev, cfg, templates, tracker, queue.Queue(), threading.Lock())
    army = cfgmod.active_army(cfg)
    bot.go_home()
    base = bot.find_target(army)
    bot.fight(army, base)
    assert tracker.attacks == 1 and dev.state == "home"


def _bot(templates, dev):
    import queue
    import threading
    from cocbot.bot import Bot
    bot = Bot(dev, load(), templates, LootTracker(), queue.Queue(), threading.Lock())
    return bot


def test_guard_refuses_taps_on_gems_and_shop(templates):
    from cocbot.bot import UnsafeTap
    bot = _bot(templates, sim.SimDevice(seed=1))
    for point in [(1400, 150), (1472, 122), (1535, 453)]:   # gem bar, old blind close, Shop
        with pytest.raises(UnsafeTap):
            bot.d.tap(*point)
    bot.d.tap(800, 450)                                       # the map is fine


def test_go_home_stops_on_an_unknown_screen_without_tapping(templates, tmp_path, monkeypatch):
    dev = sim.SimDevice(seed=1)
    dev.state = "blank"
    bot = _bot(templates, dev)
    monkeypatch.setattr(bot, "stuck", lambda what, img=None: RuntimeError(what))
    with pytest.raises(RuntimeError, match="recognise"):
        bot.go_home()
    assert dev.taps == 0


def test_go_home_remeasures_the_window_once_before_stopping(templates, monkeypatch):
    dev = sim.SimDevice(seed=1)
    dev.state = "blank"
    calls = []

    def remeasure():  # a wrong measurement cropped the screenshots; measuring fixes them
        calls.append(1)
        dev.state = "home"
    dev.remeasure = remeasure
    bot = _bot(templates, dev)
    bot.go_home()
    assert calls == [1] and dev.taps == 0


def test_phone_address_uses_tailscale_when_installed(monkeypatch):
    from cocbot import web
    monkeypatch.setattr(web, "tailscale_address", lambda: "100.70.28.120")
    ip, how = web.phone_address()
    assert ip == "100.70.28.120" and "Tailscale" in how
    monkeypatch.setattr(web, "tailscale_address", lambda: None)
    monkeypatch.setattr(web, "addresses", lambda: ["192.168.0.4"])
    assert web.phone_address() == ("192.168.0.4", "same home network as this PC")


def test_go_home_closes_the_shop(templates):
    dev = sim.SimDevice(seed=1)
    dev.state = "shop"
    _bot(templates, dev).go_home()
    assert dev.state == "home"


def test_start_refuses_without_required_templates(tmp_path):
    import queue
    import threading
    from cocbot.bot import Bot
    events = queue.Queue()
    bot = Bot(sim.SimDevice(seed=1), load(), vision.Templates(tmp_path), LootTracker(), events,
              threading.Lock())
    bot._run()
    texts = [events.get()["text"] for _ in range(events.qsize())]
    assert any("btn_attack.png" in t for t in texts)


def test_watch_battle_ends_when_nothing_changes(templates):
    dev = sim.SimDevice(seed=3, battle_seconds=999)
    bot = _bot(templates, dev)
    c = bot.c
    dev.tap(*c.p("attack_button")); dev.tap(*c.p("find_match"))
    dev.tap(*c.troop_slot(0)); dev.tap(600, 300)          # one troop down: battle starts
    assert dev.state == "battle"
    reason = bot.watch_battle({"wait_after_deploy": 30, "idle_seconds": 0.3, "end_on_star": True})
    assert "no damage or loot change" in reason


def test_star_template_and_progress_signature():
    import numpy as np
    from cocbot.bot import changed, progress_signature
    c = Coords()
    a = np.zeros((900, 1600, 3), np.uint8)
    b = a.copy()
    assert not changed(progress_signature(a, c), progress_signature(b, c))
    x, y, w, h = c.r("damage_box")
    b[y:y + h, x + w // 2:x + w] = 255                      # damage % ticked up
    assert changed(progress_signature(a, c), progress_signature(b, c))


def test_end_battle_retries_a_missed_okay(templates):
    dev = sim.SimDevice(seed=3, battle_seconds=999)
    bot = _bot(templates, dev)
    c = bot.c
    dev.tap(*c.p("attack_button")); dev.tap(*c.p("find_match"))
    dev.tap(*c.troop_slot(0)); dev.tap(600, 300)
    dev.missed = {"btn_okay": 2}                          # the first two Okay taps don't register
    bot.end_battle()
    assert dev.state == "results"


def test_scouting_zooms_out_on_every_base(templates):
    from cocbot import config as cfgmod
    dev = sim.SimDevice(seed=5)
    bot = _bot(templates, dev)
    bot.go_home()
    bot.find_target(cfgmod.active_army(bot.cfg))
    assert dev.zooms == dev.bases_seen >= 1


def test_walls_say_why_when_the_upgrade_template_misses(templates, tmp_path):
    import shutil
    from cocbot.walls import WallUpgrader
    for p in templates.folder.glob("*.png"):
        shutil.copy(p, tmp_path)
    blank = tmp_path / "btn_upgrade_gold.png"
    import cv2
    import numpy as np
    cv2.imwrite(str(blank), np.random.default_rng(0).integers(0, 255, (60, 60, 3), np.uint8))
    for p in tmp_path.glob("btn_upgrade_elixir*.png"):
        p.unlink()
    cfg = load()
    cfg["walls"].update(enabled=True, keep_gold=0, keep_elixir=10**9, resource="gold")
    notes = []
    n = WallUpgrader(sim.SimDevice(seed=1), Coords(), vision.Templates(tmp_path), cfg,
                     note=notes.append).run()
    assert n == 0 and any("Upgrade button wasn't found" in m for m in notes)


def _templates_with_noise(templates, tmp_path, name):
    """A copy of the sim templates where `name` never matches (cut from the wrong screen)."""
    import shutil
    import cv2
    import numpy as np
    for p in templates.folder.glob("*.png"):
        shutil.copy(p, tmp_path)
    cv2.imwrite(str(tmp_path / f"{name}.png"),
                np.random.default_rng(0).integers(0, 255, (60, 60, 3), np.uint8))
    return vision.Templates(tmp_path)


def test_end_battle_falls_back_to_the_okay_spot_when_the_template_misses(templates, tmp_path):
    dev = sim.SimDevice(seed=3, battle_seconds=999)
    bot = _bot(_templates_with_noise(templates, tmp_path, "btn_okay"), dev)
    c = bot.c
    dev.tap(*c.p("attack_button")); dev.tap(*c.p("find_match"))
    dev.tap(*c.troop_slot(0)); dev.tap(600, 300)
    bot.end_battle()
    assert dev.state == "results"


def test_find_target_presses_battle_again_when_the_tap_is_missed(templates):
    from cocbot import config as cfgmod
    dev = sim.SimDevice(seed=5)
    dev.missed = {"btn_attack": 1}
    bot = _bot(templates, dev)
    bot.go_home()
    assert bot.find_target(cfgmod.active_army(bot.cfg)) is not None


def test_stuck_report_lists_template_scores(templates):
    dev = sim.SimDevice(seed=1)
    scores = _bot(templates, dev).screen_scores(dev.screenshot())
    assert "btn_attack 1.00" in scores and "btn_find_match" in scores


def test_find_one_scaled_finds_a_smaller_button():
    import cv2
    import numpy as np
    from cocbot.vision import find_one, find_one_scaled
    rng = np.random.default_rng(1)
    tpl = rng.integers(0, 255, (24, 24, 3), np.uint8)
    tpl = cv2.resize(tpl, (100, 100), interpolation=cv2.INTER_NEAREST)
    screen = rng.integers(0, 255, (400, 600, 3), np.uint8)
    small = cv2.resize(tpl, None, fx=0.9, fy=0.9, interpolation=cv2.INTER_AREA)
    screen[200:200 + small.shape[0], 300:300 + small.shape[1]] = small
    assert find_one(screen, [tpl], 0.8) is None
    x, y = find_one_scaled(screen, [tpl], 0.8)
    assert abs(x - 345) <= 3 and abs(y - 245) <= 3


def _walls(templates, dev, notes):
    from cocbot.bot import GuardedDevice
    from cocbot.walls import WallUpgrader
    cfg = load()
    cfg["walls"].update(enabled=True, keep_gold=0, keep_elixir=0, resource="both", max_per_cycle=2)
    return WallUpgrader(GuardedDevice(dev, Coords()), Coords(), templates, cfg,
                        note=notes.append, wait=lambda s: None)


def test_walls_upgrade_when_the_selection_and_dialog_say_wall(templates):
    dev, notes = sim.SimDevice(seed=1), []
    assert _walls(templates, dev, notes).run() == 2


def test_walls_never_confirm_an_upgrade_of_another_building(templates):
    dev, notes = sim.SimDevice(seed=1), []
    dev.wrong_building = True
    assert _walls(templates, dev, notes).run() == 0
    assert dev.wrong_upgrades == 0
    assert any("no wall got selected" in m for m in notes)


def test_go_home_closes_an_upgrade_dialog_without_confirming(templates):
    dev = sim.SimDevice(seed=1)
    dev.state, dev.pending = "other_confirm", "gold"
    _bot(templates, dev).go_home()
    assert dev.state == "home" and dev.wrong_upgrades == 0


def test_cycle_stops_when_a_window_covers_the_game(templates):
    dev = sim.SimDevice(seed=1)
    dev.covering_window = lambda: "cocbot"
    with pytest.raises(RuntimeError, match="cocbot"):
        _bot(templates, dev).cycle()
    assert dev.taps == 0


def test_where_shows_the_bot_threads_stack(templates):
    import threading
    bot = _bot(templates, sim.SimDevice(seed=1))
    gate = threading.Event()
    bot._thread = threading.Thread(target=gate.wait, daemon=True)
    bot._thread.start()
    try:
        assert "wait" in bot.where()
    finally:
        gate.set()


def test_end_battle_does_not_trust_one_home_frame(templates):
    """A passing "home" frame right after End Battle used to skip the Okay."""
    dev = sim.SimDevice(seed=1)
    bot = _bot(templates, dev)
    reads = iter(["home", "battle", "battle", "results"])
    bot.screen = lambda: (next(reads), dev.screenshot())
    bot.end_battle(dev.screenshot())
    assert next(reads, None) is None  # it kept looking until the results


def test_results_are_read_once_the_numbers_stop_counting(templates):
    from cocbot.loot import Loot
    dev = sim.SimDevice(seed=1)
    bot = _bot(templates, dev)
    bot.screen = lambda: ("results", dev.screenshot())
    counts = iter([10, 500, 900, 900])
    bot.number = lambda img, region: next(counts) if region == "result_gold" else 0
    won, img = bot.read_results(None)
    assert won == Loot(900, 0, 0) and img is not None


def test_walls_only_start_upgrades_they_can_pay_for(templates):
    from cocbot.walls import WallUpgrader
    cfg = load()
    cfg["walls"].update(keep_gold=5_000, keep_elixir=5_000)
    w = WallUpgrader(sim.SimDevice(seed=1), Coords(), templates, cfg)
    assert w._affordable(10_000, Loot(15_000, 0, 0), ["gold"])
    assert not w._affordable(10_000, Loot(14_999, 0, 0), ["gold"])
    assert w._affordable(10_000, Loot(0, 20_000, 0), ["gold", "elixir"])


def test_walls_close_the_shop_if_confirm_opens_it(templates):
    """Confirming without enough loot opens the Shop: close it with its X, buy nothing."""
    dev, notes = sim.SimDevice(seed=1), []
    dev.storage["gold"] = dev.storage["elixir"] = 100_000  # less than a sim wall costs
    dev.red_price = False  # the red-price check missed it
    assert _walls(templates, dev, notes).run() == 0
    assert dev.state == "home" and any("opened the Shop" in m for m in notes)


def test_walls_stop_without_confirming_when_the_price_is_red(templates):
    dev, notes = sim.SimDevice(seed=1), []
    dev.storage["gold"] = dev.storage["elixir"] = 100_000  # less than a sim wall costs
    assert _walls(templates, dev, notes).run() == 0
    assert dev.state == "home" and any("price is red" in m for m in notes)
    assert not any("Shop" in m or "didn't drop" in m for m in notes)


def test_go_home_does_not_close_a_weakly_matched_window(templates):
    """A dialog that only weakly looks like My Army must not get the close tap (gem bar)."""
    dev = sim.SimDevice(seed=1)
    bot = _bot(templates, dev)
    bot.screen = lambda: ("train", dev.screenshot())
    bot.confirmed = lambda name, img=None: False
    with pytest.raises(RuntimeError, match="Couldn't recognise"):
        bot.go_home()
    assert dev.taps == 0


def test_walls_press_confirm_again_when_the_first_tap_is_missed(templates):
    dev, notes = sim.SimDevice(seed=1), []
    dev.missed = {"confirm": 1}
    assert _walls(templates, dev, notes).run() == 2
    assert dev.wrong_upgrades == 0


def test_storage_is_read_where_the_bars_are_with_the_builder_panel_open(templates):
    from cocbot.walls import PANEL_SHIFT, WallUpgrader
    dev = sim.SimDevice(seed=1)
    w = WallUpgrader(dev, Coords(), templates, load())
    calls = []
    import cocbot.walls as walls_mod
    real = walls_mod.read_number
    walls_mod.read_number = lambda img, region, *a: calls.append(region[0]) or 1
    try:
        w._storage()                                   # village: the usual spot
        dev.state = "builder"
        w._storage()                                   # panel open: bars pushed left
    finally:
        walls_mod.read_number = real
    x = Coords().r("home_gold")[0]
    assert calls[0] == x and calls[3] == x - PANEL_SHIFT


def test_a_window_counts_as_confirmed_despite_one_odd_frame(templates):
    """2 strong frames out of 4 is enough; one stray capture in between doesn't veto it."""
    import numpy as np
    dev = sim.SimDevice(seed=1)
    dev.state = "builder"
    bot = _bot(templates, dev)
    good = dev.screenshot()
    frames = iter([np.zeros_like(good), good])
    bot.d.screenshot = lambda: next(frames)
    assert bot.confirmed("builder", good)
    frames = iter([np.zeros_like(good)] * 3)
    assert not bot.confirmed("builder", good)


def test_find_target_starts_over_when_find_a_match_lands_on_the_village(templates):
    from cocbot.config import active_army
    dev = sim.SimDevice(seed=1)
    dev.bounce_home = 1
    bot = _bot(templates, dev)
    bot.cfg["scouting"].update(min_gold=0, min_elixir=0, min_dark=0)
    assert bot.find_target(active_army(bot.cfg)) is not None
    assert dev.state == "scout"


@pytest.mark.parametrize("path", sorted((Path(__file__).parent / "fixtures").glob("scout_*.png")),
                         ids=lambda p: p.stem)
def test_scouting_numbers_from_real_screens(path):
    """Crops of logan's scouting screens, often drawn grey, read with the shipped digits."""
    import cv2
    from cocbot.vision import read_number
    img = cv2.imread(str(path))
    t = vision.Templates(Path(__file__).parent.parent / "templates")
    expect = int(path.stem.rsplit("_", 1)[1])
    assert read_number(img, (0, 0, img.shape[1], img.shape[0]), templates=t,
                       prefixes=("scout_digit",)) == expect


def test_both_wall_upgrade_buttons_are_found_on_a_high_wall():
    """logan's TH15 wall: gold and elixir Upgrade, plus the blue Wall Ring one (never tapped)."""
    import cv2
    from cocbot.walls import WallUpgrader
    img = cv2.imread(str(Path(__file__).parent / "fixtures" / "wall_buttons_gold_elixir_ring.png"))
    hammer = vision.Templates(Path(__file__).parent.parent / "templates").get("btn_upgrade_hammer")
    hits = sorted(WallUpgrader._all_scaled(img, hammer, 0.8))
    assert len(hits) == 2
    assert abs(hits[0][0] - 78) < 15 and abs(hits[1][0] - 206) < 15  # not the ring at ~333


def test_walls_alternate_gold_and_elixir(templates):
    from cocbot.walls import WallUpgrader
    cfg = load()
    cfg["walls"].update(resource="alternate", keep_gold=0, keep_elixir=0)
    w = WallUpgrader(sim.SimDevice(seed=1), Coords(), templates, cfg)
    have = Loot(5_000_000, 5_000_000, 0)
    w.row_price = 1_000_000
    assert w._pick(["gold", "elixir"], have) == "gold"
    w.next_resource = "elixir"
    assert w._pick(["gold", "elixir"], have) == "elixir"
    assert w._pick(["gold", "elixir"], Loot(5_000_000, 500_000, 0)) == "gold"  # can't: other one
    cfg["walls"]["resource"] = "both"
    assert w._pick(["gold", "elixir"], have) == "gold"
    assert w._pick(["gold", "elixir"], Loot(500_000, 0, 0)) is None


def test_one_side_rotate_attacks_from_a_new_side_each_time():
    army = Army("a", 1, "one_side", side="rotate", troops=[TroopDrop(0, 10, "tank")])
    sides = [attack.side_for(army, n) for n in range(5)]
    assert len(set(sides[:4])) == 4 and sides[4] == sides[0]
    assert attack.plan_attack(army, Coords(), 0) != attack.plan_attack(army, Coords(), 1)
    assert attack.side_for(Army("b", 1, "one_side", side="top_left"), 3) == "top_left"


def test_heroes_fire_their_ability_and_spells_land_inside_the_base():
    c = Coords()
    cx, cy = c.centre()
    for strat in attack.STRATEGIES:
        army = Army("a", 1, strat, troops=[
            TroopDrop(0, 12, "main"), TroopDrop(3, 1, "hero"), TroopDrop(4, 1, "hero"),
            TroopDrop(7, 4, "spell"), TroopDrop(8, 3, "spell"), TroopDrop(2, 1, "siege")])
        steps = attack.plan_attack(army, c, hero_ability_after=1.0)
        heroes = [s for s in steps if s.slot in (3, 4)]
        assert all(s.ability_after == 1.0 for s in heroes)
        assert [s.slot for s in steps[-2:]] == [7, 8]          # spells last
        for s in steps[-2:]:
            assert s.pause_before > 0 and sum(n for _, n in s.drops) == (4 if s.slot == 7 else 3)
            for (x, y), _ in s.drops:                          # nearer the centre than the edge
                assert y < 785
        assert sum(n for s in steps for _, n in s.drops) == 22


def test_execute_taps_a_hero_card_again_for_its_ability():
    taps = []

    class Dev:
        def tap(self, x, y, wait=None): taps.append((x, y))
        def tap_many(self, x, y, n, gap=0.08): taps.extend([(x, y)] * n)

    c = Coords()
    attack.execute(Dev(), c, [attack.DropStep(3, [((500, 500), 1)], ability_after=0.0)],
                   tap_interval=(0, 0))
    assert taps == [c.troop_slot(3), (500, 500), c.troop_slot(3)]


def test_unknown_role_is_refused():
    with pytest.raises(ValueError, match="role"):
        Army.from_dict({"name": "x", "troops": [{"slot": 0, "count": 1, "role": "heroo"}]})


def test_bot_stops_when_no_wall_row_shows_three_times_in_a_row(templates, monkeypatch):
    import cocbot.bot as botmod
    from cocbot.bot import BotStopped

    class NoWalls:
        def __init__(self, *a, next_resource="gold", **k):
            self.next_resource, self.no_wall_row = next_resource, True
        def run(self, **k): return 0

    monkeypatch.setattr(botmod, "WallUpgrader", NoWalls)
    bot = _bot(templates, sim.SimDevice(seed=1))
    bot.cfg["walls"]["enabled"] = True
    bot.cfg["walls"]["fill_when_done"] = False
    bot.walls()                       # once could be a slow menu
    bot.walls()
    with pytest.raises(BotStopped):
        bot.walls()


def test_missed_wall_rows_dont_end_walls_while_many_were_seen(templates, monkeypatch):
    """'Wall x 259' was in the list but missed twice, and the bot gave up on walls."""
    import cocbot.bot as botmod

    class Walls:
        seen = [259, None, None, None, None, None]

        def __init__(self, *a, next_resource="gold", **k):
            self.next_resource = next_resource
            self.walls_count = Walls.seen.pop(0)
            self.no_wall_row = self.walls_count is None
        def run(self, **k): return 0

    monkeypatch.setattr(botmod, "WallUpgrader", Walls)
    bot = _bot(templates, sim.SimDevice(seed=1))
    bot.cfg["walls"]["enabled"] = True
    for _ in range(6):
        bot.walls()                   # never stops or switches to filling
    assert not bot._filling


def test_wall_row_at_the_very_end_of_the_list_counts(templates, monkeypatch):
    import numpy as np
    from cocbot import walls
    from cocbot.coords import Coords
    w = walls.WallUpgrader(sim.SimDevice(seed=1), Coords(), templates, load())
    tw = templates.get("builder_wall_entry")[0].shape[1]
    low = (1248 + tw // 2, 752)       # logan's last row: "Wall x 259" just above the tabs
    monkeypatch.setattr(walls, "find_all", lambda img, t, thr: [(*low, 0.95)])
    monkeypatch.setattr(walls, "read_number", lambda *a, **k: None)
    img = np.zeros((900, 1600, 3), np.uint8)
    assert w._cheapest_in(img, 0.8)[0] == low
    deep = (low[0], 785)              # cut off while the list can still scroll...
    monkeypatch.setattr(walls, "find_all", lambda img, t, thr: [(*deep, 0.95)])
    assert w._cheapest_in(img, 0.8)[0] is None
    assert w._cheapest_in(img, 0.8, at_end=True)[0] == deep   # ...but taken at the end


def test_after_walls_are_done_it_farms_until_the_storages_are_full(templates, monkeypatch):
    import cocbot.bot as botmod
    from cocbot.bot import BotStopped

    class NoWalls:
        def __init__(self, *a, next_resource="gold", **k):
            self.next_resource, self.no_wall_row = next_resource, True
        def run(self, **k): return 0

    monkeypatch.setattr(botmod, "WallUpgrader", NoWalls)
    bot = _bot(templates, sim.SimDevice(seed=1))
    bot.cfg["walls"]["enabled"] = True
    store = {"home_gold": 9_000_000, "home_elixir": 9_000_000}
    monkeypatch.setattr(bot, "number", lambda img, region: store[region])
    won = {"gold": 0, "elixir": 0, "dark": 0}
    real = bot.tracker.snapshot
    monkeypatch.setattr(bot.tracker, "snapshot", lambda: {**real(), "won": dict(won)})

    def attack(gold, elixir, fits):  # an attack's loot, and how much of it fits
        won["gold"] += gold
        won["elixir"] += elixir
        store["home_gold"] += min(gold, fits)
        store["home_elixir"] += min(elixir, fits)
    bot.walls()
    bot.walls()
    bot.walls()                       # no Wall row 3 times: keeps farming, doesn't stop
    assert bot._filling
    attack(500_000, 500_000, 10**9)
    bot.walls()                       # storages still growing
    attack(500_000, 500_000, 0)
    bot.walls()                       # full once: could be a misread
    attack(500_000, 500_000, 0)
    with pytest.raises(BotStopped):
        bot.walls()                   # full twice in a row: stop
    assert "Storages are full" in bot._stop_reason


@pytest.mark.parametrize(
    "path", sorted((Path(__file__).parent / "fixtures").glob("results_band_*.png")),
    ids=lambda p: p.stem)
def test_results_rows_are_read_top_to_bottom(path):
    """Real results screens (the "You got:" band), named after what they show. The troop
    card's "x30" below must not count, nor the league bonus box; "540 116" once lost a 1."""
    import cv2
    from cocbot.vision import read_rows
    img = cv2.imread(str(path))
    t = vision.Templates(Path(__file__).parent.parent / "templates")
    expect = [int(n) for n in path.stem.split("_")[2:]]
    assert read_rows(img, t, "scout_digit") == expect


def test_spells_land_well_inside_and_spread_out():
    c = Coords()
    cx, cy = c.centre()
    army = Army("a", 1, "one_side", side="bottom_left",
                troops=[TroopDrop(7, 4, "spell"), TroopDrop(8, 3, "spell")])
    rage, freeze = attack.plan_attack(army, c)
    assert len(rage.drops) == 4 and all(n == 1 for _, n in rage.drops)  # a spot per spell
    xs = [x for (x, _), _ in rage.drops]
    assert max(xs) - min(xs) > 200                                     # spread across the lane
    a, b = c.edge("bottom_left")
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)

    def depth(step):  # how far the spots' middle is from the edge, toward the centre (0..1)
        mx = sum(x for (x, _), _ in step.drops) / len(step.drops)
        my = sum(y for (_, y), _ in step.drops) / len(step.drops)
        full = ((cx - mid[0]) ** 2 + (cy - mid[1]) ** 2) ** 0.5
        return 1 - ((cx - mx) ** 2 + (cy - my) ** 2) ** 0.5 / full

    assert 0.55 < depth(rage) < 0.8 and depth(freeze) > depth(rage) + 0.05  # freeze deeper
    for s in (rage, freeze):
        for (x, y), _ in s.drops:
            assert 0 < x < 1600 and 0 < y < 785

def test_bot_stops_after_the_set_number_of_walls(templates):
    from cocbot.bot import BotStopped
    bot = _bot(templates, sim.SimDevice(seed=1))
    bot.cfg["stop_after"] = {"walls": 3, "minutes": 0}
    bot.check_stop_after()                        # none yet
    for _ in range(2):
        bot.tracker.record_wall(Loot(1000, 0, 0))
    assert bot.walls_left() == 1
    bot.check_stop_after()
    bot.tracker.record_wall(Loot(1000, 0, 0))
    with pytest.raises(BotStopped):
        bot.check_stop_after()


def test_bot_stops_after_the_set_time(templates):
    from cocbot.bot import BotStopped
    bot = _bot(templates, sim.SimDevice(seed=1))
    bot.cfg["stop_after"] = {"walls": 0, "minutes": 30}
    bot.check_stop_after()
    bot._started -= 30 * 60
    with pytest.raises(BotStopped):
        bot.check_stop_after()


def test_a_wall_pass_never_goes_past_the_wall_limit(templates):
    dev = sim.SimDevice(seed=1)
    bot = _bot(templates, dev)
    bot.cfg["walls"].update(enabled=True, keep_gold=0, keep_elixir=0, resource="both",
                            max_per_cycle=5)
    bot.cfg["stop_after"] = {"walls": 1, "minutes": 0}
    from cocbot.bot import BotStopped
    with pytest.raises(BotStopped):
        bot.walls()
    assert bot.tracker.walls_upgraded == 1


def test_results_screens_are_only_saved_when_asked(templates, monkeypatch):
    bot = _bot(templates, sim.SimDevice(seed=1))
    saved = []
    monkeypatch.setattr(bot, "_keep_results_shot", lambda img, won: saved.append(won))
    bot.screen = lambda: ("results", bot.d.screenshot())
    bot.read_results(None)
    assert saved == []
    bot.cfg["debug"] = {"save_results": True}
    bot.read_results(None)
    assert len(saved) == 1


def test_deployment_varies_each_attack_within_the_set_ranges():
    import random
    c = Coords()
    army = Army("a", 1, "one_side", side="bottom_left",
                troops=[TroopDrop(1, 10, "main"), TroopDrop(7, 4, "spell")])
    a, b = c.edge("bottom_left")
    length = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
    plans = [attack.plan_attack(army, c, rng=random.Random(seed)) for seed in range(5)]
    assert len({str(p) for p in plans}) == 5                    # never the same twice
    for dragons, _ in plans:
        pts = [p for p, _ in dragons.drops]
        assert len(pts) == 10                                   # a spot per dragon
        for p, q in zip(pts, pts[1:]):
            gap = ((q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2) ** 0.5 / length
            assert 0.019 < gap < 0.051
    fixed = Army.from_dict({"name": "f", "strategy": "one_side", "spacing": 0.03,
                            "spell_depth": [0.7, 0.7], "troops": [{"slot": 1, "count": 5}]})
    assert fixed.spacing == (0.03, 0.03) and fixed.spell_depth == (0.7, 0.7)
    assert (attack.plan_attack(fixed, c, rng=random.Random(1))
            == attack.plan_attack(fixed, c, rng=random.Random(2)))
    with pytest.raises(ValueError):
        Army.from_dict({"name": "x", "strategy": "one_side", "spell_depth": [0.8, 0.6]})


def test_big_troop_counts_still_fit_on_the_edge():
    import random
    c = Coords()
    army = Army("a", 1, "one_side", troops=[TroopDrop(0, 100, "main")])
    (step,) = attack.plan_attack(army, c, rng=random.Random(0))
    assert sum(n for _, n in step.drops) == 100
    a, b = c.edge("bottom_left")
    xs = [x for (x, _), _ in step.drops]
    assert min(a[0], b[0]) < min(xs) and max(xs) < max(a[0], b[0])


def test_side_random_picks_from_all_four_edges():
    import random
    army = Army("a", 1, "one_side", side="random", troops=[TroopDrop(0, 10, "tank")])
    rng = random.Random(3)
    sides = {attack.side_for(army, n, rng) for n in range(40)}
    assert sides == set(attack.ROTATION)
    assert Army.from_dict({"name": "r", "strategy": "one_side", "side": "random"}).side == "random"


def test_each_drop_tap_waits_a_random_interval(monkeypatch):
    import random
    gaps = []

    class Dev:
        def tap(self, x, y, wait=None): pass
        def tap_many(self, x, y, n, gap=0.08): gaps.extend([gap] * n)

    monkeypatch.setattr(attack.time, "sleep", lambda s: None)
    attack.execute(Dev(), Coords(), [attack.DropStep(1, [((500, 500), 4), ((600, 500), 4)])],
                   tap_interval=(0.4, 0.8), rng=random.Random(0))
    assert len(gaps) == 8 and all(0.4 <= g <= 0.8 for g in gaps) and len(set(gaps)) == 8
    from cocbot import config
    assert config.range_setting({}, "tap_interval", (0.4, 0.8), top=5) == (0.4, 0.8)
    assert config.range_setting({"tap_interval": 0.1}, "tap_interval", (0.4, 0.8), top=5) == (0.1, 0.1)


def test_one_side_heroes_land_apart():
    import random
    c = Coords()
    army = Army("a", 1, "one_side", side="bottom_left",
                troops=[TroopDrop(3, 1, "hero"), TroopDrop(4, 1, "hero"), TroopDrop(5, 1, "hero"),
                        TroopDrop(6, 1, "hero")])
    a, b = c.edge("bottom_left")
    length = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
    spots = [s.drops[0][0] for s in attack.plan_attack(army, c, rng=random.Random(4))]
    assert len(set(spots)) == 4
    for p, q in zip(spots, spots[1:]):
        gap = ((q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2) ** 0.5 / length
        assert 0.049 < gap < 0.101


def test_freezes_always_land_past_the_rages_and_spells_are_not_in_a_line():
    import random
    c = Coords()
    cx, cy = c.centre()
    army = Army("a", 1, "one_side", side="bottom_left",
                troops=[TroopDrop(7, 4, "spell"), TroopDrop(8, 3, "spell")])
    a, b = c.edge("bottom_left")

    def off_edge(x, y):  # distance from the edge line
        return abs((b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0]))

    def depths(step):  # each spot's distance in from the edge, 1 = as far in as the centre
        return [off_edge(x, y) / off_edge(cx, cy) for (x, y), _ in step.drops]

    for seed in range(30):
        rage, freeze = attack.plan_attack(army, c, rng=random.Random(seed))
        assert min(depths(freeze)) > max(depths(rage))      # every freeze past every rage
        assert len(set(round(d, 3) for d in depths(rage))) > 1  # not one straight line


def test_a_missing_wall_row_right_after_an_upgrade_gets_a_second_look(templates, monkeypatch):
    """logan's run: after an upgrade the open builder panel showed no Wall row although
    walls were left, twice, and the bot stopped for "no walls left"."""
    from cocbot import walls as wallsmod
    monkeypatch.setattr(wallsmod.WallUpgrader, "_debug_shot", lambda self, what, img=None: None)
    dev, notes = sim.SimDevice(seed=1), []
    w = _walls(templates, dev, notes)
    real, calls = w._open_wall, []

    def flaky(thr, before, use, quiet=False):
        calls.append(quiet)
        if len(calls) == 2:          # the look right after the first upgrade misses
            w.no_wall_row = True
            return None
        return real(thr, before, use, quiet)

    w._open_wall = flaky
    assert w.run() == 2
    assert calls == [False, True, False] and not w.no_wall_row
    assert not any("no Wall row" in m for m in notes)

    # Missing on the fresh look too: then it counts (and is noted) as before.
    dev2, notes2 = sim.SimDevice(seed=1), []
    w2 = _walls(templates, dev2, notes2)
    real2, calls2 = w2._open_wall, []

    def gone(thr, before, use, quiet=False):
        calls2.append(quiet)
        if len(calls2) >= 2:
            w2.no_wall_row = True
            if not quiet:
                w2.note("Walls: no Wall row found in the builder menu")
            return None
        return real2(thr, before, use, quiet)

    w2._open_wall = gone
    assert w2.run() == 1 and w2.no_wall_row and calls2 == [False, True, False]


def test_the_whole_builder_list_is_searched_for_the_wall_row(templates, monkeypatch):
    """The game reopens the list where it was left, deep in "Other upgrades" with the Wall
    row above (logan's walls_no_row screenshots), or lists the wall far down when neither
    resource covers it. Either way the bot has to look up to the top and down to the end."""
    from cocbot import walls as wallsmod
    shots = []
    monkeypatch.setattr(wallsmod.WallUpgrader, "_debug_shot",
                        lambda self, what, img=None: shots.append(what))
    dev, notes = sim.SimDevice(seed=1), []
    w = _walls(templates, dev, notes)
    w._wait_for_builder = lambda thr, timeout=3.0: True
    w.d.tap = lambda *a, **k: None
    w._wall_selected = lambda thr: True
    w._same_list = lambda a, b: a == b
    w._cheapest_in = lambda img, thr, at_end=False: (None, None)  # nothing extra at the ends
    pos, swipes = [0], []

    def setup(start, row, end):
        pos[0] = start
        swipes.clear()

        def swipe(x1, y1, x2, y2, **k):      # finger up = later rows, clamped at both ends
            swipes.append(1 if y2 < y1 else -1)
            pos[0] = min(end, max(0, pos[0] + swipes[-1]))
        w.d.swipe = swipe
        w._cheapest_wall_row = lambda thr: (((1269, 432), 1_000_000, pos[0]) if pos[0] == row
                                            else (None, None, pos[0]))

    rich = Loot(5_000_000, 5_000_000, 0)
    setup(start=8, row=0, end=12)                 # reopened deep down, the row at the top
    assert w._open_wall(0.8, rich, ["gold"]) and swipes == [-1] * 8
    setup(start=0, row=7, end=12)                 # opened at the top, the row far down
    assert w._open_wall(0.8, rich, ["gold"]) and swipes == [-1] + [1] * 7
    setup(start=3, row=99, end=5)                 # no Wall row anywhere
    assert w._open_wall(0.8, rich, ["gold"]) is None and w.no_wall_row
    assert swipes == [-1] * 4 + [1] * 6 and shots == ["no_row"]


def test_debug_screenshots_are_off_unless_asked(templates, tmp_path):
    from cocbot.walls import WallUpgrader
    cfg = load()
    cfg.pop("debug", None)
    w = WallUpgrader(sim.SimDevice(seed=1), Coords(), templates, cfg)
    assert w._debug_shot("no_row") is None


def test_tracker_keeps_history_walls_search_and_time_stats(tmp_path):
    now = [0.0]
    t = LootTracker(clock=lambda: now[0], lifetime_path=tmp_path / "life.json")
    t.start()
    t.phase("searching")
    now[0] = 30
    t.record_search(skipped=3, seconds=30)
    t.phase("attacking")
    now[0] = 90
    t.record_attack(Loot(500_000, 400_000, 2_000), available=Loot(900_000, 800_000, 5_000),
                    side="bottom left", star=True, seconds=60, skips=3)
    t.phase("walls")
    t.record_walls_seen(281, 1_500_000)
    t.record_wall(Loot(0, 1_500_000, 0))
    t.record_wall(Loot(1_500_000, 0, 0))
    now[0] = 120
    s = t.snapshot()
    assert s["history"][0]["side"] == "bottom left" and s["history"][0]["star"] is True
    assert s["history"][0]["available"]["gold"] == 900_000 and s["history"][0]["seconds"] == 60
    assert s["timeline"][-1][1]["gold"] == 500_000
    assert s["walls"]["gold"] == 1 and s["walls"]["elixir"] == 1 and s["walls"]["left"] == 279
    assert s["walls"]["price"] == 1_500_000 and s["walls"]["finish_hours"] > 0
    assert s["search"]["skipped"] == 3 and s["search"]["avg_seconds"] == 30
    assert s["phases"]["searching"] == 30 and s["phases"]["attacking"] == 60
    assert s["phases"]["walls"] == 30
    t.pause()
    # lifetime totals survive into the next run
    t2 = LootTracker(lifetime_path=tmp_path / "life.json")
    t2.record_attack(Loot(100, 0, 0))
    life = t2.lifetime()
    assert life["attacks"] == 2 and life["gold"] == 500_100 and life["walls"] == 2
    assert abs(life["hours"] - 120 / 3600) < 0.01


def test_log_lines_get_colours():
    from cocbot.bot import line_level
    assert line_level("Error: Results screen never appeared") == "error"
    assert line_level("Walls: no Wall row found in the builder menu") == "warn"
    assert line_level("Won 500,000g 400,000e 2,000d") == "good"
    assert line_level("Ending battle: first star earned") == "info"


def test_phone_page_serves_the_stats():
    import json
    import urllib.request
    from cocbot import web
    srv = web.serve(lambda: {"status": "Running", "attacks": 3}, 0, host="127.0.0.1")
    port = srv.server_address[1]
    try:
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
        assert "/api/stats" in page
        stats = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/stats").read())
        assert stats == {"status": "Running", "attacks": 3, "controls": False}
    finally:
        srv.shutdown()


def test_phone_start_stop_needs_tailscale_or_this_pc_and_the_header():
    import urllib.error
    import urllib.request
    from cocbot import web
    pressed = []
    srv = web.serve(lambda: {}, 0, host="127.0.0.1", control=pressed.append)
    port = srv.server_address[1]

    def post(path, headers):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=b"", method="POST",
                                     headers=headers)
        try:
            return urllib.request.urlopen(req).status
        except urllib.error.HTTPError as e:
            return e.code
    try:
        assert post("/api/start", {}) == 403                     # no header: another website
        assert post("/api/start", {"X-Cocbot": "1", "Host": "evil.example"}) == 403
        assert post("/api/settings", {"X-Cocbot": "1"}) == 403
        assert post("/api/start", {"X-Cocbot": "1"}) == 202
        assert post("/api/stop", {"X-Cocbot": "1"}) == 202
        assert pressed == ["start", "stop"]
    finally:
        srv.shutdown()
    assert web.may_control("100.70.28.120", "100.110.17.59:8765")       # phone on Tailscale
    assert not web.may_control("192.168.1.30", "192.168.1.20:8765")     # anyone on the Wi-Fi
    assert not web.may_control("100.130.0.1", "1.2.3.4")                 # not Tailscale's range


def test_done_alert_goes_to_ntfy_only_with_a_topic(monkeypatch):
    from cocbot import notify
    sent = []

    class Resp:
        def close(self):
            pass
    monkeypatch.setattr(notify.urllib.request, "urlopen",
                        lambda req, timeout: sent.append(req) or Resp())
    assert notify.send({}, "t", "m", block=True) is False and sent == []
    assert notify.send({"notify": {"ntfy_topic": "cocbot-x7"}}, "cocbot is done", "walls done",
                       block=True)
    assert sent[0].full_url == "https://ntfy.sh/cocbot-x7" and sent[0].data == b"walls done"


def test_bot_alerts_when_it_stops_by_itself_but_not_on_stop(templates, monkeypatch):
    bot = _bot(templates, sim.SimDevice(seed=1))
    alerts = []
    monkeypatch.setattr(bot, "alert", lambda title, why: alerts.append(why))
    monkeypatch.setattr(bot, "missing_templates", lambda: [])
    monkeypatch.setattr(bot, "cycle", lambda: bot.finish("Ran for 30 minutes, so the bot stops."))
    bot._run()
    monkeypatch.setattr(bot, "cycle", lambda: bot.wait(0) if bot.stop.set() is None else None)
    bot._run()
    assert alerts == ["Ran for 30 minutes, so the bot stops."]


def test_bot_snapshot_has_the_countdown(templates):
    bot = _bot(templates, sim.SimDevice(seed=1))
    bot.cfg["stop_after"] = {"walls": 5, "minutes": 30}
    s = bot.snapshot()
    assert s["stop"]["walls_left"] == 5 and s["stop"]["minutes"] == 30
    assert "history" in s and "lifetime" in s and s["running"] is False


def test_phone_address_prefers_the_home_network(monkeypatch):
    from cocbot import web
    monkeypatch.setattr(web.socket, "gethostbyname_ex", lambda h: (h, [], []))
    monkeypatch.setattr(web.socket, "getaddrinfo", lambda *a, **k: [
        (0, 0, 0, "", ("100.110.17.59", 0)), (0, 0, 0, "", ("192.168.1.20", 0))])
    assert web.addresses()[0] == "192.168.1.20"
    assert not web._private_lan("100.110.17.59") and web._private_lan("10.0.0.4")


def test_phone_address_finds_the_ethernet_adapter(monkeypatch):
    """Windows can leave the Ethernet address out of getaddrinfo; gethostbyname_ex has it."""
    from cocbot import web
    monkeypatch.setattr(web.socket, "gethostbyname_ex",
                        lambda h: (h, [], ["100.110.17.59", "192.168.0.42"]))
    monkeypatch.setattr(web.socket, "getaddrinfo", lambda *a, **k: [
        (0, 0, 0, "", ("100.110.17.59", 0))])
    assert web.local_address() == "192.168.0.42"


def test_army_maker_saves_edits_and_keeps_hidden_settings():
    cfg = load()
    cfg["armies"] = [{"name": "Dragons", "quick_train_slot": 1, "strategy": "one_side",
                      "side": "rotate", "spell_depth": [0.6, 0.7],
                      "troops": [{"slot": 0, "count": 10, "role": "main"},
                                 {"slot": 7, "count": 4, "role": "spell", "delay": 6}]}]
    cfg["_armies"] = [Army.from_dict(a) for a in cfg["armies"]]
    cfg["active_army"] = "Dragons"
    from cocbot import config as c
    c.save_army(cfg, "Dragons", {"name": "Dragons TH16", "strategy": "one_side", "side": "random",
                                 "troops": [{"slot": 0, "count": 12, "role": "main",
                                             "name": "dragons"},
                                            {"slot": 7, "count": 5, "role": "spell"}]})
    a = cfg["armies"][0]
    assert a["name"] == "Dragons TH16" and a["side"] == "random" and a["spell_depth"] == [0.6, 0.7]
    assert a["troops"][0] == {"slot": 0, "count": 12, "role": "main", "name": "dragons"}
    assert a["troops"][1]["delay"] == 6                    # kept from the old spell row
    assert cfg["active_army"] == "Dragons TH16" and cfg["_armies"][0].troops[0].count == 12
    c.save_army(cfg, None, {"name": "Edge", "strategy": "edge_spread", "side": "random",
                            "troops": [{"slot": 0, "count": 50, "role": "main"}]})
    assert [x["name"] for x in cfg["armies"]] == ["Dragons TH16", "Edge"]
    assert "side" not in cfg["armies"][1]
    for bad in ({"name": "Edge", "strategy": "one_side", "troops": [{"slot": 0, "count": 1}]},
                {"name": "X", "strategy": "one_side", "troops": []},
                {"name": "X", "strategy": "one_side",
                 "troops": [{"slot": 1, "count": 1}, {"slot": 1, "count": 2}]},
                {"name": "", "strategy": "one_side", "troops": [{"slot": 0, "count": 1}]}):
        with pytest.raises(ValueError):
            c.save_army(cfg, None, bad)
    assert len(cfg["armies"]) == 2
    c.delete_army(cfg, "Dragons TH16")
    assert cfg["active_army"] == "Edge" and len(cfg["_armies"]) == 1
    with pytest.raises(ValueError):
        c.delete_army(cfg, "Edge")


# -- builder base mode ------------------------------------------------------------------
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _bb_bot(templates, dev=None, **bb):
    bot = _bot(templates, dev or sim.SimDevice(seed=3, battle_seconds=0.3, start="builder"))
    bot.cfg["builder_base"].update(bb)
    return bot


def _on_screen(part, y):
    import numpy as np
    img = np.zeros((900, 1600, 3), np.uint8)
    img[y:y + part.shape[0], :part.shape[1]] = part
    return img


@pytest.mark.parametrize("stage,cards", [("stage1", [0, 1, 2, 3, 4, 5, 6]),
                                         ("stage2", [0, 7, 8])])
def test_builder_troop_cards_in_colour_are_found(stage, cards):
    import cv2
    from cocbot.builder import available_cards
    bar = cv2.imread(str(FIXTURES / f"bb_troop_bar_{stage}.png"))   # logan's screens, y 760+
    assert available_cards(_on_screen(bar, 760), Coords().builder()) == cards


def test_builder_results_read_gold_and_trophies():
    import cv2
    import numpy as np
    from types import SimpleNamespace
    from cocbot.builder import BuilderBase
    part = cv2.imread(str(FIXTURES / "bb_rewards_0g_1t.png"))      # cut at (850, 520)
    img = np.zeros((900, 1600, 3), np.uint8)
    img[520:520 + part.shape[0], 850:850 + part.shape[1]] = part
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    bb = BuilderBase(SimpleNamespace(t=real, c=Coords()))
    assert bb.results_loot(img) == Loot(0, 0, 0) and bb._trophies == 1


def test_shipped_builder_templates_are_all_there():
    from cocbot.builder import REQUIRED
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    assert all(real.has(t) for t in REQUIRED + ["bb_stage2", "bb_btn_surrender"])


def test_started_on_the_builder_base_it_farms_the_builder_base_through_both_stages(templates):
    dev = sim.SimDevice(seed=3, battle_seconds=1.0, start="builder")
    dev.stage2 = True
    bot = _bb_bot(templates, dev, wait_after_deploy=30)
    bot.tracker.start()
    bot.cycle()
    assert dev.bb_battles == 1 and dev.state == "bb_home"
    assert len(dev.bb_drops) == 7 + 3            # hero + 6 groups, then hero + 2 in stage 2
    assert bot.tracker.bb_attacks == 1 and bot.tracker.bb_won.gold > 0
    assert bot.tracker.bb_trophies > 0 and bot.tracker.attacks == 0   # village stats untouched
    assert bot.tracker.history[-1]["base"] == "builder" and bot.tracker.history[-1]["stage2"]
    snap = bot.snapshot()
    assert snap["mode"] == "builder" and snap["won"]["gold"] == bot.tracker.bb_won.gold


def test_started_in_the_village_it_never_goes_to_the_builder_base(templates):
    dev = sim.SimDevice(seed=3)
    bot = _bot(templates, dev)
    bot.cycle()
    assert dev.bb_battles == 0 and bot.tracker.attacks == 1 and bot.snapshot()["mode"] == "home"


def test_go_home_stops_instead_of_switching_villages(templates):
    bot = _bb_bot(templates)
    with pytest.raises(RuntimeError, match="Start it in the village"):
        bot.go_home()                            # village wanted, builder base showing


def test_builder_drops_stay_on_the_grass_away_from_buttons(templates):
    from cocbot.coords import BB_EDGES
    dev = sim.SimDevice(seed=5, battle_seconds=0.3, start="builder")
    bot = _bb_bot(templates, dev)
    for _ in range(4):
        bot.cycle()
    assert dev.bb_battles == 4
    for x, y in dev.bb_drops:
        assert not (180 <= x <= 630 and 640 <= y <= 710)     # Boost Army / Boost Heroes
        assert not (15 <= x <= 180 and 640 <= y <= 710)      # End Battle
        assert y < 725 and not (x > 1300 and y < 240)         # troop bar, resource bars
    cx, cy = Coords().builder().centre()
    far = lambda p: ((p[0] - cx) ** 2 + (p[1] - cy) ** 2) ** 0.5  # noqa: E731
    near_line = min(far(p) for e in BB_EDGES.values() for p in e) * 0.9
    assert all(far(p) > near_line for p in dev.bb_drops)    # out past the measured lines


def test_builder_zooms_all_the_way_out_before_each_stage_drop(templates):
    dev = sim.SimDevice(seed=3, battle_seconds=1.0, start="builder")
    dev.stage2 = True
    bot = _bb_bot(templates, dev, wait_after_deploy=30, cart_every_minutes=0)
    zooms = dev.zooms
    bot.cycle()
    assert dev.zooms - zooms == 2                 # stage 1 and stage 2


def test_builder_time_does_not_drag_the_village_rate_down():
    now = [0.0]
    t = LootTracker(clock=lambda: now[0])
    t.start()
    t.record_attack(Loot(100_000, 0, 0))
    now[0] = 1800
    t.set_mode("builder")
    t.record_builder_attack(Loot(50_000, 0, 0), trophies=10)
    now[0] = 3600
    assert t.per_hour().gold == 200_000          # village: 100k in half an hour
    assert t.builder_per_hour().gold == 100_000  # builder base: 50k in half an hour
    assert t.lifetime()["bb_trophies"] == 10


def test_elixir_cart_is_collected_every_so_often_and_left_alone_when_empty(templates):
    dev = sim.SimDevice(seed=3, battle_seconds=0.3, start="builder")
    bot = _bb_bot(templates, dev, cart_every_minutes=30)
    bot.cycle()
    assert dev.cart_collected == 400_000 and dev.cart == 0 and dev.state == "bb_home"
    assert bot.tracker.cart_collected == 1 and dev.bb_battles == 1
    dev.cart = 250_000
    bot.cycle()                                 # within 30 minutes: not opened again
    assert dev.cart == 250_000
    bot._cart_checked -= 31 * 60
    dev.cart = 0
    taps = dev.taps
    from cocbot.builder import BuilderBase
    BuilderBase(bot).collect_cart()             # empty: opened, Collect left alone, closed
    assert dev.state == "bb_home" and bot.tracker.cart_collected == 1 and dev.taps == taps + 2


def test_elixir_cart_found_on_logans_screen_and_its_grey_collect_button():
    import cv2
    from cocbot.builder import collect_ready
    from cocbot.vision import find_one, find_one_scaled
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    up = Path(__file__).resolve().parent / "fixtures"
    win = cv2.imread(str(up / "bb_cart_window_empty.jpg"))
    assert not collect_ready(win, Coords())
    assert find_one(win, real.get("bb_cart_window"), 0.9)
    home = cv2.imread(str(up / "bb_home_cart.png"))
    assert find_one_scaled(home, real.get("bb_elixir_cart"), 0.8, scales=(1.0, 0.9, 0.8))


def test_a_full_elixir_cart_is_found_and_its_amount_read():
    import cv2
    from types import SimpleNamespace
    from cocbot.builder import BuilderBase, collect_ready
    from cocbot.vision import find_one_scaled
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    up = Path(__file__).resolve().parent / "fixtures"
    win = cv2.imread(str(up / "bb_cart_window_511000.jpg"))
    assert collect_ready(win, Coords())
    bb = BuilderBase(SimpleNamespace(t=real, c=Coords()))
    assert bb.cart_amount(win) == 511_000
    assert bb.cart_amount(cv2.imread(str(up / "bb_cart_window_empty.jpg"))) == 0
    home = cv2.imread(str(up / "bb_home_full_cart.png"))   # elixir bubble over the cart
    assert find_one_scaled(home, real.get("bb_elixir_cart"), 0.8, scales=(1.0, 0.9, 0.8))


def test_elixir_cart_out_of_view_zooms_out_and_scrolls_up_first(templates, monkeypatch):
    from cocbot.builder import BuilderBase
    dev = sim.SimDevice(seed=3, start="builder")
    bot = _bb_bot(templates, dev)
    moves = []
    monkeypatch.setattr(dev, "swipe", lambda *a, **k: moves.append(a))
    bb = BuilderBase(bot)
    looks = iter([None, None, (950, 215)])  # not in view, nor zoomed out, then after the pan
    monkeypatch.setattr(bb, "find_cart", lambda img: next(looks))
    zooms = dev.zooms
    bb.collect_cart()
    assert dev.zooms == zooms + 1 and moves and moves[0][3] > moves[0][1]   # dragged down
    assert dev.cart_collected == 400_000 and dev.state == "bb_home"


def test_cart_elixir_is_the_builder_base_elixir_rate():
    now = [0.0]
    t = LootTracker(clock=lambda: now[0])
    t.start()
    t.set_mode("builder")
    t.record_cart(511_000)
    now[0] = 1800
    assert t.builder_per_hour().elixir == 1_022_000
    assert t.snapshot()["builder"]["won"]["elixir"] == 511_000


def _ability_taps(templates, abilities, battle_seconds=0.3, stage2=False, star_after=None):
    """Run one builder base battle in the sim; return the card taps made after the drops."""
    from cocbot.coords import BB_SLOTS
    dev = sim.SimDevice(seed=3, battle_seconds=battle_seconds, start="builder")
    dev.stage2, dev.star_after = stage2, star_after
    bot = _bb_bot(templates, dev, cart_every_minutes=0, abilities=abilities)
    taps, real = [], dev.tap
    cards = {Coords().builder().bb_card(i): i for i in range(BB_SLOTS)}

    def tap(x, y, wait=None):
        if (x, y) in cards and dev.state in ("bb_battle", "bb_battle2") \
                and dev.bb_cards.get(cards[(x, y)]) is False:
            taps.append(cards[(x, y)])        # the card of a troop already dropped: ability
        real(x, y, wait)
    dev.tap = tap
    bot.cycle()
    return taps, bot


def test_builder_abilities_fire_on_deploy_after_a_delay_and_never(templates):
    taps, _ = _ability_taps(templates, {1: {"when": "deploy"}, 2: {"when": "after", "seconds": 0},
                                        0: {"when": "never"}}, battle_seconds=2.0)
    assert 1 in taps and 2 in taps and 0 not in taps and 3 not in taps
    assert taps.count(1) == 1                     # once, not over and over


def test_builder_ability_every_n_seconds_repeats(templates):
    taps, _ = _ability_taps(templates, {0: {"when": "every", "seconds": 1}}, battle_seconds=3.5)
    assert taps.count(0) >= 2 and set(taps) == {0}


def test_star_ability_waits_for_the_first_star_then_fires_once(templates):
    taps, bot = _ability_taps(templates, {1: {"when": "star"}}, battle_seconds=2.5,
                              star_after=1.0)
    assert taps.count(1) == 1
    assert any("First star" in line[1] for line in bot.tracker.feed)


def test_star_ability_does_not_fire_without_a_star(templates):
    taps, _ = _ability_taps(templates, {1: {"when": "star"}}, battle_seconds=1.5)
    assert 1 not in taps


def test_bb_star_template_finds_the_gold_star_not_the_empty_ones():
    import cv2
    from cocbot.coords import Coords
    from cocbot.vision import crop, find_one
    import numpy as np
    star = vision.Templates(FIXTURES.parent.parent / "templates").get("bb_star")
    panel = cv2.imread(str(FIXTURES / "bb_damage_1star_38.png"))
    x, y, w, h = Coords().r("bb_damage")
    screen = np.zeros((900, 1600, 3), np.uint8)
    screen[y:y + h, x:x + w] = panel
    assert find_one(crop(screen, (x, y, w, h)), star, 0.8)
    screen[698:730, 1384:1418] = screen[698:730, 1420:1454]   # gold star -> empty slot
    assert not find_one(crop(screen, (x, y, w, h)), star, 0.8)


def test_star_ability_without_its_template_says_so_and_does_not_fire(templates, tmp_path):
    import shutil
    folder = shutil.copytree(templates.folder, tmp_path / "tpl")
    (folder / "bb_star.png").unlink()
    taps, bot = _ability_taps(vision.Templates(folder), {1: {"when": "star"}},
                              battle_seconds=1.5, star_after=0.2)
    assert 1 not in taps
    assert any("bb_star.png" in line[1] for line in bot.tracker.feed)


def test_bad_ability_setting_is_refused_at_load(tmp_path):
    import yaml
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump({"armies": [{"name": "a", "troops": []}],
                                 "builder_base": {"abilities": {1: {"when": "sometimes"}}}}))
    with pytest.raises(ValueError, match="sometimes"):
        load(p)


def test_cart_found_much_smaller_and_a_miss_says_how_close_it_came(tmp_path):
    import cv2
    import numpy as np
    from types import SimpleNamespace
    from cocbot.builder import CART_THRESHOLD, BuilderBase
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    bb = BuilderBase(SimpleNamespace(t=real, c=Coords()))
    for f in ("bb_home_cart.png", "bb_home_full_cart.png", "bb_home_cart_fuller.png",
              "bb_home_cart_battle_bubble.png", "bb_home_cart_grass.png",
              "bb_home_cart_small_elixir.png",
              # logan's second account (laptop, 2026-12-05): an open cart with spilled bottles
              "bb_home_cart_open.png", "bb_home_cart_open_axes.png"):
        home = cv2.imread(str(FIXTURES / f))
        for z in (1.0, 0.6, 0.45):
            assert bb.find_cart(cv2.resize(home, None, fx=z, fy=z, interpolation=cv2.INTER_AREA))
    assert bb.find_cart(np.full((900, 1600, 3), 90, np.uint8)) is None
    assert bb._cart_score < CART_THRESHOLD


def test_damage_percent_is_seen_on_logans_screen_and_not_on_an_empty_one():
    import cv2
    import numpy as np
    from cocbot.builder import damage_mask
    screen = np.zeros((900, 1600, 3), np.uint8)
    assert damage_mask(screen, Coords().builder()) is None
    screen[650:760, 1340:1600] = cv2.imread(str(FIXTURES / "bb_damage_1star_38.png"))
    assert damage_mask(screen, Coords().builder()) is not None


def test_builder_battle_ends_when_the_damage_stops_going_up(templates, clock):
    dev = sim.SimDevice(seed=3, battle_seconds=60, start="builder")
    dev.damage_rate, dev.damage_cap = 10, 20          # 20% after 2 s, then nothing
    bot = _bb_bot(templates, dev, stall_seconds=2, wait_after_deploy=40)
    t0 = clock.now                                    # the bot's (virtual) seconds
    bot.cycle()
    assert any("damage hasn't gone up" in line[1] for line in bot.tracker.feed)
    assert clock.now - t0 < 25 and dev.state == "bb_home"


def test_builder_battle_goes_on_while_the_damage_keeps_rising(templates):
    dev = sim.SimDevice(seed=3, battle_seconds=4, start="builder")
    dev.damage_rate = 10
    bot = _bb_bot(templates, dev, stall_seconds=2, wait_after_deploy=40)
    bot.cycle()
    assert not any("damage hasn't" in line[1] for line in bot.tracker.feed)


def test_stage2_drops_late_cards_and_tries_every_other_card_again(templates, monkeypatch):
    from cocbot import builder
    from cocbot.coords import BB_SLOTS
    monkeypatch.setattr(builder, "REDEPLOY_SECONDS", 2.5)
    dev = sim.SimDevice(seed=3, battle_seconds=5, start="builder")
    dev.stage2, dev.late_cards = True, {8: 1.5}       # card 8 slides in after the drop
    bot = _bb_bot(templates, dev, wait_after_deploy=60, stall_seconds=0)
    taps, real = [], dev.tap
    cards = {Coords().builder().bb_card(i): i for i in range(BB_SLOTS)}

    def tap(x, y, wait=None):
        if (x, y) in cards and dev.state == "bb_battle2":
            taps.append(cards[(x, y)])
        real(x, y, wait)
    dev.tap = tap
    bot.cycle()
    feed = [line[1] for line in bot.tracker.feed]
    assert any("came up late: 8" in f for f in feed)
    assert dev.bb_drops and len(dev.bb_drops) == 7 + 3   # hero + 6, then hero + 7 + late 8
    assert any("trying the other cards too: 1, 2, 3, 4, 5, 6" in f for f in feed)
    assert set(range(1, 7)) <= set(taps)


def test_grey_used_cards_count_as_occupied_and_empty_slots_do_not():
    import cv2
    from cocbot.builder import occupied_cards
    bar = cv2.imread(str(FIXTURES / "bb_troop_bar_stage2.png"))
    assert occupied_cards(_on_screen(bar, 760), Coords().builder()) == list(range(9))


class _BBWallScreens:
    """Logan's builder base wall screens (2026-12-04), switched by where the bot taps."""

    def __init__(self, red=False):
        import cv2
        f = FIXTURES
        self.shots = {k: cv2.imread(str(f / f"bb_walls_{k}.jpg"))
                      for k in ("home", "list", "selected", "dialog", "dialog_red")}
        self.state, self.red, self.taps, self.confirmed = "home", red, [], 0

    def screenshot(self):
        if self.state == "dialog" and self.red:
            return self.shots["dialog_red"]
        return self.shots[self.state]

    def swipe(self, *a, **k):
        pass

    def tap(self, x, y, wait=None, allow=False):
        self.taps.append((x, y))
        s = self.state
        if s == "home" and abs(x - 1483) < 40 and abs(y - 712) < 40:
            self.state = "list"
        elif s in ("list", "selected") and x > 1180 and 500 < y < 640:
            self.state = "selected"
        elif s in ("list", "selected") and abs(x - 1577) < 30 and y < 60:
            self.state = "home"
        elif s == "selected" and 650 < x < 900 and 690 < y < 790:
            self.state = "dialog"
        elif s == "dialog" and abs(x - 1254) < 40 and abs(y - 122) < 40:
            self.state = "selected"
        elif s == "dialog" and 690 < x < 935 and 690 < y < 790 and not self.red:
            self.confirmed += 1
            self.state = "list"


def _bb_wall_run(red=False):
    from cocbot import config
    from cocbot.walls import BUILDER_UI, WallUpgrader
    dev = _BBWallScreens(red)
    cfg = load()
    walls = dict(config.BUILDER_DEFAULTS["walls"], max_per_cycle=1)
    up = WallUpgrader(dev, Coords(), vision.Templates(ROOT_TEMPLATES), cfg,
                      wait=lambda s: None, ui=BUILDER_UI, walls_cfg=walls)
    have = [Loot(3_393_314, 5_128_603, 0)]
    up._storage = lambda: have[0] if not dev.confirmed else Loot(3_393_314, 4_728_603, 0)
    got = []
    n = up.run(on_upgrade=got.append)
    return n, dev, up, got


ROOT_TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


def test_builder_base_wall_is_upgraded_through_its_own_menu():
    n, dev, up, got = _bb_wall_run()
    assert n == 1 and dev.confirmed == 1 and got[0].elixir == 400_000
    assert up.row_price == 400_000                       # the cheaper of the two Wall rows
    assert dev.state == "home"                           # the panel closed again


def test_builder_base_wall_with_a_red_price_is_not_confirmed():
    n, dev, _, _ = _bb_wall_run(red=True)
    assert n == 0 and dev.confirmed == 0 and dev.state != "dialog"


def test_builder_base_wall_screens_are_recognised():
    import cv2
    from cocbot.bot import SCREENS
    t = vision.Templates(ROOT_TEMPLATES)
    names = {}
    for k in ("list", "dialog", "dialog_red"):
        img = cv2.imread(str(FIXTURES / f"bb_walls_{k}.jpg"))
        names[k] = next((n for n, tpl in SCREENS
                         if vision.find_one(img, t.get(tpl, warn=False), 0.8)), "unknown")
    assert names == {"list": "bb_builder", "dialog": "bb_upgrade", "dialog_red": "bb_upgrade"}


@pytest.mark.parametrize("name,gold,trophies", [("bb_rewards_118000g_18t.png", 118_000, 18),
                                                ("bb_rewards_30000g_7t.png", 30_000, 7)])
def test_builder_results_read_all_the_zeros(name, gold, trophies):
    import cv2
    import numpy as np
    from types import SimpleNamespace
    from cocbot.builder import BuilderBase
    part = cv2.imread(str(FIXTURES / name))       # logan's results screens, cut at (850, 520)
    img = np.zeros((900, 1600, 3), np.uint8)
    img[520:520 + part.shape[0], 850:850 + part.shape[1]] = part
    bb = BuilderBase(SimpleNamespace(t=vision.Templates(ROOT_TEMPLATES), c=Coords()))
    assert bb.results_loot(img).gold == gold and bb._trophies == trophies


def test_cart_amount_falls_back_to_its_bar_when_the_digits_misread(monkeypatch):
    import cv2
    from types import SimpleNamespace
    from cocbot import builder
    from cocbot.builder import BuilderBase, cart_bar_amount
    win = cv2.imread(str(FIXTURES / "bb_cart_window_511000.jpg"))
    assert abs(cart_bar_amount(win, Coords()) - 511_000) < 15_000
    assert cart_bar_amount(cv2.imread(str(FIXTURES / "bb_cart_window_empty.jpg")), Coords()) is None
    bb = BuilderBase(SimpleNamespace(t=vision.Templates(ROOT_TEMPLATES), c=Coords()))
    assert bb.cart_amount(win) == 511_000                       # digits agree: kept as read
    monkeypatch.setattr(builder, "read_groups", lambda *a, **k: [4420, 1_600_000])
    assert abs(bb.cart_amount(win) - 511_000) < 15_000          # a missed digit: the bar


def test_builder_drops_walk_in_from_the_screen_edge_until_they_land(templates):
    from cocbot.coords import BB_EDGES
    dev = sim.SimDevice(seed=3, battle_seconds=3, start="builder")   # room for retries
    xs = [p[0] for e in BB_EDGES.values() for p in e]
    ys = [p[1] for e in BB_EDGES.values() for p in e]
    cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
    size = lambda x, y: abs(x - cx) / 520 + abs(y - cy) / 290  # noqa: E731
    dev.accept_drop = lambda x, y: size(x, y) < 0.85    # a map smaller than the screen
    bot = _bb_bot(templates, dev, cart_every_minutes=0, wait_after_deploy=30)
    bot.cycle()
    assert len(dev.bb_drops) == 7 and dev.bb_battles == 1
    assert any("Found the edge of the map with the hero" in line[1] for line in bot.tracker.feed)
    assert dev.bb_drop_cards[0] == 0                     # the hero leads
    assert all(size(*p) > 0.6 for p in dev.bb_drops)    # at the map's edge, not in the middle



def test_builder_cards_not_yet_dropped_are_read_by_their_purple_strip():
    """logan's screens: a green map whose troop bar is darker (unused cards ~93 bright, under
    the old cut of 100), the stage 1 bar before the drop, and stage 2 with survivors."""
    import cv2
    from cocbot.builder import available_cards
    c = Coords().builder()
    read = lambda name: available_cards(cv2.imread(str(FIXTURES / name)), c)
    assert read("bb_battle_cards_2356_left.jpg") == [0, 2, 3, 5, 6]
    assert read("bb_zoomed_out_stage1.jpg") == [0, 1, 2, 3, 4, 5, 6]
    assert read("bb_zoomed_out_stage2.jpg") == [7, 8]     # survivors and used cards: no


def test_builder_map_edge_spots_start_out_past_the_red_line_and_red_line_ones_hug_it():
    """logan's stage 1 map: every side's starting spots are clear of the buttons and well
    outside the red no-deploy line; a red line card's spot sits just outside it."""
    import cv2
    import random
    from types import SimpleNamespace
    from cocbot.builder import (BuilderBase, EDGES, RED_MARGIN, hug_red, red_line_hull,
                                red_line_mask, safe_drop_spot)
    c = Coords().builder()
    img = cv2.imread(str(FIXTURES / "bb_zoomed_out_stage1.jpg"))
    hull = red_line_hull(red_line_mask(img, c))
    assert hull is not None
    bb = BuilderBase(SimpleNamespace(settings=lambda: {"builder_base": {}}, c=c),
                     random.Random(1))
    dist = lambda p: cv2.pointPolygonTest(hull, (float(p[0]), float(p[1])), True)  # noqa
    for side in EDGES:
        spots = bb.outer_spots(side, 8, c)
        assert len(spots) == 8 and all(safe_drop_spot(p, c) for p in spots)
        assert all(dist(p) < -40 for p in spots)
        for p in spots:
            q = hug_red(p, hull, RED_MARGIN, c.centre())
            assert -RED_MARGIN - 4 <= dist(q) <= -RED_MARGIN
    stage2 = cv2.imread(str(FIXTURES / "bb_zoomed_out_stage2.jpg"))
    assert red_line_hull(red_line_mask(stage2, c)) is None


def _paste(img, tpl, x, y):
    h, w = tpl.shape[:2]
    img[y:y + h, x:x + w] = tpl
    return (x + w // 2, y + h // 2)


def test_find_match_presses_the_regular_battle_card_not_ranked(templates):
    import numpy as np

    class Dev:
        taps = []

        def resolution(self):
            return 1600, 900

        def tap(self, x, y, wait=None):
            self.taps.append((x, y))
    bot = _bot(templates, Dev())
    btn = templates.get("btn_find_match")[0]
    img = np.full((900, 1600, 3), 40, np.uint8)
    battle = _paste(img, btn, 60, 600)
    _paste(img, btn, 440, 600)                    # Ranked Battle's Find a Match, to the right
    bot.tap_find_match(img)
    assert Dev.taps == [battle]
    blank = np.full((900, 1600, 3), 40, np.uint8)
    _paste(blank, btn, 440, 600)                  # only the ranked one found: use the measured spot
    bot.tap_find_match(blank)
    assert Dev.taps[-1] == bot.c.p("find_match")


def test_confirm_attack_dialog_is_cancelled_never_attacked(templates, tmp_path):
    import shutil
    import cv2
    import numpy as np
    from pathlib import Path
    for f in Path(templates.folder).glob("*.png"):
        shutil.copy(f, tmp_path)
    shipped = Path(__file__).resolve().parent.parent / "templates"
    for n in ("confirm_attack", "btn_cancel"):
        shutil.copy(shipped / f"{n}.png", tmp_path)
    tpl = vision.Templates(tmp_path)
    confirm = np.full((900, 1600, 3), 60, np.uint8)
    _paste(confirm, cv2.imread(str(shipped / "confirm_attack.png")), 640, 250)
    cancel = _paste(confirm, cv2.imread(str(shipped / "btn_cancel.png")), 605, 552)
    home = np.full((900, 1600, 3), 60, np.uint8)
    _paste(home, tpl.get("btn_attack")[0], 40, 760)

    class Dev:
        taps, state = [], "confirm"

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            return (confirm if self.state == "confirm" else home).copy()

        def tap(self, x, y, wait=None):
            self.taps.append((x, y))
            if (x, y) == cancel:
                self.state = "home"
    dev = Dev()
    bot = _bot(tpl, dev)
    bot.go_home()
    assert dev.taps == [cancel]


def test_wall_row_only_counts_at_the_start_of_a_name(templates, monkeypatch):
    """'Wall' matched the 'Wa' of 'Grand Warden' at (1339, 127), inside the gem bar's zone."""
    import numpy as np
    from cocbot import walls
    from cocbot.coords import Coords
    w = walls.WallUpgrader(sim.SimDevice(seed=1), Coords(), templates, load())
    tw = templates.get("builder_wall_entry")[0].shape[1]
    real = (1248 + tw // 2, 300)
    monkeypatch.setattr(walls, "find_all", lambda img, t, thr: [(1339 + tw // 2, 127, 0.95),
                                                                (*real, 0.9)])
    monkeypatch.setattr(walls, "read_number", lambda *a, **k: None)
    hit, _ = w._cheapest_in(np.zeros((900, 1600, 3), np.uint8), 0.8)
    assert hit == real


def test_a_refused_wall_tap_skips_the_pass_instead_of_stopping(templates, monkeypatch):
    from cocbot import bot as botmod
    b = _bot(templates, sim.SimDevice(seed=1))
    b.cfg["walls"]["enabled"] = True

    def refuse(self, **k):
        raise botmod.UnsafeTap("Refused to tap (1339, 127): too close to the gems/Shop.")
    monkeypatch.setattr(botmod.WallUpgrader, "run", refuse)
    b.walls()   # no exception
    assert any("skipped this pass" in line[1] for line in b.tracker.snapshot()["log"])


def test_drops_in_the_shop_zone_move_inward_instead_of_stopping():
    """30 Ice Golems a few % apart reached (1474, 458) on the bottom-right edge, inside the
    Shop button's no-tap zone, and the refused tap stopped the bot."""
    import random
    from cocbot.bot import GuardedDevice
    from cocbot.coords import Coords
    dev = sim.SimDevice(seed=1)
    taps = []
    dev.tap_many = lambda x, y, count, gap=0.08: taps.append((x, y))
    c = Coords()
    g = GuardedDevice(dev, c)
    steps = [attack.DropStep(2, [((1474, 458), 2), ((1300, 580), 1)])]
    assert attack.execute(g, c, steps, rng=random.Random(1), tap_interval=(0, 0)) == 3
    assert all(g.safe(*p) for p in taps) and taps[0] != (1474, 458) and taps[2] == (1300, 580)
    assert abs(taps[0][0] - 1474) < 30          # moved just out of the zone, not far in
    # and a whole one_side plan with 30 of one troop on that edge never leaves the safe area
    from cocbot.config import Army, TroopDrop
    army = Army("t", 1, "one_side", troops=[TroopDrop(0, 30, "main")], spacing=(0.04, 0.05))
    for seed in range(20):
        for st in attack.plan_attack(army, c, side="bottom_right", rng=random.Random(seed)):
            for p, _ in st.drops:
                assert g.safe(*p)                 # main's stretch stops short of the Shop


def test_each_role_has_its_own_stretch_of_the_edge():
    import random
    from cocbot.config import Army, TroopDrop
    from cocbot.coords import Coords
    c = Coords()
    a, b = c.edge("bottom_left")

    def share(p):  # how far along the edge a point is
        return ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / (
            (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2)
    army = Army.from_dict({"name": "t", "strategy": "one_side", "side": "bottom_left",
                           "drop_areas": {"main": [0.5, 0.9]},
                           "troops": [{"slot": 0, "count": 3, "role": "tank"},
                                      {"slot": 1, "count": 20, "role": "main"},
                                      {"slot": 2, "count": 1, "role": "siege"},
                                      {"slot": 3, "count": 1, "role": "hero"},
                                      {"slot": 4, "count": 1, "role": "hero"}]})
    for seed in range(10):
        for st in attack.plan_attack(army, c, rng=random.Random(seed)):
            role = next(t.role for t in army.troops if t.slot == st.slot)
            lo, hi = army.area(role)
            for p, _ in st.drops:
                assert lo - 0.02 <= share(p) <= hi + 0.02, (role, share(p))
    assert army.area("main") == (0.5, 0.9) and army.area("tank") == (0.35, 0.65)
    with pytest.raises(ValueError):
        Army.from_dict({"name": "t", "strategy": "one_side", "drop_areas": {"wizard": [0, 1]}})


def _unknown_screen_bot(templates, tmp_path, with_x):
    import shutil
    import cv2
    import numpy as np
    from pathlib import Path
    for f in Path(templates.folder).glob("*.png"):
        shutil.copy(f, tmp_path)
    shipped = Path(__file__).resolve().parent.parent / "templates"
    for f in shipped.glob("btn_close_x*.png"):
        shutil.copy(f, tmp_path)
    tpl = vision.Templates(tmp_path)
    unknown = np.full((900, 1600, 3), 90, np.uint8)
    x = _paste(unknown, cv2.imread(str(shipped / "btn_close_x_2.png")), 1452, 104) if with_x else None
    home = np.full((900, 1600, 3), 90, np.uint8)
    _paste(home, tpl.get("btn_attack")[0], 40, 760)

    class Dev:
        taps, state = [], "unknown"

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            return (unknown if self.state == "unknown" else home).copy()

        def tap(self, px, py, wait=None):
            self.taps.append((px, py))
            if (px, py) == x:
                self.state = "home"
    dev = Dev()
    b = _bot(tpl, dev)
    b._remeasure = lambda: False
    return b, dev, x


def test_unknown_screen_with_a_close_x_gets_closed(templates, tmp_path):
    b, dev, x = _unknown_screen_bot(templates, tmp_path, with_x=True)
    assert b.go_home() == "home"
    assert dev.taps == [x]


def test_unknown_screen_without_an_x_still_stops_without_tapping(templates, tmp_path, monkeypatch):
    b, dev, _ = _unknown_screen_bot(templates, tmp_path, with_x=False)
    monkeypatch.setattr(b, "stuck", lambda what, img=None: RuntimeError(what))
    with pytest.raises(RuntimeError, match="recognise"):
        b.go_home()
    assert dev.taps == []


def test_star_bonus_crate_is_tapped_open_then_continue(templates, tmp_path):
    import shutil
    import cv2
    import numpy as np
    from pathlib import Path
    for f in Path(templates.folder).glob("*.png"):
        shutil.copy(f, tmp_path)
    shipped = Path(__file__).resolve().parent.parent / "templates"
    for n in ("reward_tap", "btn_continue"):
        shutil.copy(shipped / f"{n}.png", tmp_path)
    tpl = vision.Templates(tmp_path)
    crate = np.full((900, 1600, 3), 70, np.uint8)
    label = _paste(crate, cv2.imread(str(shipped / "reward_tap.png")), 730, 160)
    done = np.full((900, 1600, 3), 70, np.uint8)
    cont = _paste(done, cv2.imread(str(shipped / "btn_continue.png")), 697, 755)
    home = np.full((900, 1600, 3), 70, np.uint8)
    _paste(home, tpl.get("btn_attack")[0], 40, 760)

    class Dev:
        taps, state, crate_taps = [], "crate", 0

        def resolution(self):
            return 1600, 900

        screens_seen_on_crate = 0

        def screenshot(self):
            self.screens_seen_on_crate += self.state == "crate"
            return {"crate": crate, "done": done, "home": home}[self.state].copy()

        def tap(self, x, y, wait=None):
            self.taps.append((x, y))
            if self.state == "crate" and (x, y) == (label[0], label[1] + 280):
                self.crate_taps += 1
                if self.crate_taps == 4:
                    self.state = "done"
            elif self.state == "done" and (x, y) == cont:
                self.state = "home"
    dev = Dev()
    assert _bot(tpl, dev).go_home() == "home"
    assert dev.crate_taps == 4 and dev.taps[-1] == cont
    assert dev.screens_seen_on_crate == 1          # four taps from one look


@pytest.mark.parametrize("name,tpl", [("reward_crate_1", "reward_tap"),
                                      ("reward_crate_2", "reward_tap"),
                                      ("reward_continue", "btn_continue")])
def test_star_bonus_templates_match_logans_screens(name, tpl):
    """Crops of logan's star bonus screens: two different crates under the same "Tap!"."""
    import cv2
    from cocbot.vision import find_one
    img = cv2.imread(str(Path(__file__).parent / "fixtures" / f"{name}.png"))
    t = vision.Templates(Path(__file__).parent.parent / "templates")
    assert find_one(img, t.get(tpl), 0.9)


def test_builder_base_star_bonus_popup_gets_its_okay(tmp_path):
    import cv2
    from cocbot.vision import find_one
    img = cv2.imread(str(FIXTURES / "bb_star_bonus.png"))
    t = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    assert find_one(img, t.get("bb_star_bonus"), 0.9)
    assert find_one(img, t.get("bb_star_bonus_okay"), 0.9)


class _PopupScreens:
    """logan's builder base with the "Notifications: All Builders are busy" popup over it."""

    def __init__(self):
        import cv2
        self.popup = cv2.imread(str(FIXTURES / "bb_notify_popup.jpg"))
        self.home = cv2.imread(str(FIXTURES / "bb_walls_home.jpg"))
        self.open, self.taps = True, []

    def resolution(self):
        return 1600, 900

    def screenshot(self):
        return self.popup if self.open else self.home

    def tap(self, x, y, wait=None, allow=False):
        self.taps.append((x, y))
        if 560 < x < 750 and 570 < y < 650:      # Not now
            self.open = False


def test_notifications_popup_is_dismissed_with_not_now():
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    dev = _PopupScreens()
    bot = _bot(real, dev)
    assert bot.screen()[0] == "notify_popup"     # not bb_home, though Battle shows through
    assert bot.go_home("bb_home") == "bb_home"
    assert len(dev.taps) == 1 and not dev.open


def test_popup_over_a_known_screen_falls_back_to_its_close_x():
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    dev = _PopupScreens()
    real._cache["btn_not_now"] = []              # as if Not now weren't recognised
    bot = _bot(real, dev)
    assert bot.clear_popup(dev.popup)
    x, y = dev.taps[-1]
    assert abs(x - 1126) < 15 and abs(y - 243) < 15   # the popup's red X


def test_my_army_window_with_recipe_tabs_is_recognised_and_its_attack_found():
    """logan's laptop account: My Army sits in a tab row (Saved Recipes, Cookbook) with a
    download icon over the old train_window crop, which then scored 0.79."""
    import cv2
    from types import SimpleNamespace
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    img = cv2.imread(str(FIXTURES / "my_army_tabs.jpg"))
    bot = _bot(real, SimpleNamespace(resolution=lambda: (1600, 900), screenshot=lambda: img))
    assert bot.screen()[0] == "train"
    x, y = vision.find_one(img, real.get("btn_army_attack"), bot.thr())
    assert abs(x - 1365) < 30 and abs(y - 771) < 20


def test_settings_window_over_the_village_is_closed_with_its_x():
    """logan's laptop: something opened Settings; Attack! still matched through the dim,
    and its X (a darker red, with a rim) scored 0.86 against btn_close_x_2."""
    import cv2

    class Dev:
        def __init__(self):
            self.img, self.taps = cv2.imread(str(FIXTURES / "settings_window.jpg")), []

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            return self.img

        def tap(self, x, y, wait=None, allow=False):
            self.taps.append((x, y))

    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    dev = Dev()
    bot = _bot(real, dev)
    assert bot.clear_popup(dev.img)
    x, y = dev.taps[-1]
    assert abs(x - 1357) < 12 and abs(y - 105) < 12


# -- troop bar (read from logan's screenshots) and drop until grey ---------------------------
def _bar_screen(name):
    """A 1600x900 frame with the troop bar strip (rows 740-900) of a real screenshot."""
    import cv2
    import numpy as np
    strip = cv2.imread(str(Path(__file__).parent / "fixtures" / f"troop_bar_{name}.png"))
    img = np.zeros((900, 1600, 3), np.uint8)
    img[740:900] = strip
    return img


@pytest.mark.parametrize("name, kinds", [
    ("full_army", ["troop", "troop", "siege", "hero", "hero", "hero", "hero", "spell", "spell"]),
    # logan's first real run: dragons x9, balloons x12, Minion Prince (faint right side),
    # Archer Queen, rage x4, freeze x3 (light blue, read as a siege machine before)
    ("logan_dragons", ["troop", "troop", "hero", "hero", "spell", "spell"]),
    # balloons, dragons, Battle Blimp, King, Queen, Warden (faint left side), Champion,
    # rage, freeze
    ("logan_siege_4_heroes", ["troop", "troop", "siege", "hero", "hero", "hero", "hero",
                              "spell", "spell"]),
    ("barbarians", ["troop"]),
    ("selected", ["troop"]),
    ("used_and_king", ["troop (used)", "hero"]),
    ("used", ["troop (used)"]),
])
def test_troop_bar_cards_are_read_from_logans_screens(name, kinds):
    from cocbot import troopbar
    cards = troopbar.read(_bar_screen(name))
    assert troopbar.describe(cards) == ", ".join(kinds)
    assert [c.index for c in cards] == list(range(len(kinds)))
    for c in cards:
        assert 86 <= c.right - c.left <= 102


def test_troop_bar_cards_sit_where_the_game_draws_them_not_on_a_fixed_grid():
    from cocbot import troopbar
    cards = troopbar.read(_bar_screen("full_army"))
    # the siege machine, heroes and spells start after wider gaps than the fixed 101 px step
    assert [c.centre_x for c in cards] == pytest.approx(
        [277, 378, 497, 603, 704, 806, 906, 1020, 1120], abs=3)
    assert troopbar.tap_point(cards[7], Coords()) == (cards[7].centre_x, 830)


def test_no_troop_bar_on_screens_without_one():
    import cv2
    import numpy as np
    from cocbot import troopbar
    for f in ["bb_walls_home.jpg", "settings_window.jpg", "my_army_tabs.jpg"]:
        assert troopbar.read(cv2.imread(str(Path(__file__).parent / "fixtures" / f))) == []
    assert troopbar.read(np.zeros((900, 1600, 3), np.uint8)) == []


def test_a_card_going_grey_is_seen():
    from cocbot import troopbar
    king = troopbar.read(_bar_screen("used_and_king"))
    assert troopbar.is_used(_bar_screen("used_and_king"), king[0])
    assert not troopbar.is_used(_bar_screen("used_and_king"), king[1])
    full = troopbar.read(_bar_screen("full_army"))
    assert not any(troopbar.is_used(_bar_screen("full_army"), c) for c in full)


def test_army_is_fitted_to_the_cards_in_the_bar():
    from cocbot.troopbar import Card
    army = Army("t", 1, "one_side", troops=[TroopDrop(0, 12, "tank"), TroopDrop(1, 30, "main"),
                                             TroopDrop(5, 2, "spell")])
    cards = [Card(0, 231, 323, "troop", False), Card(1, 332, 424, "troop", True),
             Card(2, 452, 543, "siege", False), Card(3, 557, 650, "hero", False),
             Card(4, 974, 1066, "spell", False)]
    fitted, notes = attack.fit_to_bar(army, cards)
    got = [(t.slot, t.role, t.count) for t in fitted.troops]
    assert got == [(0, "tank", 12), (2, "siege", 1), (3, "hero", 1), (4, "spell", 3)]
    assert any("Slot 1 is grey" in n for n in notes)
    assert any("slot 5" in n for n in notes)               # listed, but no such card
    assert attack.fit_to_bar(army, []) == (army, [])        # nothing read: army as is


def test_each_card_is_dropped_until_it_goes_grey(monkeypatch):
    import random
    monkeypatch.setattr(attack.time, "sleep", lambda s: None)
    left = {1: 7, 2: 2}                                     # what's really on the cards
    taps, selected = [], [None]

    class Dev:
        def tap(self, x, y, wait=None):
            selected[0] = {100: 1, 200: 2}.get(x)
        def tap_many(self, x, y, n, gap=0.08):
            taps.append((x, y))
            left[selected[0]] = max(0, left[selected[0]] - 1)

    steps = [attack.DropStep(1, [((500, 500), 2), ((600, 500), 2)]),   # plan says 4, has 7
             attack.DropStep(2, [((700, 500), 3), ((800, 500), 3)])]   # plan says 6, has 2
    n = attack.execute(Dev(), Coords(), steps, rng=random.Random(0),
                       cards={1: (100, 830), 2: (200, 830)}, empty=lambda s: left[s] == 0)
    assert left == {1: 0, 2: 0} and n == 9
    # the extra 3 go round the step's spots again; the short card stops after 2
    assert taps[:7] == [(500, 500), (500, 500), (600, 500), (600, 500),
                        (500, 500), (600, 500), (500, 500)]
    assert taps[7:] == [(700, 500), (700, 500)]


def test_drop_until_grey_gives_up_and_heroes_drop_once(monkeypatch):
    import random
    monkeypatch.setattr(attack.time, "sleep", lambda s: None)
    taps = []

    class Dev:
        def tap(self, x, y, wait=None): taps.append(("card", x))
        def tap_many(self, x, y, n, gap=0.08): taps.append((x, y))

    steps = [attack.DropStep(1, [((500, 500), 1)]),
             attack.DropStep(3, [((600, 500), 1)], until_empty=False, ability_after=0.0)]
    attack.execute(Dev(), Coords(), steps, rng=random.Random(0), cards={1: (100, 830)},
                   empty=lambda s: False, max_extra=5)       # a card that never goes grey
    assert taps.count((500, 500)) == 6                       # 1 planned + 5 more, then on
    assert taps[-3:] == [("card", Coords().troop_slot(3)[0]), (600, 500),
                         ("card", Coords().troop_slot(3)[0])]   # hero: once, then ability


def test_bot_reads_the_sim_troop_bar_and_drops_every_card_until_grey(templates):
    from cocbot import troopbar
    dev = sim.SimDevice(seed=1)
    b = _bot(templates, dev)
    army = Army("t", 1, "edge_spread", troops=[TroopDrop(0, 10, "main"), TroopDrop(1, 30, "main")])
    dev.state, dev.troops = "scout", dict(dev.army)
    dev._new_base()
    cards = troopbar.read(dev.screenshot())
    assert troopbar.describe(cards) == "troop, troop, troop, hero"
    on = {"read_troop_bar": True, "drop_until_empty": True}
    fitted, spots, empty = b.read_troop_bar(army, on)
    assert [t.slot for t in fitted.troops] == [0, 1, 2, 3]   # 2 and the hero added
    steps = attack.plan_attack(fitted, b.c, side="bottom_left")
    attack.execute(b.d, b.c, steps, cards=spots, empty=empty, tap_interval=(0, 0))
    assert dev.troops == {0: 0, 1: 0, 2: 0, 3: 0}            # 44, 17 and 13: all down
    assert dev.deployed == sum(dev.army.values())


def test_troop_bar_reading_can_be_turned_off(templates):
    dev = sim.SimDevice(seed=1)
    b = _bot(templates, dev)
    army = Army("t", 1, "edge_spread", troops=[TroopDrop(0, 10, "main")])
    dev.state, dev.troops = "scout", dict(dev.army)
    dev._new_base()
    assert b.read_troop_bar(army, {}) == (army, None, None)    # off by default
    assert b.read_troop_bar(army, {"read_troop_bar": False}) == (army, None, None)
    fitted, spots, empty = b.read_troop_bar(army, {"read_troop_bar": True})
    assert spots and empty is None


def test_dropping_stops_when_the_troop_bar_is_gone(monkeypatch):
    import random
    monkeypatch.setattr(attack.time, "sleep", lambda s: None)
    taps = []

    class Dev:
        def tap(self, x, y, wait=None): pass
        def tap_many(self, x, y, n, gap=0.08): taps.append((x, y))

    steps = [attack.DropStep(1, [((500, 500), 5)]), attack.DropStep(2, [((600, 500), 5)])]
    answers = iter([False, False, "gone"])
    n = attack.execute(Dev(), Coords(), steps, rng=random.Random(0),
                       empty=lambda s: next(answers))
    assert n == 3 and len(taps) == 3            # no more taps once the battle is over


def test_a_card_is_unsure_when_the_screen_has_no_troop_bar():
    import numpy as np
    from cocbot import troopbar
    king = troopbar.read(_bar_screen("used_and_king"))
    assert troopbar.state(_bar_screen("used_and_king"), king[1]) == "colour"
    assert troopbar.state(_bar_screen("used_and_king"), king[0]) == "grey"
    assert troopbar.state(np.zeros((900, 1600, 3), np.uint8), king[1]) == "unsure-grey"
    sky = np.full((900, 1600, 3), (200, 120, 40), np.uint8)   # no bar, nothing grey
    assert troopbar.state(sky, king[1]) == "unsure"


def test_a_selected_card_drawn_wider_is_still_seen():
    # logan's first run: card 0 read 10 px narrower than it's drawn once selected, and the
    # attack stopped after its first card
    from cocbot import troopbar
    from cocbot.troopbar import Card
    img = _bar_screen("selected")                     # selected: sides at ~246 and ~344
    assert troopbar.state(img, Card(0, 243, 335, "troop", False)) == "colour"


def test_an_unseen_card_drops_its_planned_count_and_the_next_card_still_drops(monkeypatch):
    import random
    monkeypatch.setattr(attack.time, "sleep", lambda s: None)
    taps = []

    class Dev:
        def tap(self, x, y, wait=None): pass
        def tap_many(self, x, y, n, gap=0.08): taps.append((x, y))

    steps = [attack.DropStep(1, [((500, 500), 4)]), attack.DropStep(2, [((600, 500), 2)])]
    answers = {1: "unknown", 2: False}
    left = [3]

    def empty(slot):
        if slot == 2:
            left[0] -= 1
            return left[0] == 0
        return answers[slot]

    n = attack.execute(Dev(), Coords(), steps, rng=random.Random(0), empty=empty)
    assert taps == [(500, 500)] * 4 + [(600, 500)] * 3 and n == 7


def test_bot_keeps_dropping_while_the_battle_is_on_even_if_a_card_isnt_seen(templates, monkeypatch):
    import numpy as np
    from cocbot import troopbar
    dev = sim.SimDevice(seed=1)
    b = _bot(templates, dev)
    army = Army("t", 1, "edge_spread", troops=[TroopDrop(0, 10, "main"), TroopDrop(1, 10, "main")])
    dev.state, dev.troops = "scout", dict(dev.army)
    dev._new_base()
    fitted, spots, empty = b.read_troop_bar(army, {"read_troop_bar": True,
                                                   "drop_until_empty": True})
    monkeypatch.setattr(troopbar, "state", lambda img, card: "unsure")
    assert empty(0) == "unknown"                          # scouting screen: battle is on
    dev.state = "results"
    assert empty(1) == "gone"                             # battle over: stop dropping
    monkeypatch.setattr(troopbar, "state", lambda img, card: "unsure-grey")
    dev.state = "battle"
    assert empty(0) is True                               # faded grey card: it's used up


def test_army_roles_that_cant_fit_the_card_follow_the_card():
    from cocbot.troopbar import Card
    # army written for a bar with a siege machine; the game's bar has none, so every slot
    # after the troops is one off
    army = Army("t", 1, "one_side", troops=[TroopDrop(0, 9, "main"), TroopDrop(1, 12, "main"),
                                             TroopDrop(2, 1, "siege"), TroopDrop(3, 1, "hero"),
                                             TroopDrop(4, 1, "hero"), TroopDrop(5, 4, "spell"),
                                             TroopDrop(6, 3, "spell")])
    kinds = ["troop", "troop", "hero", "hero", "spell", "spell"]
    cards = [Card(i, 238 + 101 * i, 330 + 101 * i, k, False) for i, k in enumerate(kinds)]
    fitted, notes = attack.fit_to_bar(army, cards)
    assert [(t.slot, t.role) for t in fitted.troops] == [
        (0, "main"), (1, "main"), (2, "hero"), (3, "hero"), (4, "spell"), (5, "spell")]
    assert fitted.troops[4].count == 3          # a hero's count of 1 isn't a spell count
    assert any("Slot 2 is a hero" in n for n in notes) and any("slot 6" in n for n in notes)


def test_rows_drop_in_the_army_order_not_the_troop_bar_order():
    # logan: balloons (card 1) listed above dragons (card 0) must drop first
    import random
    from cocbot.troopbar import Card
    army = Army("t", 1, "one_side", side="top_left",
                troops=[TroopDrop(1, 12, "main"), TroopDrop(0, 9, "main"),
                        TroopDrop(3, 1, "hero"), TroopDrop(2, 1, "hero"),
                        TroopDrop(4, 4, "spell"), TroopDrop(5, 3, "spell")])
    kinds = ["troop", "troop", "hero", "hero", "spell", "spell"]
    cards = [Card(i, 238 + 101 * i, 330 + 101 * i, k, False) for i, k in enumerate(kinds)]
    fitted, _ = attack.fit_to_bar(army, cards)
    assert [t.slot for t in fitted.troops] == [1, 0, 3, 2, 4, 5]
    steps = attack.plan_attack(fitted, Coords(), side="top_left", rng=random.Random(0))
    assert [s.slot for s in steps] == [1, 0, 3, 2, 4, 5]


def test_troops_are_dragged_along_their_spots_and_spells_and_heroes_tapped(monkeypatch):
    import random
    monkeypatch.setattr(attack.time, "sleep", lambda s: None)
    calls = []

    class Dev:
        def tap(self, x, y, wait=None): calls.append(("card", x, y))
        def tap_many(self, x, y, n, gap=0.08): calls.append(("tap", x, y))
        def drag(self, path, hold, seconds, end_hold=0.0):
            calls.append(("drag", path, hold, seconds, end_hold))

    c = Coords()
    a, b = c.edge("top_left")
    pts = attack.points_on_edge(a, b, 4)
    steps = [attack.DropStep(0, [(p, 3) for p in pts]),
             attack.DropStep(3, [((700, 300), 1)], until_empty=False),
             attack.DropStep(4, [((600, 400), 2)], drag=False)]
    n = attack.execute(Dev(), c, steps, rng=random.Random(0), tap_interval=(0.1, 0.2),
                       drag={"hold": 0.5, "end_hold": 0.3})
    drags = [x for x in calls if x[0] == "drag"]
    assert len(drags) == 1 and n == 12 + 1 + 2
    path, hold, seconds, end = drags[0][1:]
    assert path[0] == pts[0] and path[-1] == pts[-1] and hold == 0.5 and end == 0.3
    assert all(abs(p[0] - q[0]) <= attack.DRAG_SAMPLE + 1 and abs(p[1] - q[1]) <= attack.DRAG_SAMPLE + 1
               for p, q in zip(path, path[1:]))           # moved along the line in small steps
    assert 12 * 0.1 - 0.5 <= seconds <= 12 * 0.2 - 0.5   # about tap_interval per unit
    assert [x for x in calls if x[0] == "tap"] == [("tap", 700, 300), ("tap", 600, 400),
                                                    ("tap", 600, 400)]


def test_drags_on_different_edges_are_separate_and_never_cross_the_base():
    c = Coords()
    pts = []
    for e in ("top_left", "bottom_right"):
        pts += [(p, 2) for p in attack.points_on_edge(*c.edge(e), 3)]
    runs = attack.drag_runs(pts, c)
    assert len(runs) == 2 and all(len(r) == 3 for r in runs)


def test_a_drag_never_starts_or_passes_in_a_no_tap_zone(templates):
    from cocbot.bot import GuardedDevice
    dev = sim.SimDevice(seed=1)
    c = Coords()
    g = GuardedDevice(dev, c)
    a, b = c.edge("bottom_right")            # ends under the Shop button
    path = attack.safe_path(g, c, [a, b])
    assert path and all(g.safe(*p) for p in path)
    for x, y in path:                         # and on the battlefield
        assert 40 <= x <= 1560 and 60 <= y <= 760
    import pytest as _p
    with _p.raises(RuntimeError):            # the guard refuses an unsafe drag outright
        g.drag([(1474, 458), (1500, 470)] + [(1570, 860)], hold=0, seconds=0)


def test_bot_drags_the_sim_army_and_the_attack_goes_on(templates):
    dev = sim.SimDevice(seed=3)
    b = _bot(templates, dev)
    from cocbot import config as cfgmod
    army = cfgmod.active_army(b.cfg)
    b.go_home()
    base = b.find_target(army)
    b.fight(army, base)
    assert dev.drags and dev.deployed > 0 and b.tracker.attacks == 1


class _StarBonusScreens:
    """logan's village with the "Star Bonus received!" popup (Claim button) over it: the
    Battle button still shows through, which once left the bot pressing Battle in vain."""

    def __init__(self):
        import cv2
        self.popup = cv2.imread(str(FIXTURES / "star_bonus_claim.jpg"))
        self.home = cv2.imread(str(FIXTURES / "home_full_th3.jpg"))
        self.open, self.taps = True, []

    def resolution(self):
        return 1600, 900

    def screenshot(self):
        return self.popup if self.open else self.home

    def tap(self, x, y, wait=None, allow=False):
        self.taps.append((x, y))
        if 690 < x < 920 and 675 < y < 755:      # Claim
            self.open = False


def test_village_star_bonus_popup_is_recognised_not_home():
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    bot = _bot(real, _StarBonusScreens())
    assert bot.screen()[0] == "star_bonus"


def test_village_star_bonus_popup_gets_claimed():
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    dev = _StarBonusScreens()
    assert _bot(real, dev).go_home() == "home"
    assert len(dev.taps) == 1 and not dev.open


def test_builder_base_star_bonus_is_not_taken_for_the_village_one():
    import cv2
    from cocbot.vision import find_one
    img = cv2.imread(str(FIXTURES / "bb_star_bonus.png"))
    t = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    assert not find_one(img, t.get("star_bonus"), 0.75)
    assert not find_one(img, t.get("btn_claim"), 0.75)


def _crate_without_label():
    """logan's star bonus crate in the half second its blinking "Tap!" is off."""
    import cv2
    img = cv2.imread(str(FIXTURES / "reward_crate_pins.jpg"))
    img[150:205, 715:835] = img[150:205, 600:720]   # paint the label over with the wall
    return img


def test_star_bonus_crate_is_known_while_tap_blinks_off():
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    import cv2
    with_label = cv2.imread(str(FIXTURES / "reward_crate_pins.jpg"))

    class Dev:
        def __init__(self, img):
            self.img = img

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            return self.img
    assert _bot(real, Dev(with_label)).screen()[0] == "reward_crate"
    assert _bot(real, Dev(_crate_without_label())).screen()[0] == "reward_crate"


def test_crate_is_tapped_by_its_pin_bar_when_tap_is_off():
    import cv2
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    crate, home = _crate_without_label(), cv2.imread(str(FIXTURES / "home_full_th3.jpg"))

    class Dev:
        taps = []

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            return home if len(self.taps) >= 4 else crate

        def tap(self, x, y, wait=None, allow=False):
            self.taps.append((x, y))
    dev = Dev()
    assert _bot(real, dev).go_home() == "home"
    assert len(dev.taps) == 4
    for x, y in dev.taps:                       # on the crate, not the "Tap!" spot or table
        assert 650 < x < 930 and 330 < y < 560


def test_battle_press_clears_a_crate_that_came_in_late():
    """Claim -> village for two frames -> the crate: Battle must not give up on it."""
    import cv2
    import numpy as np
    from cocbot.bot import Bot
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    crate = _crate_without_label()
    home = cv2.imread(str(FIXTURES / "home_full_th3.jpg"))
    mp = cv2.imread(str(FIXTURES / "multiplayer_th1.jpg"))

    class Dev:
        state, crate_taps, taps = "crate", 0, []

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            return {"crate": crate, "home": home, "mp": mp}[self.state]

        def tap(self, x, y, wait=None, allow=False):
            self.taps.append((x, y))
            if self.state == "crate":
                self.crate_taps += 1
                if self.crate_taps == 4:
                    self.state = "home"
            elif self.state == "home":
                self.state = "mp"
    dev = Dev()
    bot = _bot(real, dev)
    scout = np.full((900, 1600, 3), 70, np.uint8)
    _paste(scout, real.get("btn_next")[0], 1300, 700)
    crate_shot = {"scout": scout}
    Dev.screenshot = lambda self: {"crate": crate, "home": home, "mp": mp,
                                   **crate_shot}[self.state]

    def find_match(img):
        dev.state = "scout"
    bot.tap_find_match = find_match
    assert bot._open_scouting() is not None
    assert dev.crate_taps == 4 and dev.state == "scout"


class _RewardScreens:
    """logan's battle with "Pick a Reward!" up (event, 30/70/100% damage). A tap on a
    card closes it; `shows` is how many more times it comes back (on the next tap)."""

    def __init__(self, shows: int = 1):
        import cv2
        self.overlay = cv2.imread(str(FIXTURES / "reward_pick_battle.jpg"))
        self.plain = self.overlay.copy()
        self.plain[80:220, 450:1150] = (40, 120, 60)    # the banner gone: battle only
        self.open, self.shows, self.taps = shows > 0, shows - 1, []

    def resolution(self):
        return 1600, 900

    def screenshot(self):
        return self.overlay if self.open else self.plain

    def tap(self, x, y, wait=None, allow=False):
        self.taps.append((x, y))
        if self.open and 270 < y < 690:
            self.open = False
        elif self.shows > 0:      # a drop: the next milestone's cards come up after it
            self.shows -= 1
            self.open = True

    def tap_many(self, x, y, count, gap=0.08):
        self.tap(x, y)


def _real_bot(dev):
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    return _bot(real, dev)


def test_pick_a_reward_banner_is_recognised_only_on_its_screen():
    dev = _RewardScreens()
    bot = _real_bot(dev)
    assert bot.reward_showing(dev.overlay)
    assert not bot.reward_showing(dev.plain)
    import cv2
    for other in ("star_bonus_claim.jpg", "home_full_th3.jpg", "settings_window.jpg",
                  "bb_notify_popup.jpg"):
        assert not bot.reward_showing(cv2.resize(cv2.imread(str(FIXTURES / other)), (1600, 900)))


def test_rewards_left_left_then_far_right_and_count_resets_each_battle():
    dev = _RewardScreens(shows=3)
    bot = _real_bot(dev)
    bot.cfg["battle"]["reward_picks"] = ["left", "left", "right"]
    bot.d.before_tap = bot._guard_rewards
    for _ in range(3):
        bot.d.tap_many(800, 450, 1)       # a drop: the cards are picked before it lands
    left, right = bot.c.p("reward_left"), bot.c.p("reward_right")
    assert dev.taps == [left, (800, 450), left, (800, 450), right, (800, 450)]
    bot._reward_picks = 0                 # what fight() does at each battle's start
    dev.open = True
    assert bot.pick_reward() and dev.taps[-1] == left


def test_no_reward_tap_without_the_banner():
    dev = _RewardScreens(shows=0)
    bot = _real_bot(dev)
    bot.d.before_tap = bot._guard_rewards
    bot.d.tap(800, 450)
    assert dev.taps == [(800, 450)] and bot._reward_picks == 0


def test_a_reward_that_wont_close_stops_the_bot(tmp_path, monkeypatch):
    dev = _RewardScreens()
    dev.tap = lambda x, y, wait=None, allow=False: dev.taps.append((x, y))   # ignored
    bot = _real_bot(dev)
    bot.cfg["battle"]["reward_picks"] = ["left"]
    monkeypatch.setattr(bot, "stuck", lambda what, img=None: RuntimeError(what))
    with pytest.raises(RuntimeError, match="Pick a Reward"):
        bot.pick_reward()
    assert len(dev.taps) == 3 and set(dev.taps) == {bot.c.p("reward_left")}


def test_reward_picks_setting_overrides_the_order():
    bot = _real_bot(_RewardScreens())
    bot.cfg["battle"]["reward_picks"] = ["middle"]
    assert [bot.reward_side(n) for n in range(3)] == ["middle"] * 3


def test_gem_offer_is_found_and_closed_by_its_x_on_logans_screenshot():
    """logan, 2026-12-13: Confirm on a 4,000,000 elixir wall without the elixir opened
    "You need more Elixir / Buy the missing 1951688 Elixir? [435 gems]"."""
    import cv2
    from cocbot.walls import gem_offer_close_point
    img = cv2.imread(str(FIXTURES / "walls_gem_offer_elixir.jpg"))
    x, y = gem_offer_close_point(img, vision.Templates(ROOT_TEMPLATES), Coords())
    assert abs(x - 1075) <= 8 and abs(y - 303) <= 8      # the red X
    assert not (650 <= x <= 950 and 480 <= y <= 630)      # nowhere near the gem button
    home = cv2.imread(str(FIXTURES / "home_full_th3.jpg"))
    assert gem_offer_close_point(home, vision.Templates(ROOT_TEMPLATES), Coords()) is None


def test_wall_dialog_charge_icon_is_read_as_elixir_on_logans_screenshot(templates):
    import cv2
    from cocbot.walls import WallUpgrader
    img = cv2.imread(str(FIXTURES / "walls_gem_offer_elixir.jpg"))
    w = WallUpgrader(sim.SimDevice(seed=1), Coords(), vision.Templates(ROOT_TEMPLATES), load())
    assert w._dialog_charge(img)[1] == "elixir"


def test_walls_never_confirm_a_dialog_that_costs_more_than_storage(templates):
    from cocbot.walls import WallUpgrader
    cfg = load()
    cfg["walls"].update(keep_gold=0, keep_elixir=500_000)
    w = WallUpgrader(sim.SimDevice(seed=1), Coords(), templates, cfg)
    w._dialog_charge = lambda img=None: (4_000_000, "elixir")
    assert "only 2,048,312" in w._short_of(Loot(9_000_000, 2_048_312, 0), "gold")
    assert "keep_elixir" in w._short_of(Loot(0, 4_200_000, 0), "elixir")
    assert w._short_of(Loot(0, 4_600_000, 0), "elixir") is None
    w._dialog_charge = lambda img=None: (None, None)   # unreadable: the other checks decide
    assert w._short_of(Loot(0, 0, 0), "gold") is None


def test_walls_close_a_gem_offer_and_never_buy(templates):
    """Confirm without enough loot (the red-price check missed it) offers the rest for
    gems: close that offer with its X, then the Wall dialog, and get home."""
    dev, notes = sim.SimDevice(seed=1), []
    dev.storage["gold"] = dev.storage["elixir"] = 100_000  # less than a sim wall costs
    dev.red_price, dev.gem_offer = False, True
    assert _walls(templates, dev, notes).run() == 0
    assert dev.gems_spent == 0 and dev.wrong_upgrades == 0
    assert dev.state == "home" and any("for gems" in m for m in notes)
    assert not any("didn't drop" in m for m in notes)  # Confirm wasn't pressed again


def test_go_home_closes_a_gem_offer_with_its_x(templates):
    dev = sim.SimDevice(seed=1)
    dev.state, dev.pending, dev.gem_offer = "gem_offer", "elixir", True
    assert _bot(templates, dev).go_home() == "home"
    assert dev.gems_spent == 0


def test_walls_try_gold_when_the_elixir_price_is_too_high(templates):
    dev, notes = sim.SimDevice(seed=1), []
    dev.storage["elixir"] = 100_000
    dev.keep_selection = True
    w = _walls(templates, dev, notes)
    w.w["resource"], w.next_resource = "alternate", "elixir"
    w.w["max_per_cycle"] = 1
    assert w.run() == 1
    assert dev.storage["gold"] == 5_200_000 - 300_000 and dev.storage["elixir"] == 100_000


def test_loot_is_not_read_from_a_village_frame_mid_scouting(templates):
    """logan, 2026-12-13: bases skipped as "gold 0" that had gold. A passing frame of the
    village (or numbers not in yet) must not be read as the base's loot."""
    import cv2
    dev = sim.SimDevice(seed=3)
    b = _bot(templates, dev)
    b.go_home()
    b._open_scouting()
    real = dev.screenshot
    village = cv2.imread(str(FIXTURES / "home_full_th3.jpg"))
    frames = [village]
    dev.screenshot = lambda: frames.pop() if frames else real()
    img, base = b.read_scouted_loot()
    assert base.gold > 0 and base.elixir > 0 and not frames


def test_open_scouting_carries_on_when_already_scouting(templates):
    """logan, 2026-12-13 13:18: stopped with "Multiplayer didn't show" while scouting."""
    dev = sim.SimDevice(seed=3)
    b = _bot(templates, dev)
    b.go_home()
    assert b._open_scouting() is not None     # a real scouting screen with a base
    taps = []
    real_tap = dev.tap
    dev.tap = lambda x, y, wait=None, **k: (taps.append((x, y)), real_tap(x, y, wait))
    assert b._open_scouting() is not None and dev.state == "scout" and not taps


def test_open_scouting_carries_on_from_multiplayer(templates):
    """logan, 2026-12-13 13:29: Multiplayer was open when the bot stopped."""
    dev = sim.SimDevice(seed=3)
    b = _bot(templates, dev)
    dev.state = "multiplayer"
    assert b._open_scouting() is not None and dev.state == "scout"


def test_open_scouting_takes_scouting_right_after_battle(templates):
    """Multiplayer went by between looks: the scouting screen after Battle is fine too."""
    dev = sim.SimDevice(seed=3)
    b = _bot(templates, dev)
    b.go_home()
    real_tap = dev.tap

    def tap(x, y, wait=None, **k):
        real_tap(x, y, wait)
        if dev.state == "multiplayer":      # the game moves on before the bot looks
            dev.tap = real_tap
            b.tap_find_match(dev.screenshot())
    dev.tap = tap
    assert b._open_scouting() is not None and dev.state == "scout"


class _EndBattleDialog:
    """logan, 2026-12-13: "End Battle?" (Cancel / Okay) sat open for the rest of the battle.
    Okay closes it to the results screen unless `ignore` taps are swallowed first."""

    def __init__(self, ignore: int = 0):
        import cv2
        import numpy as np
        self.dialog = cv2.imread(str(FIXTURES / "end_battle_dialog.jpg"))
        real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
        self.results = np.full((900, 1600, 3), 60, np.uint8)
        _paste(self.results, real.get("btn_return_home")[0], 800, 800)
        self.open, self.ignore, self.taps = True, ignore, []

    def resolution(self):
        return 1600, 900

    def screenshot(self):
        return self.dialog if self.open else self.results

    def tap(self, x, y, wait=None, allow=False):
        self.taps.append((x, y))
        if 830 < x < 1070 and 510 < y < 610:     # Okay
            if self.ignore:
                self.ignore -= 1
            else:
                self.open = False


def test_end_battle_dialog_is_recognised():
    assert _real_bot(_EndBattleDialog()).screen()[0] == "end_confirm"


def test_end_battle_presses_okay_on_an_open_dialog_and_not_end_battle():
    dev = _EndBattleDialog(ignore=1)
    _real_bot(dev).end_battle()
    assert not dev.open and all(830 < x < 1070 for x, _ in dev.taps)


def test_waiting_for_results_presses_okay_on_the_dialog():
    dev = _EndBattleDialog()
    assert _real_bot(dev).wait_results(timeout=10) is not None and not dev.open


def test_end_battle_dialog_that_wont_close_stops_the_bot(monkeypatch):
    dev = _EndBattleDialog(ignore=99)
    bot = _real_bot(dev)
    monkeypatch.setattr(bot, "stuck", lambda what, img=None: RuntimeError(what))
    with pytest.raises(RuntimeError, match="End Battle"):
        bot.wait_results(timeout=60)
    assert len(dev.taps) == 4


class _EndBattleIgnored:
    """logan, 2026-12-13 21:02: End Battle taps didn't open "End Battle?", and the bot's
    Okay taps at the dialog's spot landed on the battlefield ("No Spells left").
    The first `ignore` End Battle taps do nothing; the next opens the dialog."""

    def __init__(self, ignore: int):
        import cv2
        import numpy as np
        self.battle = cv2.imread(str(FIXTURES / "battle_no_dialog.jpg"))
        self.dialog = cv2.imread(str(FIXTURES / "end_battle_dialog.jpg"))
        real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
        self.results = np.full((900, 1600, 3), 60, np.uint8)
        _paste(self.results, real.get("btn_return_home")[0], 800, 800)
        self.state, self.ignore, self.taps = "battle", ignore, []

    def resolution(self):
        return 1600, 900

    def screenshot(self):
        return getattr(self, self.state)

    def tap(self, x, y, wait=None, allow=False):
        self.taps.append((x, y))
        if self.state == "battle" and x < 200 and 680 < y < 740:     # End Battle
            if self.ignore:
                self.ignore -= 1
            else:
                self.state = "dialog"
        elif self.state == "dialog" and 830 < x < 1070 and 510 < y < 610:   # Okay
            self.state = "results"


def _okay_spot(tap):
    return 830 < tap[0] < 1070 and 510 < tap[1] < 610


def test_end_battle_button_is_dimmed_only_behind_a_dialog():
    import cv2
    bot = _real_bot(_EndBattleIgnored(0))
    assert bot.end_button_dimmed(cv2.imread(str(FIXTURES / "end_battle_dialog.jpg")))
    assert not bot.end_button_dimmed(cv2.imread(str(FIXTURES / "battle_no_dialog.jpg")))


def test_end_battle_presses_it_again_and_never_taps_okay_on_the_battlefield(monkeypatch):
    from cocbot import bot as botmod
    monkeypatch.setattr(botmod, "END_REPRESS", 0.2)
    dev = _EndBattleIgnored(ignore=2)
    _real_bot(dev).end_battle()
    assert dev.state == "results"
    ends = [t for t in dev.taps if t[0] < 200]
    assert len(ends) == 3 and len(dev.taps) == 4 and _okay_spot(dev.taps[-1])


def test_end_battle_that_never_opens_the_dialog_stops_without_blind_okays(monkeypatch):
    from cocbot import bot as botmod
    monkeypatch.setattr(botmod, "END_REPRESS", 0.2)
    dev = _EndBattleIgnored(ignore=99)
    bot = _real_bot(dev)
    monkeypatch.setattr(bot, "stuck", lambda what, img=None: RuntimeError(what))
    with pytest.raises(RuntimeError, match="dialog never came up"):
        bot.end_battle()
    assert len(dev.taps) == botmod.END_PRESSES and not any(_okay_spot(t) for t in dev.taps)


def test_battle_press_through_a_flickering_star_bonus_and_crate(monkeypatch):
    """logan's log, 2026-12-14 01:33: the Star Bonus popup and then its crate each read
    as the village every few frames ("star_bonus, home, home, star_bonus", "crate,
    home"). Battle presses on those frames were swallowed, used up all three tries, and
    the bot stopped with "Multiplayer screen didn't show" in front of the crate."""
    import cv2
    import numpy as np
    from cocbot import bot as botmod
    monkeypatch.setattr(botmod, "HOME_RECHECK", 0.0, raising=False)
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    popup = cv2.resize(cv2.imread(str(FIXTURES / "star_bonus_claim.jpg")), (1600, 900))
    crate = _crate_without_label()
    home = cv2.imread(str(FIXTURES / "home_full_th3.jpg"))
    mp = cv2.imread(str(FIXTURES / "multiplayer_th1.jpg"))
    scout = np.full((900, 1600, 3), 70, np.uint8)
    _paste(scout, real.get("btn_next")[0], 1300, 700)
    claim = vision.find_one(popup, real.get("btn_claim"), 0.9)
    assert claim
    dim = (home * 0.5).astype(np.uint8)    # the popup's backdrop: Battle still matches

    class Dev:
        state, crate_taps, shots, swallowed = "popup", 0, 0, 0

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            self.shots += 1
            if self.state in ("popup", "crate"):   # the dimmed village reads through
                if self.shots % 3 != 1:
                    return dim
                return popup if self.state == "popup" else crate
            return {"home": home, "mp": mp, "scout": scout}[self.state]

        def tap(self, x, y, wait=None, allow=False):
            if self.state == "popup":
                if abs(x - claim[0]) < 60 and abs(y - claim[1]) < 40:
                    self.state = "crate"
                else:
                    self.swallowed += 1          # Battle, under the popup
            elif self.state == "crate":
                self.crate_taps += 1
                if self.crate_taps == 4:
                    self.state = "home"
            elif self.state == "home":
                self.state = "mp"
    dev = Dev()
    bot = _bot(real, dev)

    def find_match(img):
        dev.state = "scout"
    bot.tap_find_match = find_match
    assert bot._open_scouting() is not None
    assert dev.crate_taps == 4 and dev.state == "scout"


def test_village_behind_a_popup_reads_as_covered_not_home():
    import cv2
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")

    class Dev:
        img = None

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            return self.img
    dev = Dev()
    bot = _bot(real, dev)
    dev.img = cv2.imread(str(FIXTURES / "home_full_th3.jpg"))
    assert bot.screen()[0] == "home"
    for f in ("settings_window.jpg", "star_bonus_claim.jpg"):
        dev.img = cv2.resize(cv2.imread(str(FIXTURES / f)), (1600, 900))
        assert bot.screen()[0] in ("covered", "star_bonus"), f
    dev.img = (cv2.imread(str(FIXTURES / "home_full_th3.jpg")) * 0.5).astype("uint8")
    assert bot.screen()[0] == "covered"


def test_rewards_are_random_unless_reward_picks_is_set():
    from cocbot.bot import REWARD_SIDES
    bot = _real_bot(_RewardScreens())
    bot.cfg["battle"].pop("reward_picks", None)
    sides = {bot.reward_side(n % 3) for n in range(60)}
    assert sides == set(REWARD_SIDES)


def test_first_star_while_deploying_stops_the_drops():
    """logan, 2026-12-14: sometimes the battle didn't end after the first star: the bot
    went on dropping. A drop tap now checks for the star first."""
    import cv2
    from cocbot.bot import StarEarned
    star = cv2.imread(str(FIXTURES / "battle_no_dialog.jpg"))      # 1 star, 34%
    plain = cv2.imread(str(FIXTURES / "reward_pick_battle.jpg")).copy()
    plain[80:220, 450:1150] = (40, 120, 60)                        # no banner, 0 stars

    class Dev:
        img, taps = plain, []

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            return self.img

        def tap(self, x, y, wait=None, allow=False):
            self.taps.append((x, y))
    dev = Dev()
    bot = _real_bot(dev)
    bot.d.before_tap = bot._guard_rewards
    bot._deploying = True
    bot.d.tap(700, 400)
    dev.img = star
    with pytest.raises(StarEarned):
        bot.d.tap(710, 400)
    assert dev.taps == [(700, 400)]
    bot._deploying = False                 # End Battle's own taps go through
    bot.d.tap(96, 712)
    assert dev.taps[-1] == (96, 712)


def test_my_army_after_find_match_gets_its_attack_pressed(monkeypatch):
    """logan's log, 2026-12-14 04:16: Find a Match -> the village read 3 times while My
    Army came in -> Battle again -> My Army -> stuck. Now: wait it out, press Attack!."""
    import cv2
    import numpy as np
    from cocbot import bot as botmod
    monkeypatch.setattr(botmod, "HOME_RECHECK", 0.0)
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    home = cv2.imread(str(FIXTURES / "home_full_th3.jpg"))
    mp = cv2.imread(str(FIXTURES / "multiplayer_th1.jpg"))
    army = cv2.imread(str(FIXTURES / "my_army_after_find_match.jpg"))
    scout = np.full((900, 1600, 3), 70, np.uint8)
    _paste(scout, real.get("btn_next")[0], 1300, 700)

    class Dev:
        state, home_frames, taps = "home", 0, []

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            if self.state == "slow":          # My Army takes 4 village frames to come in
                self.home_frames += 1
                if self.home_frames > 4:
                    self.state = "army"
                    return army
                return home
            return {"home": home, "mp": mp, "army": army, "scout": scout}[self.state]

        def tap(self, x, y, wait=None, allow=False):
            self.taps.append((x, y))
            if self.state == "home":
                self.state = "mp"
            elif self.state == "mp":
                self.state = "slow"
            elif self.state == "army" and 1220 < x < 1490 and 740 < y < 800:
                self.state = "scout"
    dev = Dev()
    assert _real_bot(dev)._open_scouting() is not None and dev.state == "scout"


def test_single_my_army_frames_on_the_village_dont_stop_battle(monkeypatch):
    """logan's second account, 2026-12-14 06:12: single frames read as My Army ("train")
    on the plain village; the bot pressed My Army's Attack! spot on the village each time,
    never pressed Battle and stopped. Now a My Army read must hold before Attack! is
    pressed, and Battle goes on."""
    import cv2
    import numpy as np
    from cocbot import bot as botmod
    monkeypatch.setattr(botmod, "HOME_RECHECK", 0.0)
    real = vision.Templates(Path(__file__).resolve().parent.parent / "templates")
    home = cv2.imread(str(FIXTURES / "home_logerator2.jpg"))
    army = cv2.imread(str(FIXTURES / "my_army_after_find_match.jpg"))
    mp = cv2.imread(str(FIXTURES / "multiplayer_th1.jpg"))
    scout = np.full((900, 1600, 3), 70, np.uint8)
    _paste(scout, real.get("btn_next")[0], 1300, 700)

    class Dev:
        state, shots, taps = "home", 0, []

        def resolution(self):
            return 1600, 900

        def screenshot(self):
            self.shots += 1
            if self.state == "home":            # every 4th frame: a stray My Army frame
                return army if self.shots % 4 == 1 else home
            return {"mp": mp, "scout": scout}[self.state]

        def tap(self, x, y, wait=None, allow=False):
            self.taps.append((x, y))
            if self.state == "home" and x < 200 and y > 750:      # Battle
                self.state = "mp"
            elif self.state == "mp":
                self.state = "scout"
    dev = Dev()
    assert _real_bot(dev)._open_scouting() is not None and dev.state == "scout"
    assert not any(x > 1200 and y > 700 for x, y in dev.taps)     # no Attack! taps
