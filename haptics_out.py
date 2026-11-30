"""
External haptics output: stream every effect's live intensity to other devices.

The effect engine publishes named channels on a HapticBus (0..1 each):
    gforce          G-force level (|G| / g_high, capped at 1)
    gain            the stick strength actually being applied
    gunfire         firing shake (held while firing; per-shot pulses on 5.0+)
    missile         missile launch kick (tapers over ~1 s)
    hit             any hit jerk (decays over the jerk)
    hit_energy      energy hits only        (5.0+, needs shield/hull values)
    hit_ballistic   ballistic hits only     (5.0+)
    hits_sustained  constant hits (held)
    crash           crash / explosion shake
    stick_shaker    the game's stick-shaker channel (5.0+)
plus raw values: g, g_max, and the game's own per-axis force feedback request
(ffb_angular_x_resistance, ffb_angular_x_damping, ... ffb_linear_z_damping) when sent.

Outputs (enable in config.json, both off by default):
  UDP JSON  one JSON object per packet, e.g.
            {"gforce":0.42,"gain":0.61,"gunfire":0.0,...,"g":6.3,"g_max":22.9}
            Works with SimHub's UDPConnector plugin (JSON key/value over UDP), Node-RED,
            or any custom bridge. Default 127.0.0.1:20777.
  Serial    one text line per update for an Arduino, e.g.
            G:0.42,GF:0.00,MS:0.00,HT:0.18,HS:0.00,CR:0.00,SS:0.00
            See arduino/SC_FFB_FX_Haptics/SC_FFB_FX_Haptics.ino. Needs pyserial.
"""
from __future__ import annotations

import json
import socket
import threading
import time

CHANNELS = ("gforce", "gain", "gunfire", "missile", "hit", "hit_energy", "hit_ballistic",
            "hits_sustained", "crash", "stick_shaker")
SERIAL_KEYS = (("G", "gforce"), ("GF", "gunfire"), ("MS", "missile"), ("HT", "hit"),
               ("HS", "hits_sustained"), ("CR", "crash"), ("SS", "stick_shaker"))


class HapticBus:
    """Thread-safe store of channel levels. pulse() decays linearly to 0 over ms;
    hold() stays until changed. A channel's value is the max of both."""

    def __init__(self):
        self._lock = threading.Lock()
        self._held: dict[str, float] = {}
        self._pulses: dict[str, list[tuple[float, float, float]]] = {}
        self.raw: dict[str, float] = {}

    def pulse(self, ch: str, level: float, ms: float):
        with self._lock:
            self._pulses.setdefault(ch, []).append((time.monotonic(), max(0.0, min(1.0, level)),
                                                    max(1.0, ms) / 1000))

    def hold(self, ch: str, level: float):
        with self._lock:
            self._held[ch] = max(0.0, min(1.0, level))

    def set_raw(self, **values):
        with self._lock:
            self.raw.update(values)

    def snapshot(self) -> dict:
        now = time.monotonic()
        out = {}
        with self._lock:
            for ch in CHANNELS:
                v = self._held.get(ch, 0.0)
                live = []
                for t0, lvl, dur in self._pulses.get(ch, ()):
                    age = now - t0
                    if age < dur:
                        live.append((t0, lvl, dur))
                        v = max(v, lvl * (1.0 - age / dur))
                self._pulses[ch] = live
                out[ch] = round(v, 4)
            out.update({k: (round(v, 4) if isinstance(v, float) else v) for k, v in self.raw.items()})
        return out


class HapticOutputs(threading.Thread):
    """Sends the bus at haptic_output_hz to whichever outputs are enabled. Reads cfg live,
    so outputs can be switched on/off and re-pointed without a restart."""

    def __init__(self, bus: HapticBus, cfg: dict, log=print):
        super().__init__(daemon=True, name="haptic-outputs")
        self.bus, self.cfg, self.log = bus, cfg, log
        self._halt = threading.Event()
        self._sock = None
        self._serial = None
        self._serial_key = None
        self._serial_retry = 0.0

    def stop(self):
        self._halt.set()

    def _send_udp(self, snap: dict):
        if self._sock is None:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._sock.sendto(json.dumps(snap, separators=(",", ":")).encode(),
                              (self.cfg["haptic_udp_host"], int(self.cfg["haptic_udp_port"])))
        except OSError:
            pass   # nobody listening is fine for UDP

    def _send_serial(self, snap: dict):
        key = (self.cfg["haptic_serial_port"], int(self.cfg["haptic_serial_baud"]))
        if self._serial is not None and key != self._serial_key:
            self._close_serial()
        if self._serial is None:
            if time.monotonic() < self._serial_retry:
                return
            try:
                import serial   # pyserial
                self._serial = serial.Serial(key[0], key[1], timeout=0, write_timeout=0)
                self._serial_key = key
                self.log(f"haptics: serial output on {key[0]} @ {key[1]}")
            except ImportError:
                self.log("haptics: serial output needs pyserial (pip install pyserial)")
                self._serial_retry = time.monotonic() + 30
                return
            except Exception as e:   # port missing / busy: retry later
                self.log(f"haptics: can't open {key[0]}: {e}")
                self._serial_retry = time.monotonic() + 5
                return
        line = ",".join(f"{k}:{snap.get(ch, 0.0):.2f}" for k, ch in SERIAL_KEYS) + "\n"
        try:
            self._serial.write(line.encode())
        except Exception:
            self._close_serial()
            self._serial_retry = time.monotonic() + 2

    def _close_serial(self):
        try:
            self._serial.close()
        except Exception:
            pass
        self._serial = None

    def run(self):
        while not self._halt.is_set():
            c = self.cfg
            if c["haptic_udp_enabled"] or c["haptic_serial_enabled"]:
                snap = self.bus.snapshot()
                if c["haptic_udp_enabled"]:
                    self._send_udp(snap)
                if c["haptic_serial_enabled"]:
                    self._send_serial(snap)
                elif self._serial is not None:
                    self._close_serial()
            self._halt.wait(1.0 / max(1, c["haptic_output_hz"]))
        # leave everything at rest
        if self._serial is not None:
            try:
                self._serial.write((",".join(f"{k}:0.00" for k, _ in SERIAL_KEYS) + "\n").encode())
            except Exception:
                pass
            self._close_serial()
