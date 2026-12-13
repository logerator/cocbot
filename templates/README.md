# Templates you need to capture

The bot finds buttons and buildings by matching small PNG crops ("templates")
against the screen. These have to come from **your own screenshots**, because
they depend on your game language, window size and graphics settings.
All of logan's templates are shipped (the village ones were added from logan's desktop
on 2026-12-05), so a fresh clone runs. Replace one only if it stops matching. The simulator (`python main.py --sim`) generates its own set
in `sim_templates/` so you can see what they look like.

## How to make one

1. Keep `game_size: [1600, 900]` in config.yaml so the bot sizes the game
   window the same way every time. Templates match best at the size they were
   cut at.
2. Get the game to the screen you need and run `python main.py --capture`.
3. Open the PNG from `screenshots/` in Paint or any editor, crop tightly around
   the item, and save it here with the exact name below.
4. Several variants are allowed: `btn_next.png`, `btn_next_2.png`, ...

Crop something that **does not change**: button text and icon, not numbers or
animated parts. Leave out the background where you can.

## Required

The bot won't start without the first five (`btn_attack`, `btn_find_match`,
`btn_next`, `btn_end_battle`, `btn_return_home`). It only taps on screens it
recognises, so a missing template means it stops instead of guessing.

| File | What to crop | Used for |
|---|---|---|
| `btn_attack.png` | "Attack!" button on the home screen | detecting the home screen |
| `btn_find_match.png` | "Find a Match" button | detecting the multiplayer screen |
| `btn_next.png` | "Next" button while scouting | detecting the scouting screen |
| `btn_end_battle.png` | "End Battle" button while scouting | detecting scouting/battle |
| `btn_surrender.png` | "Surrender" button (same spot, once troops are down) | detecting a battle in progress |
| `btn_okay.png` | "Okay" on the "Surrender?" dialog (optional) | confirming a surrender |
| `end_battle_dialog.png` | **shipped with the bot**: the "End Battle?" title of the Cancel / Okay dialog (cut from logan's screenshot, 2026-12-13) | pressing its Okay instead of waiting out the battle; stops with a screenshot if it stays open |
| `btn_close_x.png` .. `btn_close_x_3.png` | **shipped with the bot**: the game's red close X (builder panel size, My Army size, and the darker rimmed X on Settings) | **recovery**: on a screen the bot doesn't recognise, it presses a close X it clearly sees (strong match on 2 frames, red around it), at most twice, before stopping |
| `gem_buy_dialog.png`, `gem_buy_close.png` | **shipped with the bot**: the "You need more" title of the gem offer the game shows when Confirm is pressed without enough loot, and that offer's red X | walls close the offer with its X (never its gem button) and then the Wall dialog |
| `notify_popup.png`, `btn_not_now.png` | **shipped with the bot**: the "Notifications" title of the "All Builders are busy" popup and its Not now button | the bot presses Not now (or the popup's red X) |
| `bb_star_bonus.png`, `bb_star_bonus_okay.png` | **shipped with the bot**: the builder base "Star Bonus!" title and its Okay | the bot presses Okay |
| `star_bonus.png`, `btn_claim.png` | **shipped with the bot**: the village "Star Bonus received!" title and its green Claim button | the bot presses Claim (then opens the crate and presses Continue) |
| `reward_tap.png`, `btn_continue.png` | **shipped with the bot**: the "Tap!" over the star bonus crate, and Continue on what it held | the bot taps the crate below "Tap!" four times in a row, then presses Continue |
| `reward_pins.png` | **shipped with the bot**: the bar of rolling pins under the star bonus crate | the crate is recognised by it while "Tap!" blinks off; the bot taps the crate above it |
| `reward_pick.png` | **shipped with the bot**: the "Pick a Reward!" banner (event cards mid-battle at 30/70/100% damage) | the bot takes the left card the 1st and 2nd time in a battle and the far right one the 3rd (`battle.reward_picks`, e.g. `[left, left, right]`) |
| `confirm_attack.png`, `btn_cancel.png` | **shipped with the bot**: the "Confirm Attack" title and its Cancel button | **safety**: that dialog means a Ranked Battle attack. The bot presses Cancel and closes the army window, never Attack! |
| `btn_return_home.png` | "Return Home" on the results screen | detecting results |
| `shop_window.png` | **shipped with the bot**: two tabs of the Shop's top tab row | **safety**: if the Shop ever opens, the bot closes it instead of stopping there |
| `train_window.png`, `train_window_2.png` | title area of the Army/Train window (`_2`: just the words "My Army", for the version with Saved Recipes / Cookbook tabs) | pressing its Attack! after Find a Match; closing it if stuck |
| `btn_army_attack.png` | **shipped with the bot**: the green "Attack!" in My Army | pressing it after Find a Match (else `coords.attack_confirm`) |
| `builder_window.png` | "Buildings & Heroes" title of the builder panel | closing it if stuck |
| `star_earned.png` | the first filled star in the bottom-right during a battle (optional) | ending the battle at the first star (`battle.end_on_star`) |

## For wall upgrades

| File | What to crop |
|---|---|
| `builder_wall_entry.png` | the "Wall" row in the Buildings & Heroes list (under Other upgrades; you may need to scroll) |
| `wall_label.png`, `btn_select_row.png`, `btn_upgrade_hammer.png` | **shipped with the bot**, cut from a 1600x900 capture: the word "Wall" in the selected wall's label, the Select Row button (only walls have it), and the hammer + "Upgrade" without the price. Replace them only if they stop matching |
| `btn_upgrade_gold.png` | (optional with `btn_upgrade_hammer.png`) the hammer and the word "Upgrade" on the gold upgrade button shown after a wall is selected. Leave out the price, since it changes with wall level |
| `btn_upgrade_elixir.png` | the upgrade-with-elixir button |
| `upgrade_window.png` | the "Upgrade time" box in any "Upgrade ... to Level N?" dialog | **safety**: the bot recognises the dialog and closes it with its X. It only presses Confirm when the dialog's title says Wall |
| `btn_confirm.png` | (optional) the Confirm button in the Upgrade Wall dialog. Without it the bot taps `coords.upgrade_confirm` |

## Optional: digit OCR (recommended)

`digit_0.png` ... `digit_9.png`: one crop per digit from the loot numbers or
the gold/elixir bars, about 16 px tall. Extra variants are fine (`digit_2_2.png`).
With all ten present, the bot reads numbers by template matching instead of
Tesseract. Matching is in grayscale and tries several sizes, so one set reads
the scouting loot, the storage bars and the bigger results numbers. Tesseract
misreads the game font often (it read 28 000 as 37 000), and wrong numbers
break the loot-per-hour figures and the wall-upgrade check, so use digits.

## Shipped: builder base

Cut from logan's builder base screenshots (1600x900) on 2026-12-04. Builder base
mode needs the first four; the bot names any that are missing once it sees the builder base.

| File | What it is | Used for |
|---|---|---|
| `bb_btn_attack.png` | builder base "Battle" button (crossed axes) | detecting the builder base home |
| `bb_btn_find_now.png` | "Find Now!" in the Start Attack window | starting a builder base battle |
| `bb_battle.png` | the "Defender" label, top left | detecting a builder base battle |
| `bb_btn_return_home.png` | "Return Home" on the builder base results | leaving the results |
| `bb_stage2.png` | "Battle starts in:" at the top | spotting stage 2 |
| `bb_btn_surrender.png` | "End Battle" on a builder base battle | ending at the time limit |
| `bb_elixir_cart.png` .. `bb_elixir_cart_8.png` | the Elixir Cart: empty, with its bubble, fuller with a drop bubble (logan's cart_not_found.png), and that fuller cart without the bubble | opening it to collect; _7 and _8 are the open cart with spilled bottles on logan's second account (laptop, 2026-12-05) |
| `bb_cart_window.png` | the "Elixir Cart" window title | knowing its window is open |
| `bb_builder_window.png` | "Buildings & Heroes" title on the builder base | builder base walls |
| `bb_wall_entry.png` | the word "Wall" on a builder base Wall row | builder base walls |
| `bb_upgrade_window.png` | "Upgrade to level" title of its upgrade dialog | builder base walls |
| `bb_dialog_wall.png` | "Wall" over the picture in that dialog | only ever confirming a wall |
| `bb_btn_confirm.png` | the gold end of its Confirm button | builder base walls |
| `bb_star.png` | the gold star in the battle's "Overall Damage" panel | "At first star" abilities |

## Shipped: scouting digits

`scout_digit_0.png` ... `scout_digit_9.png` were cut from real scouting screens
(the "Available Loot" numbers). The scouting screen reads them before anything
else. Tesseract missed digits on these small numbers, which are often drawn
grey, so bases read much poorer than they were and got skipped.
