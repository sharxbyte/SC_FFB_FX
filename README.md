# SC G-Force FFB

Scales your force feedback stick's strength with the G-force your ship is
pulling in **Star Citizen**. Light at rest, full strength at your ship's G limit,
on a logarithmic curve you can tune.

It reads the game's official local telemetry stream (added in 4.10.3 and 5.0)
and sets the stick's HID PID **Device Gain**, the firmware's master volume
for all force feedback. Star Citizen keeps generating its own effects. This
tool only turns their volume up and down.

- No Joystick Gremlin, vJoy, DirectInput hooks or game file edits (beyond enabling telemetry)
- Works with any **HID PID-compliant** FFB device, detected automatically
- Handles devices being plugged in or removed, telemetry dropping out, and ship changes
- Restores full strength when you leave a ship or quit

## Supported hardware

It works with any device that uses Windows' built-in HID PID force feedback
driver. If Windows' **Game Controllers → Properties** shows force feedback
for your device without a vendor driver, it will almost certainly work.
Examples:

| Device | Status |
|---|---|
| Microsoft SideWinder Force Feedback 2 | tested |
| VPforce Rhino | expected (HID PID) |
| Moza AB9 / FFB bases | expected (HID PID) |
| Simucube / other OpenFFBoard-style devices | expected (HID PID) |
| Devices using proprietary vendor FFB drivers | not supported |

Run `python gforce_ffb.py --list` to see what it detects on your system.
Virtual devices (vJoy and similar) are skipped automatically.

## Requirements

- Windows 10/11, Python 3.10+
- Star Citizen 4.10.3 LIVE or 5.0+
- `pip install -r requirements.txt` (`grpcio`, plus `pystray` and `pillow` for the tray GUI)

## Quick start

1. `pip install -r requirements.txt`
2. Run `run_gforce_ffb.bat` or double-click `gui.pyw`. Use `python gforce_ffb.py` for the console version.
   **On the first run** it turns on Star Citizen's telemetry for you:
   - **4.10.x:** sets the user environment variable `GRPC_CLIENT_SERVER_ENABLED=true`
     (permanent, no admin needed).
   - **5.0+:** adds `server.game.telemetry.enabled=1` to `user.cfg` in each channel folder
     whose game build supports it.
3. **Fully** quit Star Citizen *and* the RSI Launcher. Closing the launcher window only
   sends it to the tray, so right-click the tray icon and choose **Quit**. Then start them
   again. You only need to do this once.
4. Spawn in, get in a ship, fly. The window shows live G and gain.

## The GUI

A small window with a tray icon:

- **Telemetry port**: whether anything is listening on `127.0.0.1:2942`.
- **Stream**: grey means waiting, amber means connected but not flying, green means receiving G data.
- **Ship, G-force bar** (against the ship's G limit), **FFB gain bar**, and **detected devices**.
- **Close to tray**: the window's X hides it to the tray. Use the tray icon's menu → Quit to exit.
- **Run silently next time**: the next launch starts hidden in the tray.
- **Start with Windows**: adds or removes a per-user startup entry. No admin needed.
- **Open config / Reload config**: edit `config.json` and apply changes without restarting.

The tray icon shows the same colors, and hovering over it shows the current G and gain.
Launching the program a second time just brings the existing window back.

**Star Citizen must be able to see your FFB device**, because it generates the
effects. If you use HidHide to hide the device from the game, there will be
nothing to scale.

## Commands

| Command | What it does |
|---|---|
| `pythonw gui.pyw` | Runs the tray GUI. |
| `python gforce_ffb.py` | Runs the console version. Ctrl+C or closing the window restores `idle_gain`. |
| `python gforce_ffb.py --monitor` | Shows live telemetry without touching any devices. |
| `python gforce_ffb.py --list` | Lists detected force feedback devices. |
| `python gforce_ffb.py --curve` | Prints the gain curve. |
| `python gforce_ffb.py --setup` | Only enables Star Citizen telemetry, then exits. |
| `python gforce_ffb.py --dump` | Decodes raw telemetry frames, for checking new game builds. |
| `python ffb_hid.py --pulse` | Hardware test: sets gain to 25% then 100% on each device. |

## Configuration (`config.json`, created on first run)

| Key | Default | Meaning |
|---|---|---|
| `gain_at_g_low` / `gain_at_g_high` | 0.35 / 1.0 | Gain at each end of the curve. Swap them to make high G *weaker*. |
| `g_low` / `g_high` | 0 / 9 | G range of the curve. The game's meter reads 0 at rest. |
| `g_high_from_ship` | true | Use each ship's own G limit as `g_high`. |
| `curve_k` | 4 | Log steepness. Higher values put more of the change at low G. `0` makes it linear. |
| `attack_s` / `release_s` | 0.08 / 0.4 | How fast gain rises and falls. |
| `idle_gain` | 1.0 | Gain used when you're not in a ship or telemetry is down. |
| `use_abs_g` | true | Treat negative G like positive G. |
| `devices_include` | `[]` | Only use these devices, e.g. `["045E:001B"]`. Empty means all. |
| `devices_exclude` | `[]` | Skip these devices. |
| `include_virtual_devices` | false | Also drive vJoy and similar virtual devices. |
| `auto_enable_telemetry` | true | Set up the env var and `user.cfg` on startup. |
| `sc_install_dir` | `""` | StarCitizen folder, if auto-detection misses it. |

## Troubleshooting

- **"telemetry: waiting"**: the game isn't running, or the launcher wasn't fully
  restarted after the first run. `Game.log` should contain
  `Local services server is running on 127.0.0.1:2942`.
- **"no G meter"**: you're on foot or in a seat without flight instruments.
- **No devices found**: run `python ffb_hid.py -v`. If HidHide hides the device,
  whitelist `python.exe` in the HidHide Configuration Client.
- **The telemetry API is new and unofficial.** Some 5.0 PTU builds don't start the server
  at all. If a patch moves fields, `--dump` shows the new layout. The G value is read
  from `vehicle(3).state(2).flight(8).instruments(3).g_meter(4)`.

## How it works

- `sc_telemetry.py` opens the gRPC stream at `127.0.0.1:2942`
  (`sc.game.telemetry.v1.GameTelemetryService/TelemetryStream`, about 17 frames/s). It
  reads the protobuf wire format directly, so no generated code needs updating each patch.
- `ffb_hid.py` finds every HID interface with a PID *Device Gain* usage (page 0x0F,
  usage 0x7E) using the device's own descriptor, and writes that report through the
  Windows HID API with `ctypes`.
- `gforce_ffb.py` contains the curve, smoothing, device management, setup, and the `Scaler` engine thread shared by the CLI and GUI.
- `gui.pyw` is the tkinter window and pystray tray icon.

Telemetry schema details came from community work:
[sc-telemetry-deck](https://github.com/Sokren/sc-telemetry-deck) and
[sc_make_proto](https://github.com/Purzifal/sc_make_proto).

## License

GPL-3.0. See [LICENSE](LICENSE). This is an unofficial fan tool, not affiliated with Cloud Imperium Games.
