# SC FFB FX

Extra force feedback for **Star Citizen**, driven by the game's own local telemetry
stream (added in 4.10.3 and 5.0). It runs in the background with a small tray GUI.

> **Tested on:** 2× Microsoft SideWinder Force Feedback 2 joysticks with Star Citizen
> 4.10.3 LIVE (build 13220821).
>
> **5.0 status (November 2026):** the 5.0 PTU build tested (13284307) reads the telemetry
> settings but never starts the telemetry server. The community has reported the same, so
> the 5.0-only features below couldn't be tested live. They're built against the 5.0
> schema the game ships with, and should work on future builds that turn telemetry on,
> as long as nothing significant changes.

| Effect | What you feel |
|---|---|
| **G-force scaling** | Almost no resistance at 0 G, rising on a log curve to full resistance at 15 G and above. |
| **Gunfire shake** | Forward/back shake while you hold the trigger, stronger for bigger guns and slightly stronger for more guns. Stops on release. |
| **Missile launch kick** | One kick per launch that tapers off over about a second, stronger for bigger missiles. |
| **Hits** | One jerk per hit. A shake while you're taking constant hits. |
| **Crash / explosion** | A short, strong shake on impact or death, scaled by how hard you hit. |

Every effect has an on/off toggle and an intensity slider. It doesn't use Joystick
Gremlin, vJoy or DirectInput hooks, and it doesn't edit game files beyond enabling
telemetry.

> The G-force scaling on its own is also available as
> [star-citizen-gforce-ffb](https://github.com/sharxbyte/star-citizen-gforce-ffb).

## What each game build gives it

The program reads the telemetry **labels** from whichever `StarCitizen.exe` is running
(the schema the game embeds), so it follows fields by name rather than by build number.
Each feature switches on when the game actually reports what it needs, and falls back to
a placeholder when it doesn't. You don't need an update when a build adds them. The GUI's
**Game reports** line shows what the running build provides.

| Feature | 4.10.3 (tested) | 5.0+ (when telemetry is on) |
|---|---|---|
| G-force scaling | G meter | G meter |
| Gunfire | your trigger buttons | the game's gunfire channel: per-shot recoil kicks |
| Missile mode | the missile-mode key (default middle mouse) | reported by the game |
| Hits | the HUD's HIT warning light: one jerk when it comes on, a shake if it stays lit (constant hits) | real shield and hull values: one jerk per impact, sized to the drop, energy vs ballistic (below) |
| Crash | the G meter jumping past the ship's own G limit (a 425 m/s crash read 1,289 G against a 22.9 G limit) | same |
| Death / explosion | your pilot's health dropping to 0 | same |

### Energy vs ballistic (5.0+, needs shield and hull values)

Ballistic rounds penetrate shields, so the hull takes damage while shields are up. Energy
fire is absorbed and drains shields first. Per update:

| Damage | Feel (relative to a ballistic hit with shields up) |
|---|---|
| Energy, shields up | ~⅓ strength, soft onset |
| Energy, shields down | slightly harder (1.1×) |
| Ballistic, shields up | sharp, 1× |
| Ballistic, shields down | 12–15% harder, more for bigger hits |

Small ships with a **bubble shield** get a jerk in an alternating direction. Larger ships
with **individual shield faces** get pushed away from the face that was hit.

## How it works

- **G-force scaling** writes the HID PID *Device Gain* report, the firmware's master
  volume over everything the game plays.
- **Shakes, kicks and jerks** are extra effects the program creates on the device through
  raw HID PID reports, next to the game's own effects. Held effects (like the firing shake)
  last only 0.6 s on the device and are refreshed while needed, so nothing keeps vibrating
  if the program stops. While an effect plays, the device gain is raised to at least the
  effect's strength so it stays noticeable at low G.
- **Triggers** are read directly from the sticks' HID input (button 1 by default), which
  doesn't interfere with the game.
- Report IDs, field ranges and telemetry field numbers are all read from the hardware's own
  descriptor and the game's own schema, so nothing is tied to one stick or one patch.

## Supported hardware

Any force feedback device that uses Windows' built-in **HID PID** driver should work.
If **Game Controllers → Properties** shows force feedback without a vendor driver, it
almost certainly will.

| Device | Status |
|---|---|
| Microsoft SideWinder Force Feedback 2 (×2) | **tested** |
| VPforce Rhino, Moza, Simucube, other HID PID devices | expected, untested |
| Devices using proprietary vendor FFB drivers | not supported |

## Install

**Option A, the EXE:** download `SC_FFB_FX-1.0-windows-exe.zip` from the release, unzip it
anywhere, and run `SC_FFB_FX.exe`. `config.json` is created next to it. See
`ThisIsNotMalware.txt`.

**Option B, Python (3.10+):**
1. Download `SC_FFB_FX-1.0-python.zip` and unzip it.
2. `pip install -r requirements.txt` (`grpcio`, `pystray`, `pillow`).
3. Run `run_gforce_ffb.bat` or double-click `gui.pyw`. Use `python gforce_ffb.py` for
   the console version.

**First run:** the program turns on Star Citizen's telemetry for you.
- **4.10.x:** it sets the user environment variable `GRPC_CLIENT_SERVER_ENABLED=true`
  (permanent, no admin needed).
- **5.0+:** it adds `server.game.telemetry.enabled=1` and
  `server.game.telemetry.trigger.actions.enabled=1` to `user.cfg` in each channel whose
  game build supports them.

Then **fully** quit Star Citizen *and* the RSI Launcher (tray icon → **Quit**) and start
them again. You only need to do this once.

**Star Citizen must be able to see your FFB device**, because the G-force scaling scales
the game's own effects. If HidHide hides the device from the game, there's nothing to scale.

## Setting up your sticks

- **Fire buttons:** button 1 (the trigger) on any stick fires by default. If your triggers
  fire different weapon groups, map them in `config.json`'s `fire_groups` so the shake
  matches the guns each trigger fires. Example: left stick fires 2 guns, right stick fires
  all of them.
  ```json
  "fire_groups": [
    {"device": "1fff20c", "buttons": [1], "weapons": 2},
    {"device": "13029df0", "buttons": [1], "weapons": "all"}
  ]
  ```
  `device` is part of the stick's device path. Run `python ffb_hid.py` to list them.
- **Missile mode key:** `missile_mode_key` is a Windows virtual-key code. `4` is middle
  mouse, the game's default. `0` turns it off.
- **Missile size:** the game doesn't say which missile you fired, so set `missile_size`
  (default 2) to suit your loadout.

## The GUI

- **Monitor column:** telemetry port, stream status, ship, G-force bar, FFB gain, devices.
- **Effects column:** a toggle per effect. Turning one on shows its **intensity slider** and
  a **Test** button. Below that: what the game reports, guns vs missiles mode, shields,
  hull, and the last effect played.
- **Close to tray**, **Run silently next time** and **Start with Windows** (per-user, no
  admin).
- **Open config / Reload config.** Hand edits to `config.json` also apply within a second.

## Tuning (`config.json`)

The GUI saves toggles and intensities. Defaults were tuned in play:

| Key | Default | Meaning |
|---|---|---|
| `gain_at_g_low` / `gain_at_g_high` | 0.05 / 1.0 | Stick strength at 0 G and at `g_high`. |
| `g_high` / `curve_k` | 15 / 4 | Full strength at 15 G, log curve steepness. |
| `gunfire_intensity` | 0.31 | Firing shake strength. 2×S5+2×S4 gives ~16% (2 guns) or ~19% (4 guns). |
| `gunfire_size_exponent` / `gunfire_size_curve` | 1.5 / 0.6 | How much gun size matters. Gun weight = (size/8)^1.5: S1 is lightest, S8 heaviest, the S10 railgun 1.4. |
| `gunfire_count_curve` | 0.18 | How much gun count matters (a little). |
| `missile_intensity` / `missile_kick_ms` | 0.6 / 1000 | Missile kick strength and taper. Size scales it: S1 16% … S9 torpedo 60%. |
| `hull_hit_intensity` / `shield_hit_intensity` | 0.67 | Hits: ~18% for normal hits, up to 67% for full-scale drops (missiles, huge impacts). |
| `hit_light_size` / `sustained_hit_s` | 0.15 / 1.5 | 4.10.x placeholder: assumed hit size, and how long the HIT light must stay on to count as constant hits. |
| `crash_intensity` / `crash_shake_ms` | 1.0 / 700 | Crash/explosion shake. Log scale: just over the G limit ~32%, 10× the limit = full. |
| `energy_shielded_mult` … `ballistic_unshielded_mult_max` | 0.33 / 1.1 / 1.12 / 1.15 | Energy vs ballistic multipliers. |
| `effect_direction_offset_deg`, `effect_flip_x/y` | 180, false | Direction calibration. Use the shield **Test** button. |
| `devices_include` / `devices_exclude` | `[]` | Device filter, as `"VID:PID"` patterns. |

## Commands

| Command | What it does |
|---|---|
| `pythonw gui.pyw` | Runs the tray GUI. |
| `python gforce_ffb.py` | Runs the console version. |
| `python gforce_ffb.py --monitor` | Shows live telemetry without touching devices. |
| `python gforce_ffb.py --list` / `--curve` | Lists devices / prints the G curve. |
| `python gforce_ffb.py --record F` / `--analyze F` | Records raw telemetry / prints a timeline from a recording. |
| `python gforce_ffb.py --setup` | Only enables Star Citizen telemetry. |
| `python sc_schema.py <StarCitizen.exe>` | Prints the telemetry labels a game build provides. |
| `python ffb_effects.py --play` | Hardware test: four direction kicks and a shake. |

Recordings (`*.bin`) contain raw game telemetry, including your in-game balance and ship
names. Don't share them publicly.

## Building the EXE

The release EXE was built with [Nuitka](https://nuitka.net) 4.3 and Python 3.11:

```
pip install nuitka grpcio pystray pillow
python -m nuitka --onefile --windows-console-mode=disable --enable-plugin=tk-inter ^
  --include-module=pystray._win32 --include-package=grpc ^
  --include-module=sc_schema --include-module=ffb_effects --include-module=ffb_hid ^
  --include-module=sc_telemetry --assume-yes-for-downloads ^
  --output-filename=SC_FFB_FX.exe gui.pyw
```

## Troubleshooting

- **"telemetry: waiting":** the game isn't running, the launcher wasn't fully restarted, or
  the build has telemetry turned off (like 5.0 PTU 13284307). `Game.log` shows
  `Local services server is running on 127.0.0.1:2942` when it's on.
- **A stick plays nothing:** check the FFB2's power adapter first, then try
  `"effects_enable_actuators": true`.

## License

GPL-3.0. See [LICENSE](LICENSE). This is an unofficial fan tool, not affiliated with Cloud
Imperium Games.
