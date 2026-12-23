# SC FFB FX

Extra force feedback for **Star Citizen**, driven by the game's own local telemetry
stream (added in 4.10.3 and 5.0). It runs in the background with a small tray GUI.

These were programmed using Visual Studio Code, with the assistance of Claude Code.

> **Tested on:** 2× Microsoft SideWinder Force Feedback 2 joysticks with Star Citizen
> 4.10.3 LIVE (build 13220821).
>
> **5.0 status (November 2026):** the 5.0 PTU build tested (13284307) reads the telemetry
> settings but never starts the telemetry server, and the community has reported the same.
> The features that need 5.0 data are built against the schema that build ships with and
> switch on automatically when a patch turns telemetry on. See
> [Status](#status-what-this-build-does-now-and-on-future-patches).

| Effect | What you feel |
|---|---|
| **G-force scaling** | Almost no resistance at 0 G, rising on a log curve to full resistance at 15 G and above. |
| **Gunfire shake** | Forward/back shake while you hold the trigger, stronger for bigger guns and slightly stronger for more guns. Stops on release. |
| **Missile launch kick** | One kick per launch that tapers off over about a second, stronger for bigger missiles. |
| **Hits** | One jerk per hit. A shake while you're taking constant hits. |
| **Crash / explosion** | A short, strong shake on impact or death, scaled by how hard you hit. |
| **Stick shaker** (5.0+) | The game's own stick-shaker channel, as a fast shake while it's on. |

Every effect can also be streamed to **other haptic hardware**: SimHub (bass shakers and
tactile transducers through its UDPConnector plugin), Arduino-driven motors over serial, or
any custom tool. See [External haptics](#external-haptics-simhub-arduino-bass-shakers).

Every effect has an on/off toggle and an intensity slider. It doesn't use Joystick
Gremlin, vJoy or DirectInput hooks, and it doesn't edit game files beyond enabling
telemetry.

> The G-force scaling on its own is also available as
> [star-citizen-gforce-ffb](https://github.com/sharxbyte/star-citizen-gforce-ffb).
> For other games, see [PC FFB HPTC FX](https://github.com/sharxbyte/PC-FFB-HPTC-FX),
> which grew out of this project.

## Status: what this build does, now and on future patches

The program reads the telemetry **labels** from whichever `StarCitizen.exe` is running
(the schema the game embeds), so it follows fields by name rather than by build number.
Each feature switches on when the game actually *sends* what it needs, and uses a fallback
when it doesn't. The GUI's **Game reports** line shows what the running build provides.

### What it does today (Star Citizen 4.10.3, tested)

4.10.3's telemetry sends the G meter, the ship's G limit, the HUD warning lights, the
weapon list, and your pilot's health. It does **not** send shield values, hull health, a
gunfire signal or missile mode (the 4.10.3 schema doesn't even have those labels).

| Effect | How it works on 4.10.3 |
|---|---|
| G-force scaling | The G meter, on a log curve: 5% strength at 0 G to full at 15 G. |
| Gunfire shake | Your **trigger buttons** (read straight from the sticks), sized by the size and number of guns in your loadout and per-trigger weapon groups. |
| Missile kick | Your **missile-mode key** (default middle mouse) plus trigger presses in missile mode. Size from `missile_size`. |
| Hits | The HUD's **HIT warning light**: one jerk when it comes on (assumed small-gun size), and a shake if it stays lit past 1.5 s (constant hits). |
| Crash | The G meter going past the ship's own G limit. A 425 m/s crash read 1,289 G against a 22.9 G limit. |
| Death / explosion | Your pilot's health dropping to 0. |

### Fallbacks

- **Telemetry down or not in a ship:** stick strength returns to `idle_gain` (100%), and
  any held shake stops.
- **A field missing from a build:** that feature uses its fallback above. Nothing breaks.
- **The program stops unexpectedly:** held effects die on the stick within 0.6 s.
- **Devices unplugged or replugged:** rescanned every 10 s.
- **A label can't be read from the exe:** built-in field numbers from the 4.10.3/5.0 schema
  are used.

### On future patches that turn telemetry on, as-is

The 5.0 PTU schema (build 13284307) already has every label this build looks for
(`VehicleState.shields` / `health`, `VehicleShields.faces`, `ForceFeedbackFrame.gunfire`,
`ActorState.operator_mode`). That build just never starts the telemetry server. When a
patch turns it on, these switch over automatically, with no update:

| Effect | Switches to |
|---|---|
| Hits | **Real shield and hull values:** one jerk per impact, sized to the drop, with energy vs ballistic (below). The HIT-light fallback turns off. |
| Directional hits | Ships with **shield faces** get pushed away from the face that was hit; **bubble shields** get an alternating jerk. |
| Gunfire | The game's **gunfire channel:** per-shot recoil kicks back toward you. The trigger shake turns off while that channel is live. |
| Missile mode | Reported by the game; the mode key is no longer needed. |
| Stick shaker | The game's `stick_shaker` channel becomes a fast shake. |
| The game's own FFB request | Per-axis `resistance` / `damping` (angular and linear X/Y/Z) are parsed and streamed to external haptics. |
| G-force, crash, death | Unchanged. |

This works as long as the game doesn't significantly change what those fields mean.

#### Energy vs ballistic (needs shield and hull values)

Ballistic rounds penetrate shields, so the hull takes damage while shields are up. Energy
fire is absorbed and drains shields first. Per update:

| Damage | Feel (relative to a ballistic hit with shields up) |
|---|---|
| Energy, shields up | ~⅓ strength, mushy: slow onset, long fade |
| Energy, shields down | slightly harder (1.1×), between mushy and sharp |
| Ballistic, shields up | sharp, 1× |
| Ballistic, shields down | 12–15% harder, more for bigger hits |

### Planned once real 5.0 output can be recorded

These parts are built on assumptions that can only be checked against a build that
actually sends the data (`--record` / `--analyze` capture it):

- **Shield face order:** assumed front, back, left, right, top, bottom. Verify per ship
  and correct `shield_face_push_deg` if needed.
- **Hit sizing:** calibrate `shield_full_scale_drop` / `hull_full_scale_drop` and the
  energy/ballistic thresholds against real shield and hull units, so an S2 hit, a missile
  and a torpedo land where they should.
- **Gunfire channel:** check whether it pulses per shot or sits flat while firing, and tune
  `gunfire_edge_delta`. Possibly identify which guns fired from the weapon list, replacing
  the per-trigger weapon groups.
- **Missiles:** detect launches from telemetry instead of trigger presses, and read the
  missile size from the loadout if the game reports it.
- **The game's own force feedback request** (`ForceFeedbackFrame` angular/linear resistance
  and damping per axis): already parsed and streamed. Once real values can be seen, use them
  to drive spring/damper effects on the sticks directly, which also covers setups where the
  sticks are hidden from the game (HidHide/vJoy).
- **Death:** use the game's `ACTOR_DEAD` event if it's sent.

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

**Option A, the EXE:** download `SC_FFB_FX-1.2.0-windows-exe.zip` from the release, unzip it
anywhere, and run `SC_FFB_FX.exe`. `config.json` is created next to it. See
`ThisIsNotMalware.txt`.

**Option B, Python (3.10+):**
1. Download `SC_FFB_FX-1.2.0-python.zip` and unzip it.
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

**Passphrase (5.0 LIVE and later):** the game only streams telemetry to programs that send
its telemetry passphrase. The game makes one the first time telemetry is on and saves it
in your profile, and the program reads it from there, so usually there's nothing to do.
If the GUI's Stream row says **Wrong or missing passphrase**, open **Options → Game
Telemetry** in game, copy the passphrase, and paste it into the **Passphrase** box in the
Monitor column. Clear the box to go back to reading it from the profile. Pressing
**Regenerate** in game changes it, so paste the new one too if the profile copy isn't
updated yet.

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

## Gamepad rumble

Gunfire, missiles, hits, crashes and the stick shaker also play on a gamepad. **Gamepad
rumble** in the Effects column switches it and sets its strength.

- **Supported:** Switch Pro Controllers and pads that use the same protocol (including
  licensed and clone pads), over Bluetooth or USB, and anything XInput (Xbox pads). Other
  gamepads are noticed but don't rumble. A Bluetooth pad only appears once it's awake.
- **Hits feel different by type** when the game sends shield and hull values (5.0+):
  ballistic hits are sharp, energy on shields is mushy, and energy on bare hull is in
  between. The sticks follow the same rule.
- **Only the controller last used plays effects.** Press a button or move a stick on the
  gamepad and the force feedback sticks stop kicking; use a stick and the gamepad goes
  quiet. The sticks stay at a steady strength meanwhile, so the game's centring still holds
  them (anything the game itself plays on a stick still plays). Turn this off with
  **Effects only on the controller last used**, or `haptics_last_used_only`.
- **Fire button:** `gamepad_fire_buttons` (default `[8]`, ZR / RT) drives the firing shake on
  4.10.x and missile launches.
- **Not recognised?** Add its ID, as `"VID:PID"`, to `gamepad_switch_include`. `python gamepad.py`
  lists gamepads and `python gamepad.py --test` plays each effect on them.
- Steam Input can also drive the pad. Close Steam or turn Steam Input off for it if the
  rumble cuts out.

### Showing the pad to games as an Xbox controller

Star Citizen ignores some Bluetooth pads, such as licensed and clone Switch pads that report
no USB IDs. Tick **Show my Switch-style gamepad to games as an Xbox controller** and the
program mirrors the pad as a virtual Xbox 360 controller, which games see as a normal
gamepad. The game's own rumble reaches the pad too.

- It needs the [ViGEmBus driver](https://github.com/nefarius/ViGEmBus/releases). Without it the
  option just says so.
- Buttons map by position (the bottom button is A). Set `virtual_pad_match_letters` to match
  the letters printed on the pad instead.
- Start this program before the game. Don't use it together with another tool that does the
  same (BetterJoy, Steam Input), or the game sees two pads.

## External haptics (SimHub, Arduino, bass shakers)

Every effect publishes a live 0–1 level, and SC FFB FX can stream them at 60 Hz to other
hardware. It works with or without force feedback sticks connected.

| Channel | Meaning |
|---|---|
| `gforce`, `gain` | G-force level (\|G\| / `g_high`) and the stick strength being applied |
| `gunfire` | Firing (held while firing; per-shot pulses on 5.0+) |
| `missile` | Missile launch kick, tapering over ~1 s |
| `hit`, `hit_energy`, `hit_ballistic` | Hit jerks (energy/ballistic split on 5.0+) |
| `hit_sharpness` | The last hit's feel: 0 = mushy (energy on shields) to 1 = sharp (ballistic) |
| `hits_sustained` | Constant hits |
| `crash` | Crash / explosion |
| `stick_shaker` | The game's stick shaker (5.0+) |
| `g`, `g_max`, `ffb_<angular\|linear>_<x\|y\|z>_<resistance\|damping>` | Raw values |

**UDP JSON** (`"haptic_udp_enabled": true`, default `127.0.0.1:20777`) sends one JSON object
per packet, e.g. `{"gforce":0.42,"gunfire":0.0,"hit":0.18,...,"g":6.3}`.
- **SimHub:** install the [UDPConnector plugin](https://github.com/markhannon/OfficialSimHubUDPConnector)
  (JSON key/value over UDP) and point it at the same port. The values then show up as
  properties you can map to ShakeIt bass shaker effects, Arduino outputs, dashboards or LEDs.
- **Anything else** (Node-RED, a Python script, a custom bridge): read UDP JSON on that port.

**Serial** (`"haptic_serial_enabled": true`, `"haptic_serial_port": "COM3"`, 115200 baud;
needs `pip install pyserial`) sends one text line per update for an Arduino:
`G:0.42,GF:0.00,MS:0.00,HT:0.18,HS:0.00,CR:0.00,SS:0.00`.
[arduino/SC_FFB_FX_Haptics](arduino/SC_FFB_FX_Haptics/SC_FFB_FX_Haptics.ino) is a ready-to-flash
example that maps each channel to a PWM pin, for vibration motors or solenoids through a
driver, or a bass-shaker amp. All outputs drop to zero if the stream stops.

Outputs can be switched on, off or re-pointed in `config.json` while the program runs. The
GUI's **Haptics out** line shows what's active.

## Motion chair and per-output routing (planned)

Designed, not built yet:

- **A 2-axis motion chair** (pitch and roll) that tilts with your stick: pull back and
  it tilts back, push forward and it tilts forward, roll and it tilts left or right.
  G-force deepens the lean. Seat transducers and a vibration motor share the stick
  effects.
- **Per-output routing:** each effect gets its own on/off and gain for each output
  (sticks, chair transducers, vibration motor, gimbal, SimHub, Arduino).
- **Everything can be switched off,** and anything not fitted or not sent by the game
  shows as greyed out instead of causing errors.
- **Safety first:** a hardware e-stop, firmware limits and a watchdog, arming in the GUI
  each session, and a dry-run visualiser for tuning before any motor moves.
- **One 12 V 10 A supply runs it all.** The chair's controller keeps the total draw
  under 10 A, and after a trip it recovers by itself with a lower, saved current cap.

The plan is in [docs/DESIGN.md](docs/DESIGN.md), and parts, wiring and the power budget
are in [docs/CHAIR-HARDWARE.md](docs/CHAIR-HARDWARE.md).

## The GUI

- **Monitor column:** telemetry port, passphrase (5.0+, blank = read from the game's profile),
  stream status, ship, G-force bar, FFB gain, devices.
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
| `telemetry_passphrase` | `""` | 5.0+ telemetry passphrase. Empty = the one saved in the game's profile. |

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
| `python tools/replay_sc.py DIR OUT.json REC.bin…` | Replays recordings through the code in `DIR` on a simulated clock and saves every frame's stick gain and effect levels. `--compare A.json B.json` checks that a code change didn't alter any effect. Run it from outside the code tree. |

Recordings (`*.bin`) contain raw game telemetry, including your in-game balance and ship
names. Don't share them publicly.

## Building the EXE

The release EXE was built with [Nuitka](https://nuitka.net) 4.3 and Python 3.11:

```
pip install nuitka grpcio pystray pillow pyserial
python -m nuitka --onefile --windows-console-mode=disable --enable-plugin=tk-inter ^
  --include-module=pystray._win32 --include-package=grpc --include-module=gforce_ffb ^
  --include-module=sc_schema --include-module=ffb_effects --include-module=ffb_hid ^
  --include-module=sc_telemetry --include-module=haptics_out --include-module=serial ^
  --include-module=gamepad --include-module=virtual_pad --include-module=pilot_input ^
  --include-data-files=assets/made_by_the_community.png=assets/made_by_the_community.png ^
  --include-data-files=assets/sc_ffb_fx.ico=assets/sc_ffb_fx.ico --windows-icon-from-ico=assets/sc_ffb_fx.ico ^
  --include-data-files=assets/app_window.ico=assets/app_window.ico ^
  --include-data-files=assets/tray_connected.png=assets/tray_connected.png ^
  --include-data-files=assets/tray_waiting.png=assets/tray_waiting.png ^
  --assume-yes-for-downloads --output-filename=SC_FFB_FX.exe gui.pyw
```

## Troubleshooting

- **"telemetry: waiting":** the game isn't running, the launcher wasn't fully restarted, or
  the build has telemetry turned off (like 5.0 PTU 13284307). `Game.log` shows
  `Local services server is running on 127.0.0.1:2942` when it's on.
- **"Wrong or missing passphrase" / `UNAUTHENTICATED`:** 5.0+ needs the telemetry
  passphrase. Paste it from **Options → Game Telemetry** into the GUI's **Passphrase**
  box, or into `telemetry_passphrase` in `config.json`.
- **A stick plays nothing:** check the FFB2's power adapter first, then try
  `"effects_enable_actuators": true`.

## Credits

- **Ravaxx** ([@SC-Ravaxx](https://github.com/SC-Ravaxx)) shared results from his own telemetry API
  queries that confirmed the `ForceFeedbackFrame` layout (per-axis angular/linear
  resistance and damping, gunfire, stick shaker) used for the stick shaker and the game's
  force feedback request.
- Telemetry schema background from the community projects
  [sc-telemetry-deck](https://github.com/Sokren/sc-telemetry-deck) and
  [sc_make_proto](https://github.com/Purzifal/sc_make_proto).
- The "Made by the Community" badge in the GUI is from Cloud Imperium Games' community fan kit.

## License

GPL-3.0. See [LICENSE](LICENSE). This is an unofficial fan tool, not affiliated with Cloud
Imperium Games.
