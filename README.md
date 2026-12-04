# deadlock-timers

A click-through overlay for **Deadlock** that makes sure you never miss a timer:
- **Every spawn:** Mid Boss, Urn (with its lane), bridge buffs, the Unstable Rift window, Haunt camps, Sinner's Sacrifice, plus the 3:00 box/snack spawn and the buff-book upgrades.
- **Voice callouts:** for example "Urn York in 30", "Rift opens", "Medium camp dept store spawned".
- **Box routes:** short trips sized to fit between trooper waves for your lane and side, which stay current as you take boxes.
- **Matchup intel:** your lane win rate against each enemy laner, plus which items over- or under-perform in that exact matchup.

It never touches game memory or files and never sends input to the game. It reads only the screen pixels you can see, plus your own hotkeys and public data (see *Safety* below).

## Install and run

    cd ~/deadlock-timers
    py.exe -m deadlock_timers.install      # copies the app to %LOCALAPPDATA%, adds Desktop + Start Menu shortcuts

Then start **Deadlock Timers** from the Desktop or the Start Menu. There's no console window, and it runs without WSL.
- **The overlay card:** a translucent, click-through panel at the top-left of the screen.
- **The control center:** an app window for match setup, sound, hotkeys, settings and health. Open it again any time with Ctrl+Alt+O, or by launching the shortcut while the app is running.
- **After changing the code:** re-run the install command. `--uninstall` removes the app and its shortcuts, but keeps your settings.

The app needs Windows Python 3.12 with **Pillow, numpy and pywin32** (check with `py.exe -c "import PIL, numpy, win32com"`). Without them it still runs, but with a plain panel and a manual clock. Deadlock must be in **Borderless Windowed** (or Windowed) mode: exclusive Fullscreen hides every overlay, and the control center says so live.

**Any screen:** everything is measured on the *game window*, not the primary monitor, so it works at 1600x900 up to 4K, on 16:10, on ultrawide (both of Deadlock's "Inset HUD for 21x9" layouts, read from the game's own setting), at 125/150% Windows scaling, and windowed or borderless on a second monitor. On 16:10 and 4:3 Deadlock's top bar reaches further left, so the card sits just below the portraits instead of beside them. `py.exe -u tools/res_bench.py` re-checks clock, detection and card placement per resolution.

**First run:** the control center opens with a 4-step intro (the card, a live game check, the numpad cheat sheet, auto-detection, sound and privacy). Reopen it under Settings.

For development, run it straight from the source tree: `py.exe -m deadlock_timers --open` (add `--clock manual --at 7:32` to skip the screen clock).

## What it figures out by itself

- **Your match:** your hero, team, lane, ally and enemy laners, and the whole enemy team are read from the top bar and the minimap (the detect package). A lane swap is followed automatically.
- **Your economy:** your souls and items are read from the HUD, and enemy items from the scoreboard whenever *you* hold Tab.
- **Build (buildplan, teamintel):** the next investment spike, with exact costs. The 4.8k jump (+18 → +46 weapon) usually matters most. It shows the cheapest buy order, including upgrades of items you hold, plus counters and items to avoid against the whole enemy team. It's grounded in `research/builds.md` and refuses to recommend if the game data doesn't match your build.
- **Game plan (strategy, designed by Claude Fable):** a pre-match briefing in the control center covering the lane plan from real lane soul curves, the spike plan, threats, objectives and traps to avoid. The card shows at most **one** "next move" line, on screen roughly a quarter of the time.
- **Box route:** while a trip is up, a zoomed close-up of the **real** minimap appears just above it. It shows the walking path around buildings, numbered stops with their kind, and greyed taken stops. The path starts where you stand, and the trip order follows your position. Set `"route_view": "minimap"` to draw the route on Deadlock's minimap instead, or `"off"` (also in Settings).
- **Shop view:** open the in-game shop and the card switches to your build. Numbered rings 1/2/3 mark the next buys in the real shop, and the category tab gets a ring if a pick is on another tab. The card lists the whole buy order for the souls you hold (past the spike, never an item you already own or a component of one), then what to save for. You click; the overlay never clicks or sends input. Outside the shop, the card shows at most a 20 s "Can afford X — shop" nudge.
- **A quiet card:** a line shows only when you can act on it now: timers within 90 s, box trips that are up, the matchup when it is new. When nothing is due, the card is just the clock. The rules are in `attention.py`; DESIGN.md explains why.
- **Auto-marks:** camps you clear (your position + soul income), camps seen cleared on the minimap (quiet rows, never a callout), the Mid Boss kill, the Rift call and boxes you break are marked by themselves, with an info line and Num0 to undo. A key press for the same camp/objective within 30 s replaces the auto mark instead of doubling it. Confidence floors live in `APP_POLICY` (`auto_*`).
- **Camp timers on the minimap:** every camp / Sinner's on a respawn timer shows at the camp on Deadlock's minimap, all match: faint glyph + m:ss, an amber ring in its last 20 s, a short green flash when it spawns.
- **Coach mode (opt-in, Settings):** silently records the match, then the Review page shows what was lacking (ranked, with evidence, cost and basis), what went well, the soul goal per minute, scores, trends and past matches. Nothing in-match: no sounds, no pop-ups.

## Sound and attention

Sound is rare on purpose, so it never becomes noise you learn to ignore. Every callout is **one soft chime plus a short voice line**, and only for things you act on:
- **Camps you cleared:** 20 s before they respawn, and at respawn.
- **Mid Boss:** 45 s before it respawns, which is time to rotate.
- **Urn:** 30 s before it spawns.
- **Boxes:** when they first spawn at 3:00 (once per match).

Bridge buffs, Rift windows and buff upgrades stay silent rows, because the game announces them itself. A camp's first spawn is silent unless *you* cleared it. Each key press you make plays a tiny click, so you notice when a press didn't register. A full 45-minute match produces roughly 10–16 callouts. See `DESIGN.md` for the full attention budget.

## Hotkeys

The numpad is used in fights. In Deadlock, Ctrl is crouch and 1–4 are abilities, so Ctrl+Alt+digit could fire game actions mid-fight. **NumLock must be on**; the overlay warns you when it isn't.
- **Modifiers don't matter:** numpad marks still work while you crouch or slide with Ctrl held, or hold Alt.
- **Deadlock only:** in-game keys (marks, boxes, undo, hide) are active only while Deadlock has focus, so typing numbers in Discord or a browser is never captured. Setup, clock, map and quit work everywhere.
- **Laptop fallbacks:** every action also has a Ctrl+Alt fallback. A fallback that would swallow an AltGr character on any installed keyboard layout is skipped automatically (on Nordic/German layouts, for example, Ctrl+Alt+2/3/4 type `@ £ $`); the overlay lists any skipped keys.
- **Confirmation click:** each accepted mark plays a short click, so you can tell when a press was lost.

| Numpad | Fallback | Action |
|---|---|---|
| 1 / 2 / 3 | Ctrl+Alt+1/2/3 | Small / Medium / Large camp **fully** cleared. The timer only starts when the last Haunt dies. The overlay names the nearest camp of yours. |
| 4 | Ctrl+Alt+4 | Sinner's Sacrifice cleared (at hybrid sites, after the Haunts are dead too) |
| 5 | Ctrl+Alt+B | Mid Boss killed |
| 6 | Ctrl+Alt+R | Rift **announced** (the global callout), which starts the exact 20 s to open and anchors the next window. If you never press it, the overlay keeps projecting later windows, marked `~?` |
| 7 / 8 | Ctrl+Alt+N / K | Took / skipped the next box on the route |
| 0 | Ctrl+Alt+Z | Undo the last mark or box |
| 9 | Ctrl+Alt+H | Hide / show |
| | Ctrl+Alt+Home | Match clock = 0:00 and **new match** (mid-match it needs a 2nd press; undo with Num0). With the HUD clock, a new match is detected automatically. |
| | Ctrl+Alt+←/→, PgDn/PgUp | Clock −1/+1 s, −10/+10 s |
| | Ctrl+Alt+O | Match setup |
| | Ctrl+Alt+G | Toggle route map |
| | Ctrl+Alt+Q ×2 | Quit (press twice) |

Rebind anything in `%LOCALAPPDATA%\deadlock-timers\config.json` → `"hotkeys": {"f13": "box:took"}`. F13–F24 work well with mouse side buttons. Unbind a key with `"num9": ""`.
- A combo another app already owns shows up as `HOTKEY … TAKEN`; a typo shows `INVALID`. Ctrl+Alt+M and Ctrl+Alt+S are often taken by GPU/chat overlays, which is why setup is on O.
- Other config keys:
  - `"mute": ["urn"]` silences those callouts (rule ids are in `rules.py`).
  - `"intel_min_badge": 70` uses only matches averaging Phantom or higher for item stats (the default `0` means all ranks, last 30 days).
  - `"route_collapse_after_s"` sets when the route shrinks to one line (default 14:00).
  - `"route_view"`: `"zoom"` (default), `"minimap"` or `"off"`.
  - `"hide_overlay_from_recordings"`: `true` by default, so OBS, screen shares and screenshots show the game without the overlay. Set it to `false` to record the overlay too.
  - Also `"show_map"`, `"map_rotate_team1"` and `"voice"`.
  - `"game_dir"`: only if Deadlock's install isn't found (Steam registry, every Steam library and the running game are searched); point it at the `Deadlock` folder.
  - `"hud_inset_21x9"`: `"auto"` (default, follows the game), `"on"` or `"off"`.
- The setup window also has a **"Match time now"** field. Use it if you start the overlay mid-match without the HUD clock.
- Marks and box progress are saved, so restarting the overlay mid-match loses nothing.

## Where the numbers come from

| What | Source | Status |
|---|---|---|
| Camps 2:00/+1:25, 5:00/+4:50, 8:00/+5:35; Sinner's 8:00/+5:00; Mid Boss up at 0:00, +7:00 | Game files (build 6882) via api.deadlock-api.com assets | verified (data + wiki) |
| Mid Boss 6:00/5:00 after the 2nd/3rd kill | wiki only | `?` until confirmed in a match |
| Bridge buffs 5:00 grid; boxes 3:00 (+3:00 respawn; tunnels 5:00/5:00) | Game files + patch notes | verified |
| Urn 10:00 then every 5:00, York first, alternating | 06-30 patch notes + wiki | verified (may skip while the previous urn is still carried) |
| Rift first 10–12 min, then 6–8 min after the previous one | wiki + patch notes | `?` (windows, never fake exact times) |
| Item and matchup stats | api.deadlock-api.com analytics (~600k matches/day, last 30 days) | crowd data |

`rules.py` interprets the numbers and `gamedata.json` holds them, stamped with the client version. When Deadlock patches, the overlay detects the newer `steam.inf` version, rebuilds the data in the background, and shows `DATA STALE` until that succeeds. To refresh manually: `python3 -m deadlock_timers.datarefresh`.

## How the smart parts work

- **Box routes** (`routes.py`, `navgrid.py`): breakables come from the game's map export, and walking distances come from a nav grid built from the official minimap (streets are cheap, buildings cost 3× for climbing, off-map is blocked). Stops are valued in expected souls by match minute: crate 60%×(18+2/min), tough crate 36+4/min, buff box about 40 soul-equivalent. Each trip is planned to fit about 20 s, the gap after your trooper wave dies. The rule is wave first, boxes as filler, and taken boxes come back into the plan once they respawn.
- **Counter items** (`intel.py`): raw item win rate is biased, because players who are already winning buy more items. The score is *lift* = (item win rate in this matchup − your win rate in this matchup) − (item win rate overall − your win rate overall), shrunk by sample size. Candidates are only tier 1–3 items your hero actually builds.
- **What makes an item show up:** it must survive a false-discovery-rate test at 10% (Benjamini–Hochberg, across the roughly 40 items tested) and move win rate by at least 0.5 points. Most matchups honestly come out as **"no clear counter items"**, because real counter effects are small. When an item does appear, it means something.
- **Enemy power spikes:** each enemy's common tier-3+ items and their average purchase time, e.g. "Haze spikes: Surge of Power ~16:52".
- **Clock** (`clock_ocr/`): reads the top-centre HUD clock with Windows' built-in OCR and self-trained digit templates.
  - A new value is accepted only when reads agree across several *different* displayed seconds; misread minute digits get extra scrutiny.
  - Frozen reads mean the game is paused. About 45 s without a clock (menus, the queue) means the match is over, and the overlay goes quiet.
  - Street Brawl's round timer is detected and ignored.
  - A manual set applies immediately, but the HUD reading corrects it within a few seconds if they disagree, because the HUD is the truth.

## Failure log

Every degraded condition is a row in `%LOCALAPPDATA%\deadlock-timers\failures.sqlite`, for example a taken hotkey, OCR losing lock, an API timeout or stale data:

    py.exe -c "from deadlock_timers.failures import FailureLog; [print(r) for r in FailureLog().recent(30)]"

## Tests

    python3 -m unittest discover -s tests      # (WSL) engine, rules, routes, intel, controller, 45-min soak, OCR fusion
    py.exe -m unittest tests.test_resolutions  # (Windows) real screenshots re-laid-out at 900p-4K + ultrawide: clock, detection, placement

## Safety (VAC / Valve policy)

There is no Valve statement that explicitly allows or bans screen-reading overlays. The precedent (Dota 2 bans) targets software that shows **information not visible in normal play** or that tampers with the client. This overlay only uses pixels on your own screen, hotkeys you press, static game data and public match statistics. It never reads memory, injects code, changes game files, sends input or shows hidden information such as enemy positions. That is the lowest-risk design possible, but it is not an official guarantee.
