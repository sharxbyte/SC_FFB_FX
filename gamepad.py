"""
Gamepad rumble, and "haptics follow the controller last used".

LastUsed      watches every controller and remembers which kind was used last: a gamepad
              or a stick. With "haptics_last_used_only" on, only that one gets effects.
              The motion chair isn't a controller, so it always plays.
RumbleMixer   turns the haptics bus levels into two vibration bands, low and high. Each
              effect has its own feel; hits go from mushy (a slow, deep swell: energy on
              shields) to sharp (an instant, high, short crack: ballistic, hull) with the
              bus's hit_sharpness.
RumbleOutput  sends the mix to the gamepad in use.

Pads that can rumble:
  - Switch Pro Controllers and pads using the same protocol, over Bluetooth or USB. Both
    vibration bands have a real frequency here. (Clones with plain motors ignore the
    frequency but still follow the strengths.)
  - anything XInput: Xbox pads, and pads a tool presents as one. Low band = the heavy
    left motor, high band = the light right motor.
Other gamepads still count for "last used" and still move the chair; they don't rumble.

`python gamepad.py` lists the gamepads; `--test` plays each effect's feel on them;
`--buttons` prints buttons, D-pad and stick movement as you use them, for 30 seconds.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import threading
import time

import ffb_hid as H
from pilot_input import HAT_XY, PilotInput, normalise  # noqa: F401  (HAT_XY: tests)


# --------------------------------------------------------------------------
# XInput
# --------------------------------------------------------------------------
class _XGamepad(ctypes.Structure):
    _fields_ = [("wButtons", wt.WORD), ("bLeftTrigger", ctypes.c_ubyte), ("bRightTrigger", ctypes.c_ubyte),
                ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short),
                ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short)]


class _XState(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wt.DWORD), ("Gamepad", _XGamepad)]


class _XVibration(ctypes.Structure):
    _fields_ = [("wLeftMotorSpeed", wt.WORD), ("wRightMotorSpeed", wt.WORD)]


def _load_xinput():
    for name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
        try:
            return ctypes.WinDLL(name)
        except OSError:
            continue
    return None


_xinput = _load_xinput()
# XInput button bit -> the button numbers pilot_input uses for Switch pads (8 = ZR / RT)
_XBUTTONS = {0x1000: 1, 0x2000: 2, 0x4000: 3, 0x8000: 4, 0x0100: 5, 0x0200: 6,
             0x0020: 9, 0x0010: 10, 0x0040: 11, 0x0080: 12}


class XInputPad:
    """One XInput slot, with the same axes / pressed / hat a pilot_input.Controller has."""
    kind, is_pad, virtual = "xinput", True, False

    def __init__(self, index: int):
        self.index = index
        self.id = f"XInput#{index + 1}"
        self.path = self.id
        self.product = f"Xbox-style controller {index + 1}"
        self.axes = {n: {"min": -32768, "max": 32767, "value": 0.0} for n in ("X", "Y", "Rx", "Ry")}
        self.pressed: frozenset = frozenset()
        self.hat = (0, 0)
        self.connected = False

    def is_alive(self) -> bool:
        return self.connected

    def poll(self) -> bool:
        st = _XState()
        self.connected = _xinput.XInputGetState(self.index, ctypes.byref(st)) == 0
        if self.connected:
            g = st.Gamepad
            for name, v in (("X", g.sThumbLX), ("Y", -g.sThumbLY), ("Rx", g.sThumbRX), ("Ry", -g.sThumbRY)):
                self.axes[name]["value"] = v              # XInput's up is positive; ours is negative
            b = g.wButtons
            pressed = {n for bit, n in _XBUTTONS.items() if b & bit}
            if g.bLeftTrigger > 60:
                pressed.add(7)
            if g.bRightTrigger > 60:
                pressed.add(8)
            self.pressed = frozenset(pressed)
            self.hat = (bool(b & 8) - bool(b & 4), bool(b & 2) - bool(b & 1))
        return self.connected


# --------------------------------------------------------------------------
# Which controller was used last
# --------------------------------------------------------------------------
class LastUsed(threading.Thread):
    """Any button, D-pad press or clear stick movement makes a controller the one in use.

    A force feedback stick also moves by itself (centring, dropping when let go), so its
    axes only count when they move well away from centre, and not at all for a second after
    a gamepad takes over, while the stick settles. Devices without both X and Y (pedals,
    throttle quadrants) only count by their buttons; vJoy and the like never count."""
    MOVE = 0.25            # of an axis' half range
    SETTLE_S = 1.0

    def __init__(self, cfg: dict, pilot: PilotInput, log=print):
        super().__init__(daemon=True, name="last-used")
        self.cfg, self.pilot, self.log = cfg, pilot, log
        self._halt = threading.Event()
        self.kind: str | None = None               # "pad", "stick", or None: nothing used yet
        self.pad = None                            # the gamepad last used
        self.product = ""
        self._xpads = [XInputPad(i) for i in range(4)] if _xinput else []
        self._xscan = -1e9
        self.own_slot: int | None = None           # virtual_pad.VirtualPad's XInput slot: not a person
        self._ref: dict[str, dict[str, float]] = {}
        self._seen: dict[str, tuple] = {}
        self._settle_until = 0.0
        pilot.active_pad = self.active_pad

    # ---- what the rest of the app asks ----
    def active_pad(self):
        pad = self.pad
        return pad if self.kind == "pad" and pad is not None and pad.is_alive() else None

    def pads(self) -> list:
        with self.pilot._lock:
            hid = [c for c in self.pilot.controllers if c.is_pad and c.kind != "xinput" and c.is_alive()]
        return hid + [x for x in self._xpads if x.connected]

    def sticks_allowed(self) -> bool:
        return not self.cfg.get("haptics_last_used_only", True) or self.active_pad() is None

    def rumble_pad(self, have_sticks: bool):
        """The gamepad that should rumble now, or None. Until something is used, a gamepad
        only rumbles if there's no force feedback stick."""
        pad = self.active_pad()
        if pad is not None:
            return pad
        if self.cfg.get("haptics_last_used_only", True) and (self.kind == "stick" or have_sticks):
            return None
        return next((p for p in self.pads() if p.kind in ("switch", "xinput")), None)

    def pad_buttons(self) -> frozenset:
        pad = self.active_pad()
        return pad.pressed if pad is not None else frozenset()

    # ---- internals ----
    def used(self, c, now: float) -> bool:
        """True if somebody just used this controller."""
        first = c.path not in self._seen
        prev_pressed, prev_hat = self._seen.get(c.path, (c.pressed, c.hat))
        self._seen[c.path] = (c.pressed, c.hat)
        hit = bool(c.pressed - prev_pressed) or (c.hat != prev_hat and c.hat != (0, 0))
        if not c.is_pad and not {"X", "Y"} <= set(c.axes):
            return hit
        refs = self._ref.setdefault(c.path, {})
        for name, a in c.axes.items():
            v = normalise(a["value"], a, {"deadzone": 0.0})
            ref = refs.setdefault(name, v)
            if first or (not c.is_pad and now < self._settle_until):
                refs[name] = v
            elif abs(v - ref) >= self.MOVE:
                refs[name] = v
                hit = hit or (abs(v) >= self.MOVE and abs(v) > abs(ref))   # away from centre
            else:
                refs[name] = ref + (v - ref) * 0.01                        # follow slow drift
        return hit

    def step(self, now: float, controllers):
        for c in controllers:
            if c.virtual or not self.used(c, now):
                continue
            kind = "pad" if c.is_pad else "stick"
            if kind != self.kind or (c.is_pad and c is not self.pad):
                self.log(f"in use: {c.product}")
                if kind == "pad" and self.kind != "pad":
                    self._settle_until = now + self.SETTLE_S
                self.kind, self.product = kind, c.product
                if c.is_pad:
                    self.pad = c
        if self.kind == "pad" and not self.pad.is_alive():      # switched off or out of range
            self.log(f"{self.pad.product} disconnected")
            self.kind, self.pad, self.product = None, None, ""

    def run(self):
        while not self._halt.is_set():
            self.pilot.rescan()
            now = time.monotonic()
            scan = now - self._xscan >= 3.0                     # polling an empty slot is slow
            if scan:
                self._xscan = now
            for x in self._xpads:
                if x.index == self.own_slot:
                    x.connected = False
                elif x.connected or scan:
                    x.poll()
            with self.pilot._lock:
                hid = [c for c in self.pilot.controllers if c.kind != "xinput" and c.is_alive()]
            # A controller that went away starts afresh when it returns.
            live = hid + [x for x in self._xpads if x.connected]
            paths = {c.path for c in live}
            for d in (self._seen, self._ref):
                for p in set(d) - paths:
                    del d[p]
            self.step(now, live)
            self._halt.wait(0.02)

    def stop(self):
        self._halt.set()


# --------------------------------------------------------------------------
# Haptics bus -> two vibration bands
# --------------------------------------------------------------------------
# channel: (low Hz, low strength, high Hz, high strength)
VOICES = {
    "gforce": (50, 0.5, 90, 0.0),
    "gunfire": (110, 0.7, 240, 0.8),
    "missile": (60, 1.0, 120, 0.3),
    "hits_sustained": (90, 0.8, 180, 0.4),
    "crash": (45, 1.0, 95, 0.7),
    "stick_shaker": (130, 0.3, 250, 0.6),
    "boost": (70, 0.9, 140, 0.3),
    "landing": (50, 1.0, 110, 0.4),
    "engine": (60, 0.6, 120, 0.1),
    "road": (90, 0.3, 160, 0.4),
}
HIT_MUSHY = (55, 1.0, 100, 0.1)
HIT_SHARP = (160, 0.55, 320, 1.0)
REST = (160.0, 0.0, 320.0, 0.0)


class RumbleMixer:
    """mix() -> (low Hz, low 0..1, high Hz, high 0..1); the strongest effect wins a band."""
    ATTACK_S = 0.05        # swell of a fully mushy hit
    CHUG_HZ = 11.0         # shots per second while firing is only known as "held"

    def __init__(self):
        self._hit = self._hit_peak = self._hit_prev = 0.0
        self._gun = (0.0, 0.0)                     # level, since when it's been constant

    def _hit_level(self, x: float, sharp: float, dt: float) -> float:
        if x > self._hit_prev + 0.01:              # a new hit
            self._hit_peak = x
        self._hit_prev = x
        if x <= 0:
            self._hit = 0.0
            return 0.0
        # Sharp hits fall away faster than the bus's straight decay; mushy ones swell first.
        shaped = self._hit_peak * min(1.0, x / self._hit_peak) ** (1 + 1.5 * sharp)
        tau = self.ATTACK_S * (1 - sharp)
        if shaped <= self._hit or tau < 0.005:
            self._hit = shaped
        else:
            self._hit += (shaped - self._hit) * (1 - math.exp(-dt / tau))
        return self._hit

    def _gun_level(self, x: float, now: float) -> float:
        """Per-shot pulses pass through. A steady level (firing, but no shot timing from
        the game) becomes separate shots instead of one long buzz."""
        if x <= 0 or abs(x - self._gun[0]) > 1e-6:
            self._gun = (x, now)
        held = now - self._gun[1]
        if x > 0 and held > 0.05 and (held * self.CHUG_HZ) % 1.0 > 0.5:
            return x * 0.2
        return x

    def mix(self, levels: dict, strength: float, now: float, dt: float) -> tuple:
        sharp = max(0.0, min(1.0, float(levels.get("hit_sharpness", 1.0))))
        parts = [(self._hit_level(levels.get("hit", 0.0), sharp, dt),
                  tuple(m + (s - m) * sharp for m, s in zip(HIT_MUSHY, HIT_SHARP)))]
        for ch, voice in VOICES.items():
            x = levels.get(ch, 0.0)
            if ch == "gunfire":
                x = self._gun_level(x, now)
            parts.append((x, voice))
        lo_f, lo_a, hi_f, hi_a = REST
        for x, (lf, la, hf, ha) in parts:
            if x <= 0.004:
                continue
            # Effect levels are tuned for force feedback motors, where 0.2 is a firm push;
            # the curve brings them up to what a rumble motor needs.
            a = min(1.0, strength * min(1.0, x) ** 0.6)
            if a * la > lo_a:
                lo_f, lo_a = lf, a * la
            if a * ha > hi_a:
                hi_f, hi_a = hf, a * ha
        return lo_f, lo_a, hi_f, hi_a


# --------------------------------------------------------------------------
# Drivers
# --------------------------------------------------------------------------
def encode_switch(lo_f: float, lo_a: float, hi_f: float, hi_a: float) -> bytes:
    """One side's 4 rumble bytes (the encoding is documented in dekuNukem's
    Nintendo_Switch_Reverse_Engineering). At rest: 00 01 40 40."""
    def amp(a):                                    # 0..100 steps
        a = max(0.0, min(1.0, a))
        if a < 0.005:
            return 0
        x = math.log2(a * 1000) * 32 - 0x60
        enc = x / (5 - a * a) - 1 if a < 0.117 else x - 0x5C if a < 0.23 else x * 2 - 0xF6
        return max(1, min(100, round(enc / 2)))
    hf = (round(math.log2(max(82.0, min(1252.0, hi_f)) / 10) * 32) - 0x60) * 4
    lf = round(math.log2(max(41.0, min(626.0, lo_f)) / 10) * 32) - 0x40
    ha, la = amp(hi_a), amp(lo_a)
    return bytes((hf & 0xFF, (ha * 2) + (hf >> 8), lf | (la & 1) << 7, 0x40 + (la >> 1)))


class SwitchRumble:
    """Rumble for one Switch-protocol pad, on its own write handle."""

    def __init__(self, pad):
        self.n = max(49, pad.out_len)
        self.count = 0
        self.h = H.kernel32.CreateFileW(pad.path, H.GENERIC_READ | H.GENERIC_WRITE,
                                        H.FILE_SHARE_READ | H.FILE_SHARE_WRITE, None,
                                        H.OPEN_EXISTING, 0, None)
        if self.h in (None, H.INVALID_HANDLE_VALUE):
            raise OSError(f"can't open for rumble, WinError {ctypes.get_last_error()}")
        try:
            rest = encode_switch(*REST) * 2
            self._write(b"\x01", rest + b"\x48\x01")        # subcommand 0x48: vibration on
            time.sleep(0.05)                               # it takes one command at a time
            # 0x30: player 1 light. Without it the lights keep sweeping, as if pairing.
            self._write(b"\x01", rest + b"\x30\x01")
        except OSError:
            self.close()
            raise

    def _write(self, report_id: bytes, payload: bytes):
        data = report_id + bytes((self.count & 0x0F,)) + payload
        self.count += 1
        buf = (ctypes.c_ubyte * self.n)(*data)
        done = wt.DWORD()
        if (not H.kernel32.WriteFile(self.h, buf, self.n, ctypes.byref(done), None)
                and not H.hid.HidD_SetOutputReport(self.h, buf, self.n)):
            raise OSError(f"rumble write failed, WinError {ctypes.get_last_error()}")

    def send(self, mix: tuple):
        self._write(b"\x10", encode_switch(*mix) * 2)

    def close(self):
        if self.h:
            H.kernel32.CloseHandle(self.h)
            self.h = None


class XInputRumble:
    def __init__(self, pad):
        self.index = pad.index

    def send(self, mix: tuple):
        v = _XVibration(round(mix[1] * 65535), round(mix[3] * 65535))
        err = _xinput.XInputSetState(self.index, ctypes.byref(v))
        if err:
            raise OSError(f"rumble write failed, XInput error {err}")

    def close(self):
        pass


DRIVERS = {"switch": SwitchRumble, "xinput": XInputRumble}


class RumbleOutput(threading.Thread):
    """Plays the haptics on the gamepad in use. Silent pads get no traffic, so they can
    still go to sleep.

    levels() -> the bus snapshot for the gamepad; settings() -> (enabled, strength);
    have_sticks() -> whether a force feedback stick is connected; game_rumble() -> (heavy,
    light) 0..1, the rumble a game sends to the virtual Xbox controller."""
    PERIOD_S = 0.02
    REFRESH_S = 0.06       # a Switch pad's vibration fades unless it's repeated

    def __init__(self, tracker: LastUsed, levels, settings, have_sticks, log=print,
                 game_rumble=lambda: (0.0, 0.0)):
        super().__init__(daemon=True, name="gamepad-rumble")
        self.tracker, self.levels, self.settings = tracker, levels, settings
        self.have_sticks, self.log, self.game_rumble = have_sticks, log, game_rumble
        self._halt = threading.Event()
        self.mixer = RumbleMixer()
        self.state = {"pad": None, "error": None, "in_use": None}
        self._pad = self._drv = None
        self._sent, self._sent_t, self._retry = REST, 0.0, 0.0

    def stop(self):
        self._halt.set()

    def _release(self):
        """Leave the current pad at rest and let go of it."""
        if self._drv is not None:
            try:
                if self._sent != REST:
                    self._drv.send(REST)
            except OSError:
                pass                               # it's gone: nothing left to silence
            self._drv.close()
        self._pad = self._drv = None
        self._sent = REST

    def step(self, now: float, dt: float):
        enabled, strength = self.settings()
        pad = self.tracker.rumble_pad(self.have_sticks()) if enabled else None
        if pad is not self._pad:
            self._release()
            self._pad, self._retry = pad, 0.0
            self.state["error"] = None
        self.state["in_use"] = self.tracker.product or None
        self.state["pad"] = pad.product if pad is not None else None
        mix = self.mixer.mix(self.levels(), strength, now, dt)
        heavy, light = (min(1.0, g * strength) for g in self.game_rumble())
        lo_f, lo_a, hi_f, hi_a = mix
        mix = (lo_f if lo_a >= heavy else REST[0], max(lo_a, heavy),
               hi_f if hi_a >= light else REST[2], max(hi_a, light))
        if pad is None:
            return
        if pad.kind not in DRIVERS:
            self.state["error"] = "this gamepad's rumble isn't supported"
            return
        if self._drv is None and now < self._retry:
            return
        try:
            if self._drv is None:
                self._drv = DRIVERS[pad.kind](pad)
                self._sent = REST
                self.state["error"] = None
            if mix != self._sent or (mix != REST and now - self._sent_t >= self.REFRESH_S):
                self._drv.send(mix)
                self._sent, self._sent_t = mix, now
        except OSError as e:
            if self.state["error"] is None:
                self.log(f"{pad.product}: {e}")
            self.state["error"] = str(e)
            if self._drv is not None:
                self._drv.close()
            self._drv, self._sent, self._retry = None, REST, now + 3.0

    def run(self):
        prev = time.monotonic()
        while not self._halt.is_set():
            now = time.monotonic()
            self.step(now, now - prev)
            prev = now
            self._halt.wait(self.PERIOD_S)
        self._release()


def describe(pad) -> str:
    """What's being pressed and moved on a pad, in words. Sticks go in coarse steps."""
    parts = [f"button {n}" for n in sorted(pad.pressed)]
    x, y = pad.hat
    if (x, y) != (0, 0):
        parts.append("D-pad " + " ".join(w for w in (("up", "", "down")[y + 1], ("left", "", "right")[x + 1]) if w))
    for name, xa, ya in (("left stick", "X", "Y"), ("right stick", "Rx", "Ry")):
        if xa in pad.axes and ya in pad.axes:
            vx, vy = (round(normalise(pad.axes[a]["value"], pad.axes[a], {"deadzone": 0.2}) * 2) / 2 for a in (xa, ya))
            if vx or vy:
                parts.append(f"{name} x {vx:+.1f} y {vy:+.1f}")
    return ", ".join(parts) or "at rest"


def main():
    import sys
    pilot = PilotInput({"rescan_s": 1e9})
    tracker = LastUsed(pilot.cfg, pilot)
    pilot.rescan(force=True)
    for x in tracker._xpads:
        x.poll()
    pads = tracker.pads()
    if not pads:
        print("No gamepad found. A Bluetooth pad has to be awake: press a button on it first.")
    demo = (("gunfire", {"gunfire": 0.3}, 0.8), ("shield hit, energy: mushy", {"hit": 0.5, "hit_sharpness": 0.0}, 0.3),
            ("hull hit, energy: between", {"hit": 0.5, "hit_sharpness": 0.5}, 0.25),
            ("hull hit, ballistic: sharp", {"hit": 0.5, "hit_sharpness": 1.0}, 0.15),
            ("missile", {"missile": 0.4}, 1.0), ("crash", {"crash": 1.0}, 0.7))
    if "--buttons" in sys.argv:
        shown, end = {}, time.monotonic() + 30
        while time.monotonic() < end:
            for pad in pads:
                if pad.kind == "xinput":
                    pad.poll()
                text = describe(pad)
                if text != shown.get(pad.id, "at rest"):
                    shown[pad.id] = text
                    print(f"{pad.product}: {text}", flush=True)
            time.sleep(0.01)
    for pad in pads:
        print(f"{pad.product} ({pad.id}): {pad.kind}{'' if pad.kind in DRIVERS else ', no rumble support'}")
        if "--test" not in sys.argv or pad.kind not in DRIVERS:
            continue
        drv = DRIVERS[pad.kind](pad)
        for name, levels, secs in demo:
            print("  ", name)
            mixer, t0, prev = RumbleMixer(), time.monotonic(), time.monotonic()
            while (now := time.monotonic()) - t0 < secs:
                fade = 1.0 if "gunfire" in levels else 1 - (now - t0) / secs
                drv.send(mixer.mix({k: v if k == "hit_sharpness" else v * fade for k, v in levels.items()},
                                   1.0, now, now - prev))
                prev = now
                time.sleep(0.02)
            drv.send(REST)
            time.sleep(0.8)
        drv.close()
    pilot.close()


if __name__ == "__main__":
    main()
