"""
Star Citizen G-force -> force feedback gain scaler.

Reads the G meter from Star Citizen's local telemetry stream and sets the
HID PID "Device Gain" (a firmware-level master volume over every effect the
game plays) on every force feedback device it finds, along a logarithmic curve.

Works with any HID PID-compliant FFB stick/wheel (MS SideWinder FFB2, VPforce
Rhino, Moza, Simucube, ...). No Joystick Gremlin, vJoy or DirectInput needed.

Usage:
  python gforce_ffb.py                 run (Ctrl+C / close window to quit; gain is restored)
  python gforce_ffb.py --monitor       print telemetry, don't touch the devices
  python gforce_ffb.py --list          list detected force feedback devices and exit
  python gforce_ffb.py --curve         print the configured curve as a table
  python gforce_ffb.py --dump          print the first few raw telemetry frames decoded
  python gforce_ffb.py --setup         only enable Star Citizen telemetry, then exit
  python gforce_ffb.py --config X.json use a different config file
"""
from __future__ import annotations

import argparse
import json
import math
import queue
import signal
import sys
import threading
import time
from pathlib import Path

__version__ = "1.2.0"

# Where config.json / schema_cache live: next to the script, or next to the .exe when
# compiled with Nuitka (a one-file exe runs from a temp folder that's deleted on exit).
APP_DIR = (Path(sys.argv[0]).resolve().parent if "__compiled__" in globals()
           else Path(__file__).resolve().parent)

DEFAULTS = {
    "telemetry_address": "127.0.0.1:2942",
    # 5.0+: the telemetry passphrase. Empty = use the one the game saved in its profile
    # (Options > Game Telemetry in game shows it).
    "telemetry_passphrase": "",
    # Device selection. Empty include = every HID PID force feedback device found
    # (virtual devices like vJoy are skipped). Patterns are "VID:PID" or "VID", hex,
    # e.g. ["045E:001B"] for SideWinder FFB2 only.
    "devices_include": [],
    "devices_exclude": [],
    "include_virtual_devices": False,
    # Curve: gain goes from gain_at_g_low (at/below g_low) to gain_at_g_high (at/above g_high),
    # logarithmically in between. Swap the two gains to make high G *weaker*.
    # The game's G meter reads 0 at rest (gravity not included).
    "g_low": 0.0,
    # Anything at or above g_high is full strength. Ships can exceed 22 G, but combat
    # mostly stays under 10, so 15 leaves headroom without wasting the range.
    "g_high": 15.0,
    # Use the ship's own G limit (the meter's "max") as g_high instead. Off by default:
    # ships report limits like 23.6 G that you'd rarely reach.
    "g_high_from_ship": False,
    "gain_at_g_low": 0.05,         # almost no resistance at 0 G
    "gain_at_g_high": 1.0,
    # Log steepness: larger = more of the gain change happens at low G. 0 = linear.
    "curve_k": 4.0,
    "use_abs_g": True,             # treat negative G the same as positive
    # Gain used when not in a ship / telemetry down. 1.0 = normal full strength.
    "idle_gain": 1.0,
    # Smoothing time constants (seconds): how fast gain rises / falls.
    "attack_s": 0.08,
    "release_s": 0.40,
    "update_hz": 30,
    # Only send when the gain moves by at least this many steps (of 255)...
    "min_change_steps": 2,
    # ...but re-send at least this often anyway, in case the game resets device gain.
    "refresh_s": 0.5,
    "stale_after_s": 3.0,
    "rescan_s": 10.0,              # look for plugged/unplugged devices this often
    "status_interval_s": 1.0,
    # Star Citizen telemetry auto-setup. sc_install_dir is auto-detected if empty,
    # e.g. "C:/Program Files/Roberts Space Industries/StarCitizen".
    "auto_enable_telemetry": True,
    "sc_install_dir": "",
    # GUI (gui.pyw)
    "close_to_tray": True,         # window X hides to the tray instead of quitting
    "start_silently": False,       # next launch starts hidden in the tray

    # ---- Effects (toggles + intensity 0..1, shown in the GUI's Effects column) ----
    # G-force scaling: intensity = how much of the curve's reduction is applied.
    "gforce_enabled": True,
    "gforce_intensity": 1.0,
    # Gunfire. 4.10.x sends no gunfire telemetry, so while any of fire_buttons is held on
    # any stick, every stick shakes forward/back. When the game's gunfire channel appears
    # (5.0+), it switches to per-shot recoil kicks back toward you instead.
    "gunfire_enabled": True,
    # gunfire_intensity: see the gun size/count block below
    "fire_buttons": [1],           # HID button numbers that fire (1 = trigger)
    # Optional per-stick weapon groups, so the shake matches the guns each trigger fires:
    #   [{"device": "<part of the stick's device path>", "buttons": [1], "weapons": 2},
    #    {"device": "<other stick>", "buttons": [1], "weapons": "all"}]
    # Empty = any fire button fires the whole loadout.
    "fire_groups": [],
    # Shake strength = gunfire_intensity * size_factor * count_factor.
    # Each gun weighs (size / 8) ** gunfire_size_exponent, so S1 is the lightest and S8 the
    # heaviest common gun: S1 0.04, S3 0.23, S4 0.35, S5 0.49, S8 1.0, S10 railgun 1.4.
    # size_factor = (average weight of the guns firing) ** gunfire_size_curve  (size matters a lot)
    # count_factor = (guns firing / gunfire_full_count) ** gunfire_count_curve (count a little)
    # Tuned on 2xS5 + 2xS4: 2 guns ~17%, all 4 ~19%.
    "gunfire_intensity": 0.31,
    "gunfire_size_exponent": 1.5,
    "gunfire_size_curve": 0.6,
    "gunfire_full_count": 4,
    "gunfire_count_curve": 0.18,
    "gunfire_shake_period_ms": 70,  # shake speed while firing (smaller = faster)
    "gunfire_threshold": 0.05,     # 5.0+: gunfire channel value that counts as firing
    "gunfire_edge_delta": 0.05,    # 5.0+: a jump at least this big = a new shot
    "gunfire_pulse_ms": 35,        # 5.0+: length of each recoil kick
    # Missile launch: one kick back toward you per launch, tapering over missile_kick_ms.
    # 4.10.x has no missile telemetry: missile mode is followed from missile_mode_key
    # (Windows virtual-key code, 4 = middle mouse, the game's default; 0 = off) and each
    # fire-button press in missile mode is a launch. 5.0+ reports the mode directly.
    "missile_enabled": True,
    "missile_intensity": 0.6,
    "missile_size": 2,             # the game doesn't say which missile fired; S1-S3 typical
    "missile_kick_ms": 1000,
    "missile_mode_key": 4,
    # Shield hits: a jolt pushing the stick away from the face that was hit.
    "shield_hit_enabled": True,
    "shield_hit_intensity": 0.67,  # normal hits ~18%, big drops (missiles) scale up
    "shield_min_drop": 0.003,      # ignore drops smaller than this fraction of the face
    "shield_full_scale_drop": 0.20,  # losing this fraction in one update = full-strength jolt
    # Push direction per face, for shields reporting 2/4/6 faces. Degrees the stick is
    # pushed: 0 forward, 90 right, 180 back toward you, 270 left. Face order is assumed
    # front, back, left, right, top, bottom; verify with --record if a ship feels wrong.
    "shield_face_push_deg": {"2": [180, 0], "4": [180, 0, 90, 270], "6": [180, 0, 90, 270, 0, 180]},
    # Hull hits: a shake; bigger hits shake harder and faster.
    "hull_hit_enabled": True,
    "hull_hit_intensity": 0.67,
    "hull_min_drop": 0.001,
    "hull_full_scale_drop": 0.10,
    # 4.10.x (no shield/hull values): one jerk each time the HUD's HIT light comes on. The
    # light carries no hit size, so this is the assumed size as a fraction of a full-scale
    # hit. 0.15 = a small-gun hit; full intensity is reserved for much larger drops.
    "hit_light_size": 0.15,
    # Energy vs ballistic (needs shield/hull values, 5.0+; switches on automatically when the
    # game sends them, HIT-light jerks above are the placeholder until then). Ballistic
    # rounds penetrate shields: hull drops while shields are up. Energy is absorbed: shields
    # drop first. Multipliers relative to a ballistic hit with shields up.
    "shield_down_frac": 0.01,              # a face/bubble at or below 1% counts as depleted
    "energy_shielded_mult": 0.33,          # soft, ~1/3 of a ballistic hit
    "energy_unshielded_mult": 1.1,         # slightly harder than ballistic-with-shields
    "ballistic_unshielded_mult_min": 1.12,  # +12% for small hits ...
    "ballistic_unshielded_mult_max": 1.15,  # ... up to +15% for big ones
    # Constant hits: the HIT light stays lit through sustained fire (a single hit latches it
    # ~1.0-1.4 s). Lit longer than this = constant hits: shake until it clears.
    "sustained_hit_s": 1.5,
    "sustained_hit_strength": 0.265,  # fraction of hull_hit_intensity (~18%)
    "hit_shake_period_ms": 45,
    # Crash / explosion: a short shake. 4.10.x has no telemetry for either, so: crash = the
    # G meter going past the ship's own G limit; explosion = ship data stopping abruptly
    # mid-flight shortly after hits. Unconfirmed until a crash is recorded.
    "crash_enabled": True,
    "crash_intensity": 1.0,
    "crash_g_over_limit": 1.05,
    "crash_shake_ms": 700,
    # Effect direction calibration (device polar convention). Use the GUI Test buttons.
    "effect_direction_offset_deg": 180,
    "effect_flip_x": False,
    "effect_flip_y": False,
    # Keep effect strength independent of the G-force gain scaling.
    "effects_ignore_gforce_gain": True,
    # The device gain also scales our effects, so at low G (gain near 5%) they'd be almost
    # imperceptible. While an effect plays, raise the gain to at least its intensity. The
    # game's own centering firms up for that moment too.
    "effects_boost_gain": True,
    # Held effects (firing shake) live only 0.6 s on the device and are refreshed this
    # often while needed, so nothing keeps vibrating if the program stops unexpectedly.
    "hold_refresh_s": 0.2,
    # Send PID "Enable Actuators" when a device is found, for sticks whose motors stay
    # off until a game enables them. Safe: it never resets or stops the game's effects.
    "effects_enable_actuators": False,
    # Stick shaker: the game's own stick-shaker channel (5.0+ ForceFeedbackFrame), played
    # as a fast held shake while it's on.
    "stick_shaker_enabled": True,
    "stick_shaker_intensity": 0.4,
    "stick_shaker_threshold": 0.05,
    "stick_shaker_period_ms": 30,
    # ---- External haptics (SimHub, Arduino, bass shakers, custom tools) ----
    # Every effect's live 0..1 level is streamed out; see haptics_out.py for the channels.
    # UDP JSON works with SimHub's UDPConnector plugin or any bridge listening on the port.
    "haptic_udp_enabled": False,
    "haptic_udp_host": "127.0.0.1",
    "haptic_udp_port": 20777,
    # Serial: one text line per update for an Arduino (needs pyserial). See arduino/.
    "haptic_serial_enabled": False,
    "haptic_serial_port": "COM3",
    "haptic_serial_baud": 115200,
    "haptic_output_hz": 60,
    # ---- Gamepad rumble (gamepad.py): Switch Pro protocol and XInput pads ----
    "gamepad_enabled": True,
    "gamepad_strength": 1.0,
    # Effects go only to the controller last used: sticks or gamepad. The sticks keep a
    # steady gain meanwhile, so the game's centring spring still holds them.
    "haptics_last_used_only": True,
    # Buttons that fire (4.10.x has no gunfire telemetry; missile launches need them too).
    # 1 B/A, 2 A/B, 3 Y/X, 4 X/Y (Switch/Xbox), 5 L, 6 R, 7 ZL/LT, 8 ZR/RT, 9 -, 10 +
    "gamepad_fire_buttons": [8],
    # Pads to drive as Switch Pro Controllers when they aren't recognised: ["VID:PID"].
    "gamepad_switch_include": [],
    # Show a Switch-protocol pad to games as an Xbox controller (virtual_pad.py), for games
    # that ignore it, like Star Citizen. Needs the ViGEmBus driver.
    "virtual_pad_enabled": False,
    "virtual_pad_match_letters": False,   # False: the bottom button is A, as on an Xbox pad
}

LEGACY_KEYS = {"device_vid", "device_pid"}


def load_config(path: Path) -> dict:
    cfg = dict(DEFAULTS)
    if path.exists():
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
        if "device_vid" in user and not user.get("devices_include"):
            vid = user["device_vid"]
            pid = user.get("device_pid")
            user["devices_include"] = [f"{vid}:{pid}" if pid else vid]
        unknown = set(user) - set(DEFAULTS) - LEGACY_KEYS - {"_comment"}
        if unknown:
            print(f"warning: unknown config keys ignored: {sorted(unknown)}")
        cfg.update({k: v for k, v in user.items() if k in DEFAULTS})
    else:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(DEFAULTS, f, indent=2)
        print(f"wrote default config to {path}")
    return cfg


def save_config(path: Path, updates: dict):
    """Merge `updates` into the config file, keeping the user's other settings."""
    data = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    data.update(updates)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


# --------------------------------------------------------------------------
# Star Citizen telemetry enablement
# --------------------------------------------------------------------------
ENV_VAR = "GRPC_CLIENT_SERVER_ENABLED"
# The second line is required for the server to start on 5.0 PTU builds since 13273298.
USER_CFG_LINES = ["server.game.telemetry.enabled=1",
                  "server.game.telemetry.trigger.actions.enabled=1"]
CHANNELS = ("LIVE", "PTU", "EPTU", "HOTFIX", "TECH-PREVIEW")


def ensure_telemetry_env_var() -> bool:
    """4.10.x: per-user env var (same as `setx GRPC_CLIENT_SERVER_ENABLED true`).
    Persistent, no admin needed. Returns True if it had to be set."""
    import ctypes
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                        winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            if str(winreg.QueryValueEx(key, ENV_VAR)[0]).lower() == "true":
                return False
        except FileNotFoundError:
            pass
        winreg.SetValueEx(key, ENV_VAR, 0, winreg.REG_SZ, "true")
    # Tell Explorer the environment changed so a launcher started afterwards inherits it.
    HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x1A, 0x2
    ctypes.windll.user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment",
                                             SMTO_ABORTIFHUNG, 2000, None)
    return True


def telemetry_passphrase(cfg: dict) -> tuple[str | None, str]:
    """(passphrase, where it came from) for the telemetry connection."""
    typed = str(cfg.get("telemetry_passphrase") or "").strip()
    if typed:
        return typed, "typed"
    import sc_schema
    from sc_telemetry import profile_passphrase
    exe = sc_schema.running_game_exe(find_sc_install_dirs(cfg["sc_install_dir"]))
    if exe is None:
        return None, "no game install found"
    phrase = profile_passphrase(exe.parent.parent)
    channel = exe.parent.parent.name
    return (phrase, f"{channel} profile") if phrase else (None, f"none in the {channel} profile")


def find_sc_install_dirs(configured: str = "") -> list[Path]:
    """Return StarCitizen root folders (the one containing LIVE/PTU/...)."""
    if configured:
        p = Path(configured)
        return [p] if p.exists() else []
    import string
    roots = [Path(f"{d}:/") for d in string.ascii_uppercase if Path(f"{d}:/").exists()]
    rels = ["Program Files/Roberts Space Industries/StarCitizen",
            "Roberts Space Industries/StarCitizen",
            "Games/Roberts Space Industries/StarCitizen",
            "StarCitizen"]
    found = []
    for r in roots:
        for rel in rels:
            p = r / rel
            try:
                if any((p / ch / "Bin64" / "StarCitizen.exe").exists() for ch in CHANNELS):
                    found.append(p)
            except OSError:
                pass
    return found


def _exe_supports_cvar(exe: Path) -> bool:
    # Some 5.0 builds don't store "server.game.telemetry.enabled" as one string, only
    # "...telemetry.trigger.actions.enabled"; 4.10 has neither (just other telemetry.* names).
    import mmap
    needles = (b"server.game.telemetry.enabled", b"server.game.telemetry.trigger.actions.enabled")
    try:
        with open(exe, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            return any(m.find(n) != -1 for n in needles)
    except (OSError, ValueError):
        return False


def ensure_user_cfg(install_dirs: list[Path]) -> list[Path]:
    """5.0+: add the telemetry cvar to user.cfg of every channel whose exe knows it.
    Returns the user.cfg files that were changed."""
    changed = []
    for root in install_dirs:
        for ch in CHANNELS:
            exe = root / ch / "Bin64" / "StarCitizen.exe"
            if not exe.exists() or not _exe_supports_cvar(exe):
                continue
            cfg = root / ch / "user.cfg"
            text = cfg.read_text(encoding="utf-8", errors="replace") if cfg.exists() else ""
            present = {ln.split("=")[0].strip().lower() for ln in text.splitlines() if "=" in ln}
            missing = [ln for ln in USER_CFG_LINES if ln.split("=")[0].lower() not in present]
            if missing:
                if text and not text.endswith("\n"):
                    text += "\n"
                text += "".join(ln + "\n" for ln in missing)
                cfg.write_text(text, encoding="utf-8")
                changed.append(cfg)
    return changed


def setup_telemetry(cfg: dict):
    msgs = []
    if ensure_telemetry_env_var():
        msgs.append(f"set user environment variable {ENV_VAR}=true (Star Citizen 4.10.x)")
    try:
        for p in ensure_user_cfg(find_sc_install_dirs(cfg["sc_install_dir"])):
            msgs.append(f"added {USER_CFG_LINES[0]} to {p} (Star Citizen 5.0+)")
    except OSError as e:
        msgs.append(f"could not update user.cfg: {e}")
    if msgs:
        print("Enabled Star Citizen telemetry:")
        for m in msgs:
            print("  -", m)
        print("  -> Fully quit Star Citizen AND the RSI Launcher (tray icon -> Quit), then start\n"
              "     them again. This is only needed once.")


# --------------------------------------------------------------------------
# Curve / smoothing
# --------------------------------------------------------------------------
def curve_gain(g: float, cfg: dict, ship_max: float | None = None) -> float:
    if cfg["use_abs_g"]:
        g = abs(g)
    lo, hi = cfg["g_low"], cfg["g_high"]
    if cfg.get("g_high_from_ship") and ship_max and ship_max > lo:
        hi = ship_max
    a, b = cfg["gain_at_g_low"], cfg["gain_at_g_high"]
    if hi <= lo:
        return b if g >= hi else a
    t = min(1.0, max(0.0, (g - lo) / (hi - lo)))
    k = cfg["curve_k"]
    if k > 1e-6:
        t = math.log1p(k * t) / math.log1p(k)
    return min(1.0, max(0.0, a + (b - a) * t))


def print_curve(cfg: dict):
    note = " (in game, g_high = the ship's own G limit)" if cfg.get("g_high_from_ship") else ""
    print(f"curve for g_high={cfg['g_high']}{note}")
    print(f"{'G':>6}  gain")
    lo, hi = cfg["g_low"], cfg["g_high"]
    span = max(hi, lo + 1)
    for i in range(0, 21):
        g = span * i / 20 * 1.1
        gain = curve_gain(g, cfg)
        print(f"{g:6.2f}  {gain:5.0%}  {'#' * round(gain * 40)}")


class Smoother:
    def __init__(self, attack_s: float, release_s: float, start: float):
        self.attack, self.release, self.value = attack_s, release_s, start

    def step(self, target: float, dt: float) -> float:
        tau = self.attack if target > self.value else self.release
        alpha = 1.0 if tau <= 0 else 1.0 - math.exp(-dt / tau)
        self.value += (target - self.value) * alpha
        return self.value


# --------------------------------------------------------------------------
# Device management
# --------------------------------------------------------------------------
class DeviceSet:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.devices = []
        self.before_close = None   # callback(list_of_devices) run before handles close

    def _scan(self):
        from ffb_hid import find_pid_devices
        return find_pid_devices(self.cfg["devices_include"], self.cfg["devices_exclude"],
                                self.cfg["include_virtual_devices"])

    def rescan(self, announce: bool = True) -> bool:
        """Pick up added/removed devices. Returns True if the set changed."""
        new = self._scan()
        old_paths = {d.path for d in self.devices}
        new_paths = {d.path for d in new}
        if old_paths == new_paths:
            for d in new:
                d.close()
            return False
        if self.before_close:
            self.before_close(self.devices)
        for d in self.devices:
            d.close()
        self.devices = new
        if announce:
            print(f"\nforce feedback devices: {len(new)}")
            for d in new:
                print("  ", d)
        return True

    def set_gain(self, gain: float) -> bool:
        ok = True
        for d in self.devices:
            ok &= d.set_gain(gain)
        return ok

    def close(self, restore_gain: float | None = None):
        if self.before_close:
            self.before_close(self.devices)
        for d in self.devices:
            if restore_gain is not None:
                d.set_gain(restore_gain)
            d.close()
        self.devices = []


def single_instance(name: str = "Local\\SC_GForce_FFB_Scaler") -> bool:
    """True if we are the only instance. Keeps the mutex for the life of the process."""
    import ctypes
    global _MUTEX
    _MUTEX = ctypes.windll.kernel32.CreateMutexW(None, False, name)
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def port_open(address: str, timeout: float = 0.3) -> bool:
    """Plain TCP check that something is listening on the telemetry port."""
    import socket
    host, _, port = address.rpartition(":")
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def short_ship_name(vehicle: str | None) -> str:
    import re
    return re.sub(r"_\d{6,}$", "", vehicle or "")   # drop entity id suffix


# --------------------------------------------------------------------------
# Engine: telemetry -> curve -> devices, on a background thread
# --------------------------------------------------------------------------
class Scaler(threading.Thread):
    """Runs the control loop. Read `status` from any thread (it's replaced atomically)."""

    def __init__(self, cfg: dict, write_devices: bool = True, log=print):
        super().__init__(daemon=True, name="gforce-scaler")
        self.cfg = cfg
        self.write_devices = write_devices
        self.log = log
        self._halt = threading.Event()
        self._tests: "queue.SimpleQueue[str]" = queue.SimpleQueue()
        self.status = {"connected": False, "g": None, "gmax": None, "vehicle": None,
                       "error": None, "gain": cfg["idle_gain"], "target": cfg["idle_gain"],
                       "devices": [], "port_open": False, "effect_devices": 0,
                       "shield_faces": (), "shield_level": None, "health": None,
                       "gunfire": 0.0, "last_event": ""}

    def stop(self, timeout: float = 3.0):
        self._halt.set()
        if self.is_alive():
            self.join(timeout)

    @staticmethod
    def _pad_levels(bus):
        """The bus for the gamepad: everything but the steady G level, which would be a
        constant buzz."""
        def levels():
            snap = bus.snapshot()
            snap["gforce"] = 0.0
            return snap
        return levels

    @staticmethod
    def _stop_gamepad(*threads):
        """Rumble first: it leaves the pad at rest while its handle is still good."""
        for t in threads:
            if t is not None and t.is_alive():
                t.stop()
                t.join(1.0)

    def request_test(self, name: str):
        """Thread-safe: play a test effect ('gunfire', 'shield', 'hull')."""
        self._tests.put(name)

    def target_gain(self, snap: dict) -> float:
        cfg = self.cfg
        if snap["g"] is None or not cfg["gforce_enabled"]:
            return cfg["idle_gain"]
        curve = curve_gain(snap["g"], cfg, snap["gmax"])
        return 1.0 - cfg["gforce_intensity"] * (1.0 - curve)

    def run(self):
        from ffb_effects import EffectEngine
        from sc_telemetry import TelemetryClient
        cfg = self.cfg
        devices = DeviceSet(cfg)
        effects = EffectEngine(cfg, self.log)
        devices.before_close = effects.forget
        if self.write_devices:
            devices.rescan(announce=False)
            effects.sync(devices.devices)
            if devices.devices:
                self.log(f"found {len(devices.devices)} force feedback device(s)")
            else:
                self.log("no force feedback device found yet (will keep looking)")
        rec = None
        on_raw = None
        if getattr(self, "record_path", None):
            import struct
            rec = open(self.record_path, "ab")

            def on_raw(raw, _rec=rec):
                _rec.write(struct.pack("<dI", time.time(), len(raw)) + raw)
        def schema_provider():
            # Field numbers come from the running game's own labels (see sc_schema.py).
            import sc_schema
            exe = sc_schema.running_game_exe(find_sc_install_dirs(cfg["sc_install_dir"]))
            if exe is None:
                return None
            cache = APP_DIR / "schema_cache"
            cache.mkdir(exist_ok=True)
            schema = sc_schema.load_schema(exe, cache)
            self.log(f"telemetry labels read from {exe.parent.parent.name} build")
            return schema
        client = TelemetryClient(cfg["telemetry_address"], on_raw=on_raw,
                                 schema_provider=schema_provider,
                                 passphrase_provider=lambda: telemetry_passphrase(cfg))
        client.start()

        smoother = Smoother(cfg["attack_s"], cfg["release_s"], cfg["idle_gain"])
        last_sent, last_send_t = None, 0.0

        def apply_gain_now(g):
            # Effects raise the gain the instant they start, not on the next tick.
            nonlocal last_sent, last_send_t
            if devices.devices and devices.set_gain(g):
                last_sent, last_send_t = round(g * 255), time.monotonic()
        effects.apply_gain = apply_gain_now
        from haptics_out import HapticOutputs
        outputs = HapticOutputs(effects.bus, cfg, self.log)   # SimHub / Arduino / custom
        outputs.start()
        from gamepad import LastUsed, RumbleOutput
        from pilot_input import PilotInput
        pilot = PilotInput(cfg, self.log)
        last_used = LastUsed(cfg, pilot, self.log)
        effects.pad_buttons = last_used.pad_buttons
        from virtual_pad import VirtualPad
        vpad = VirtualPad(cfg, pilot, last_used, self.log)
        rumble = None
        if self.write_devices:
            last_used.start()
            vpad.start()
            rumble = RumbleOutput(last_used, self._pad_levels(effects.bus),
                                  lambda: (cfg["gamepad_enabled"], cfg["gamepad_strength"]),
                                  lambda: bool(devices.devices), self.log, vpad.game_rumble)
            rumble.start()
        last_rescan = last_port = time.monotonic()
        is_open = port_open(cfg["telemetry_address"])
        prev = time.monotonic()
        try:
            while not self._halt.is_set():
                now = time.monotonic()
                dt, prev = now - prev, now
                snap = client.snapshot(cfg["stale_after_s"])
                effects.sticks_active = last_used.sticks_allowed()
                target = self.target_gain(snap) if effects.sticks_active else cfg["idle_gain"]
                smoother.attack, smoother.release = cfg["attack_s"], cfg["release_s"]
                gain = smoother.step(target, dt)
                if cfg["effects_boost_gain"]:
                    gain = max(gain, effects.gain_floor())

                cp = getattr(self, "config_path", None)
                if cp and now - getattr(self, "_cfg_check", 0.0) >= 1.0:
                    self._cfg_check = now
                    try:
                        mt = cp.stat().st_mtime
                        if getattr(self, "_cfg_mtime", None) is None:
                            self._cfg_mtime = mt
                        elif mt != self._cfg_mtime:
                            self._cfg_mtime = mt
                            import contextlib
                            import io
                            with contextlib.redirect_stdout(io.StringIO()):
                                cfg.update(load_config(cp))
                            self.log("config.json changed: reloaded")
                    except (OSError, ValueError) as e:
                        self.log(f"config reload failed: {e}")

                if snap["connected"]:
                    is_open = True
                elif now - last_port >= 2.0:
                    last_port = now
                    is_open = port_open(cfg["telemetry_address"])

                if self.write_devices:
                    if now - last_rescan >= cfg["rescan_s"]:
                        last_rescan = now
                        if devices.rescan(announce=False):
                            effects.sync(devices.devices)
                            last_sent = None
                            self.log(f"devices changed: {len(devices.devices)} connected")
                    level = round(gain * 255)
                    if devices.devices and (last_sent is None
                                            or abs(level - last_sent) >= cfg["min_change_steps"]
                                            or now - last_send_t >= cfg["refresh_s"]):
                        if not devices.set_gain(gain):
                            errs = [f"{d.product}: {d.last_error}" for d in devices.devices if d.last_error]
                            self.log(f"write failed ({'; '.join(errs)}), rescanning")
                            devices.close()
                            effects.sync([])
                            last_rescan = 0.0
                        last_sent, last_send_t = level, now
                    while True:
                        try:
                            effects.test(self._tests.get_nowait())
                        except queue.Empty:
                            break
                    effects.update(snap, gain)
                    effects.bus.hold("gain", gain)

                self.status = {"connected": snap["connected"], "g": snap["g"], "gmax": snap["gmax"],
                               "vehicle": snap["vehicle"], "error": snap["error"],
                               "passphrase_source": client.passphrase_source,
                               "gain": gain, "target": target,
                               "devices": [d.product for d in devices.devices], "port_open": is_open,
                               "effect_devices": len(effects.players),
                               "shield_faces": snap["shield_faces"], "shield_level": snap["shield_level"],
                               "health": snap["health"], "gunfire": snap["gunfire"],
                               "last_event": effects.last_event,
                               "missile_mode": effects.missile_mode,
                               "firing": bool(effects._fire_blocks),
                               "gamepad": dict(rumble.state) if rumble else {},
                               "virtual_pad": dict(vpad.state),
                               "schema": client.schema_info}
                self._halt.wait(1.0 / max(1, cfg["update_hz"]))
        finally:
            client.stop()
            if rec:
                rec.close()
            outputs.stop()
            self._stop_gamepad(rumble, vpad, last_used)
            pilot.close()
            effects.close()
            devices.close(restore_gain=cfg["idle_gain"])


def analyze_recording(path: Path):
    """Print a timeline of the fields the effects use, from a --record file."""
    import struct
    from sc_telemetry import TelemetryClient
    c = TelemetryClient()
    c.state.connected = True
    last = None
    t0 = None
    with open(path, "rb") as f:
        while True:
            hdr = f.read(12)
            if len(hdr) < 12:
                break
            t, n = struct.unpack("<dI", hdr)
            raw = f.read(n)
            t0 = t if t0 is None else t0
            c.state.last_vehicle_frame = c.state.last_ffb_frame = time.monotonic()
            c._handle(raw)
            s = c.snapshot()
            faces = " ".join(f"{x:7.1f}" for x in s["shield_faces"])
            hp = f"{s['health']:.3f}" if s["health"] is not None else "-"
            g = f"{s['g']:+.2f}" if s["g"] is not None else "  -  "
            lvl = f"{s['shield_level']:.1f}" if s["shield_level"] is not None else "-"
            line = (f"G {g}  hull {hp}  hitlight {s['hit_light']}  gunfire {s['gunfire']:.2f}  "
                    f"shield {lvl}  faces [{faces}]")
            if line != last:
                print(f"{t - t0:8.2f}s  {line}")
                last = line


def status_line(st: dict, show_devices: bool = True) -> str:
    if not st["connected"]:
        err = st["error"]
        from sc_telemetry import passphrase_error
        if passphrase_error(err):
            reason = "wrong or missing telemetry passphrase"
        elif err is None or "UNAVAILABLE" in err:
            reason = "game not running / telemetry not enabled"
        else:
            reason = err
        s = f"telemetry: waiting ({reason[:50]})"
    elif st["g"] is None:
        s = f"telemetry: ok, no G meter ({short_ship_name(st['vehicle']) or 'not in a ship'})"
    else:
        s = f"G={st['g']:+5.2f} (ship max {st['gmax'] or 0:.2f})  {short_ship_name(st['vehicle'])[:28]}"
    ndev = f" [{len(st['devices'])} dev]" if show_devices else ""
    return f"{s:<64} gain {st['gain']:4.0%} -> {st['target']:4.0%}{ndev}"


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
def main():
    here = APP_DIR
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=here / "config.json")
    ap.add_argument("--monitor", action="store_true", help="read telemetry only, don't touch devices")
    ap.add_argument("--list", action="store_true", help="list force feedback devices and exit")
    ap.add_argument("--curve", action="store_true", help="print the gain curve and exit")
    ap.add_argument("--dump", action="store_true", help="print decoded raw frames and exit")
    ap.add_argument("--setup", action="store_true", help="enable SC telemetry and exit")
    ap.add_argument("--record", type=Path, metavar="FILE",
                    help="save raw telemetry frames to FILE while running (for calibration)")
    ap.add_argument("--analyze", type=Path, metavar="FILE",
                    help="print G / shields / health / gunfire over time from a --record file")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.analyze:
        analyze_recording(args.analyze)
        return
    if args.curve:
        print_curve(cfg)
        return
    if args.list:
        ds = DeviceSet(cfg)
        ds.rescan(announce=True)
        if not ds.devices:
            print("none found. Run `python ffb_hid.py -v` for details.")
        ds.close()
        return
    if args.setup or cfg["auto_enable_telemetry"]:
        setup_telemetry(cfg)
        if args.setup:
            return

    if args.dump:
        from sc_telemetry import TelemetryClient, dump
        frames = []
        client = TelemetryClient(cfg["telemetry_address"], on_raw=frames.append,
                                 passphrase_provider=lambda: telemetry_passphrase(cfg))
        client.start()
        print(f"waiting for frames from {cfg['telemetry_address']} ...")
        t0 = time.monotonic()
        while len(frames) < 5 and time.monotonic() - t0 < 30:
            time.sleep(0.1)
        client.stop()
        if not frames:
            print("no frames received:", client.state.last_error)
        for i, fr in enumerate(frames):
            print(f"--- frame {i} ({len(fr)} bytes) ---")
            print(dump(fr))
        return

    if not args.monitor and not single_instance():
        print("Another instance of gforce_ffb is already running (console or GUI); exiting.")
        return

    scaler = Scaler(cfg, write_devices=not args.monitor, log=lambda m: print("\n" + m))
    scaler.config_path = args.config
    if args.record:
        scaler.record_path = args.record
        print(f"recording raw telemetry to {args.record}")
    running = True

    def _quit(*_):
        nonlocal running
        running = False
    signal.signal(signal.SIGINT, _quit)
    signal.signal(signal.SIGTERM, _quit)
    if hasattr(signal, "SIGBREAK"):   # console window closed
        signal.signal(signal.SIGBREAK, _quit)

    print(f"connecting to Star Citizen telemetry at {cfg['telemetry_address']} (Ctrl+C to quit)")
    scaler.start()
    try:
        while running and scaler.is_alive():
            print("\r" + status_line(scaler.status, not args.monitor) + "   ", end="", flush=True)
            time.sleep(cfg["status_interval_s"])
    finally:
        print("\nrestoring idle gain and exiting")
        scaler.stop()


if __name__ == "__main__":
    main()
