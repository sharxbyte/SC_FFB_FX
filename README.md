# SC FFB FX

Extra force feedback effects for **Star Citizen**, driven by the game's own
local telemetry stream (added in 4.10.3 and 5.0):

| Effect | What you feel |
|---|---|
| **G-force scaling** | Stick strength rises with the G you're pulling, on a log curve up to your ship's G limit. |
| **Gunfire recoil** | A tug back toward you for each shot the game reports, so cannons kick slowly and repeaters rattle. Stops as soon as firing stops. |
| **Shield hit jolt** | A push away from the shield face that was hit. Bigger drops give a harder, longer jolt. |
| **Hull hit shake** | A thud for each hull impact, sized to the damage. Sustained fire rattles the stick, big hits add a short rumble, and it stops as soon as the hits stop. |

All effects follow the telemetry update by update (about 17 per second) instead of
playing on timers. They start on the update an impact or shot appears and end within one
update after the last one.

Each effect has an on/off toggle and an intensity slider in a small tray GUI.
It doesn't use Joystick Gremlin, vJoy or DirectInput hooks, and it doesn't edit
game files beyond enabling telemetry.

> Builds on [star-citizen-gforce-ffb](https://github.com/sharxbyte/star-citizen-gforce-ffb),
> which only does the G-force scaling.

## How it works

- **G-force scaling** writes the HID PID *Device Gain* report, the firmware's master
  volume, so Star Citizen's own effects get stronger or weaker.
- **Recoil, jolts and shakes** are *extra* effects. The tool creates short constant-force
  and sine effects on the device through raw HID PID reports, next to the game's effects.
  It only does this on devices that manage their own effect slots, which most do,
  including the SideWinder FFB2. Each effect is freed as soon as it finishes, so it never
  holds slots the game needs.
- Everything (report IDs, fields, value ranges) is read from each device's own HID
  descriptor, so it isn't tied to one stick.

## Supported hardware

It works with any FFB device that uses Windows' built-in **HID PID** driver. If
**Game Controllers → Properties** shows force feedback without a vendor driver, it should work.

| Device | Status |
|---|---|
| Microsoft SideWinder Force Feedback 2 | tested |
| VPforce Rhino, Moza, Simucube, other HID PID devices | expected, untested |
| Devices using proprietary vendor FFB drivers | not supported |

`python gforce_ffb.py --list` shows what it detects. Virtual devices such as vJoy are skipped.

## Requirements

- Windows 10/11, Python 3.10+
- Star Citizen 4.10.3 LIVE or 5.0+
- `pip install -r requirements.txt` (`grpcio`, `pystray`, `pillow`)

## Quick start

1. `pip install -r requirements.txt`
2. Run `run_gforce_ffb.bat` or double-click `gui.pyw`.
   **On the first run** it turns on Star Citizen's telemetry for you:
   - **4.10.x:** sets the user environment variable `GRPC_CLIENT_SERVER_ENABLED=true`
     (permanent, no admin needed).
   - **5.0+:** adds `server.game.telemetry.enabled=1` to `user.cfg` in each channel folder
     whose game build supports it.
3. **Fully** quit Star Citizen *and* the RSI Launcher (tray icon → **Quit**), then start
   them again. You only need to do this once.
4. Turn on the effects you want, set the intensities, and use the **Test** buttons to feel
   each one.

**Star Citizen must be able to see your FFB device**, because the G-force scaling scales
the game's own effects. If HidHide hides the device from the game, there's nothing to scale.

## The GUI

**Monitor column:**
- **Telemetry port:** whether the game is listening on `127.0.0.1:2942`.
- **Stream:** grey means waiting, amber means connected but not flying, green means receiving data.
- **Ship, G-force bar** (against the ship's limit), **FFB gain**, and **detected devices**.

**Effects column:**
- A toggle per effect. Turning one on shows its **intensity slider** and a **Test** button.
- Live **shield face values, hull, gunfire**, and the **last effect** played.

**Bottom:**
- **Close to tray**, **Run silently next time** (start hidden in the tray) and
  **Start with Windows** (per-user, no admin).
- **Open config / Reload config**.

Launching the program a second time brings the existing window back.

## Calibration

Directions use "where the stick gets pushed": 0° forward, 90° right, 180° back toward you,
270° left.

- **Direction:** click **Test** next to *Shield hit jolt*. Each click simulates a hit on the
  next face (front, right, back, left) and the bottom line tells you which way the stick
  should move. If it goes the opposite way, change `effect_direction_offset_deg` (180 ↔ 0).
  If only left and right are swapped, set `effect_flip_x`.
- **Shield face order:** the game reports shields as a list of face values, and the order
  isn't documented. The default mapping assumes front, back, left, right, top, bottom
  (`shield_face_push_deg`). To check it for a ship:
  1. `python gforce_ffb.py --record fight.bin`, then take hits from known directions.
  2. `python gforce_ffb.py --analyze fight.bin` prints shields, hull and gunfire over time.
- **Scaling:** `shield_full_scale_drop` / `hull_full_scale_drop` set how big a drop counts as a
  full-strength effect. `gunfire_edge_delta` sets how big a jump in the gunfire value counts
  as a new shot, and `gunfire_pulse_ms` sets how long each recoil tug lasts.
- **A stick plays nothing:** check its power adapter first (the FFB2's motors need AC
  power), then try `"effects_enable_actuators": true`.

## Commands

| Command | What it does |
|---|---|
| `pythonw gui.pyw` | Runs the tray GUI. |
| `python gforce_ffb.py` | Runs the console version. Ctrl+C restores `idle_gain`. |
| `python gforce_ffb.py --monitor` | Shows live telemetry without touching devices. |
| `python gforce_ffb.py --list` | Lists detected force feedback devices. |
| `python gforce_ffb.py --curve` | Prints the G-force gain curve. |
| `python gforce_ffb.py --record F` / `--analyze F` | Records raw telemetry, or prints a timeline from a recording. |
| `python gforce_ffb.py --dump` | Decodes raw telemetry frames, for checking new game builds. |
| `python gforce_ffb.py --setup` | Only enables Star Citizen telemetry, then exits. |
| `python ffb_hid.py --pulse` | Hardware test of device gain. |
| `python ffb_effects.py --play` | Hardware test of effects: four direction kicks, then a shake. |

## Configuration (`config.json`, created on first run)

The GUI saves toggles and intensities for you. Main keys:

| Key | Default | Meaning |
|---|---|---|
| `gforce_enabled` / `gforce_intensity` | true / 1.0 | G-force scaling, and how much of the curve's reduction to apply. |
| `gain_at_g_low` / `gain_at_g_high` | 0.35 / 1.0 | Gain at each end of the G curve. |
| `g_low` / `g_high` / `g_high_from_ship` | 0 / 9 / true | G range. By default each ship's own limit is used as the top. |
| `curve_k` | 4 | Log steepness. `0` makes it linear. |
| `gunfire_enabled` / `gunfire_intensity` | false / 0.5 | Gunfire recoil. |
| `shield_hit_enabled` / `shield_hit_intensity` | false / 0.6 | Shield hit jolt. |
| `hull_hit_enabled` / `hull_hit_intensity` | false / 0.6 | Hull hit shake. |
| `effects_ignore_gforce_gain` | true | Keep effect strength independent of the G-force scaling. |
| `effect_direction_offset_deg`, `effect_flip_x`, `effect_flip_y` | 180, false, false | Direction calibration. |
| `devices_include` / `devices_exclude` | `[]` | Device filter, as `"VID:PID"` patterns. |
| `idle_gain` | 1.0 | Gain used when you're not flying. |

## Troubleshooting

- **"telemetry: waiting":** the game isn't running, or the launcher wasn't fully restarted.
  `Game.log` should contain `Local services server is running on 127.0.0.1:2942`.
- **No shield, hull or gunfire values:** not every game build or ship sends every field.
  Use `--record` and `--analyze` to see what's there. The hull hit shake falls back to the
  HUD's hit warning light when there's no health value.
- **The telemetry API is new and unofficial.** Some 5.0 PTU builds don't start it at all.

## License

GPL-3.0. See [LICENSE](LICENSE). This is an unofficial fan tool, not affiliated with Cloud
Imperium Games.
