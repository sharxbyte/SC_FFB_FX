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

__version__ = "1.0.0"

DEFAULTS = {
    "telemetry_address": "127.0.0.1:2942",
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
    "g_high": 9.0,
    # Use the ship's own G limit (the meter's "max") as g_high when the game reports it,
    # so every ship reaches gain_at_g_high at its own limit. g_high is the fallback.
    "g_high_from_ship": True,
    "gain_at_g_low": 0.35,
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
    # Gunfire: recoil pulses pulling the stick back toward you while your guns fire.
    "gunfire_enabled": False,
    "gunfire_intensity": 0.5,
    "gunfire_threshold": 0.05,     # game's gunfire channel value that counts as firing
    "gunfire_edge_delta": 0.05,    # a jump at least this big = a new shot
    "gunfire_interval_ms": 90,     # spacing of the Test button's burst only
    "gunfire_pulse_ms": 35,
    # Shield hits: a jolt pushing the stick away from the face that was hit.
    "shield_hit_enabled": False,
    "shield_hit_intensity": 0.6,
    "shield_min_drop": 0.003,      # ignore drops smaller than this fraction of the face
    "shield_full_scale_drop": 0.20,  # losing this fraction in one update = full-strength jolt
    # Push direction per face, for shields reporting 2/4/6 faces. Degrees the stick is
    # pushed: 0 forward, 90 right, 180 back toward you, 270 left. Face order is assumed
    # front, back, left, right, top, bottom; verify with --record if a ship feels wrong.
    "shield_face_push_deg": {"2": [180, 0], "4": [180, 0, 90, 270], "6": [180, 0, 90, 270, 0, 180]},
    # Hull hits: a shake; bigger hits shake harder and faster.
    "hull_hit_enabled": False,
    "hull_hit_intensity": 0.6,
    "hull_min_drop": 0.001,
    "hull_full_scale_drop": 0.10,
    # Effect direction calibration (device polar convention). Use the GUI Test buttons.
    "effect_direction_offset_deg": 180,
    "effect_flip_x": False,
    "effect_flip_y": False,
    # Keep effect strength independent of the G-force gain scaling.
    "effects_ignore_gforce_gain": True,
    # Send PID "Enable Actuators" when a device is found, for sticks whose motors stay
    # off until a game enables them. Safe: it never resets or stops the game's effects.
    "effects_enable_actuators": False,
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
USER_CFG_LINES = ["server.game.telemetry.enabled=1"]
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


def _exe_supports_cvar(exe: Path, needle: bytes = b"server.game.telemetry.enabled") -> bool:
    import mmap
    try:
        with open(exe, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            return m.find(needle) != -1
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
        client = TelemetryClient(cfg["telemetry_address"], on_raw=on_raw)
        client.start()

        smoother = Smoother(cfg["attack_s"], cfg["release_s"], cfg["idle_gain"])
        last_sent, last_send_t = None, 0.0
        last_rescan = last_port = time.monotonic()
        is_open = port_open(cfg["telemetry_address"])
        prev = time.monotonic()
        try:
            while not self._halt.is_set():
                now = time.monotonic()
                dt, prev = now - prev, now
                snap = client.snapshot(cfg["stale_after_s"])
                target = self.target_gain(snap)
                smoother.attack, smoother.release = cfg["attack_s"], cfg["release_s"]
                gain = smoother.step(target, dt)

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

                self.status = {"connected": snap["connected"], "g": snap["g"], "gmax": snap["gmax"],
                               "vehicle": snap["vehicle"], "error": snap["error"],
                               "gain": gain, "target": target,
                               "devices": [d.product for d in devices.devices], "port_open": is_open,
                               "effect_devices": len(effects.players),
                               "shield_faces": snap["shield_faces"], "shield_level": snap["shield_level"],
                               "health": snap["health"], "gunfire": snap["gunfire"],
                               "last_event": effects.last_event}
                self._halt.wait(1.0 / max(1, cfg["update_hz"]))
        finally:
            client.stop()
            if rec:
                rec.close()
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
        reason = "game not running / telemetry not enabled" if (err is None or "UNAVAILABLE" in err) \
            else err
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
    here = Path(__file__).resolve().parent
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
        client = TelemetryClient(cfg["telemetry_address"], on_raw=frames.append)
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
