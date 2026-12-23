"""
A virtual Xbox 360 controller, for games that ignore the real gamepad (Star Citizen skips
Bluetooth pads that report no USB IDs). Needs the ViGEmBus driver; talks to it directly.

It mirrors the Switch-protocol gamepad in use, and a game's profile can add to it:
  pedal_buttons   {"left": "X", "right": "A"}: pedals pressing pad buttons. "LT" and "RT"
                  follow the pedal's travel; the others are on/off.
  knife_edge      X + left / right bumper (or a pad's own extra buttons, listed in
                  "knife_edge_buttons") becomes X with the left stick held fully over.
  podracer        two joysticks as a podracer's engine levers: see podracer().

The game's own rumble comes back from the driver and is added to ours (gamepad.py). Our
own virtual pad is never mistaken for a second controller: its XInput slot is skipped.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import struct
import threading
import time

import ffb_hid as H
from pilot_input import normalise

BUS_GUID = H.GUID(0x96E42B22, 0xF5E9, 0x42F8, (ctypes.c_ubyte * 8)(0xB0, 0x43, 0xED, 0x0F, 0x93, 0x2F, 0x01, 0x4F))
PLUGIN, UNPLUG, CHECK_VERSION, WAIT_READY = 0x2AA004, 0x2AA008, 0x2AA00C, 0x2AA010
NOTIFICATION, SUBMIT, USER_INDEX = 0x2AE804, 0x2AA808, 0x2AE81C
FILE_FLAG_OVERLAPPED = 0x40000000
ERROR_IO_PENDING, ERROR_INVALID_PARAMETER, ERROR_ALREADY_EXISTS = 997, 87, 183

BITS = {"UP": 0x1, "DOWN": 0x2, "LEFT": 0x4, "RIGHT": 0x8, "START": 0x10, "BACK": 0x20, "LS": 0x40,
        "RS": 0x80, "LB": 0x100, "RB": 0x200, "GUIDE": 0x400, "A": 0x1000, "B": 0x2000, "X": 0x4000,
        "Y": 0x8000}
# pilot_input button number -> Xbox button, by position (the bottom button is A) ...
BY_POSITION = {1: "A", 2: "B", 3: "X", 4: "Y", 5: "LB", 6: "RB", 9: "BACK", 10: "START", 11: "LS",
               12: "RS", 13: "GUIDE"}
# ... or by the letter printed on a Nintendo-style pad
BY_LETTER = {**BY_POSITION, 1: "B", 2: "A", 3: "Y", 4: "X"}
ZL, ZR = 7, 8


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                ("Offset", wt.DWORD), ("OffsetHigh", wt.DWORD), ("hEvent", wt.HANDLE)]


_k = H.kernel32
_k.CreateEventW.restype = wt.HANDLE
_k.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
_k.CreateMutexW.restype = wt.HANDLE
_k.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
_k.DeviceIoControl.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD,
                               ctypes.c_void_p, ctypes.c_void_p]
_k.GetOverlappedResult.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.POINTER(wt.DWORD), wt.BOOL]


class Bus:
    """One virtual Xbox 360 controller on ViGEmBus. Raises OSError with a readable reason."""

    def __init__(self):
        self.h = self._mutex = None
        self.serial = 0
        self._note = None
        self.motors = (0.0, 0.0)               # the game's own rumble: heavy, light
        # SC FFB FX and PC FFB HPTC FX may both be running: one virtual pad is enough.
        self._mutex = _k.CreateMutexW(None, False, "Local\\FFB_FX_VirtualPad")
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            self.close()
            raise OSError("already provided by the other FFB FX program")
        try:
            self._plug_in()
        except OSError:
            self.close()
            raise

    def _plug_in(self):
        paths = H.interface_paths(BUS_GUID)
        if not paths:
            raise OSError("needs the ViGEmBus driver")
        self.h = _k.CreateFileW(paths[0], H.GENERIC_READ | H.GENERIC_WRITE, H.FILE_SHARE_READ | H.FILE_SHARE_WRITE,
                                None, H.OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
        if self.h in (None, H.INVALID_HANDLE_VALUE):
            raise OSError(f"can't open ViGEmBus, WinError {ctypes.get_last_error()}")
        self._call(CHECK_VERSION, struct.pack("<II", 8, 1), "ViGEmBus version not supported")
        for serial in range(1, 17):            # serials are shared with other programs
            if self._try(PLUGIN, struct.pack("<IIiHH", 16, serial, 0, 0x045E, 0x028E)) == 0:
                self.serial = serial
                break
        else:
            raise OSError("ViGEmBus refused a new controller")
        err = self._try(WAIT_READY, struct.pack("<II", 8, self.serial))
        if err not in (0, ERROR_INVALID_PARAMETER):            # not in drivers before 1.17
            raise OSError(f"the virtual controller didn't start, WinError {err}")

    def _try(self, code: int, data: bytes, out: bool = False):
        """0 or a Windows error; with out, (error, returned bytes)."""
        buf = ctypes.create_string_buffer(data, len(data))
        ov, n = OVERLAPPED(), wt.DWORD()
        ov.hEvent = _k.CreateEventW(None, True, False, None)
        try:
            ok = _k.DeviceIoControl(self.h, code, buf, len(data), buf if out else None,
                                    len(data) if out else 0, None, ctypes.byref(ov))
            err = 0 if ok else ctypes.get_last_error()
            if err == ERROR_IO_PENDING:
                err = 0 if _k.GetOverlappedResult(self.h, ctypes.byref(ov), ctypes.byref(n), True) \
                    else ctypes.get_last_error()
        finally:
            _k.CloseHandle(ov.hEvent)
        return (err, buf.raw) if out else err

    def _call(self, code: int, data: bytes, what: str):
        err = self._try(code, data)
        if err:
            raise OSError(f"{what}, WinError {err}")

    def user_index(self) -> int | None:
        """Our XInput slot (0..3), once Windows has assigned it."""
        err, raw = self._try(USER_INDEX, struct.pack("<III", 12, self.serial, 0xFFFFFFFF), out=True)
        i = struct.unpack("<III", raw)[2]
        return i if err == 0 and i < 4 else None

    def submit(self, rep: tuple):
        self._call(SUBMIT, struct.pack("<IIHBBhhhh", 20, self.serial, *rep), "virtual controller write failed")

    def poll_rumble(self):
        """Pick up the game's latest motor levels without waiting."""
        for _ in range(8):
            if self._note is None:
                buf = ctypes.create_string_buffer(struct.pack("<IIBBBx", 12, self.serial, 0, 0, 0), 12)
                ov = OVERLAPPED()
                ov.hEvent = _k.CreateEventW(None, True, False, None)
                self._note = (buf, ov)
                if (not _k.DeviceIoControl(self.h, NOTIFICATION, buf, 12, buf, 12, None, ctypes.byref(ov))
                        and ctypes.get_last_error() != ERROR_IO_PENDING):
                    self._drop_note()
                    return
            buf, ov = self._note
            n = wt.DWORD()
            if not _k.GetOverlappedResult(self.h, ctypes.byref(ov), ctypes.byref(n), False):
                return                         # nothing new
            self.motors = (buf.raw[8] / 255, buf.raw[9] / 255)
            self._drop_note()

    def _drop_note(self):
        if self._note:
            _k.CloseHandle(self._note[1].hEvent)
            self._note = None

    def close(self):
        if self.h not in (None, H.INVALID_HANDLE_VALUE):
            if self._note:                     # the driver still owns the buffer: take it back first
                _k.CancelIoEx(self.h, ctypes.byref(self._note[1]))
                _k.GetOverlappedResult(self.h, ctypes.byref(self._note[1]), ctypes.byref(wt.DWORD()), True)
                self._drop_note()
            if self.serial:
                self._try(UNPLUG, struct.pack("<II", 8, self.serial))
            _k.CloseHandle(self.h)
        self.h = None
        if self._mutex:
            _k.CloseHandle(self._mutex)
            self._mutex = None


def podracer(left: float, right: float, steer_gain: float = 1.0, deadzone: float = 0.06) -> tuple[float, float]:
    """Differential thrust. Each lever is -1 (pulled back) .. 1 (pushed forward); returns
    (thrust, steer): thrust is their average (negative = brake), steer half their
    difference, so the engine pushed harder swings the pod toward the other side."""
    def dz(v):
        return 0.0 if abs(v) <= deadzone else (abs(v) - deadzone) / (1 - deadzone) * (1 if v > 0 else -1)
    left, right = dz(left), dz(right)
    return (left + right) / 2, max(-1.0, min(1.0, (left - right) / 2 * steer_gain))


class Mapper:
    """Real pad + pedals -> an Xbox report: (buttons, LT, RT, LX, LY, RX, RY)."""
    REPRESS_S = 0.05        # X lets go this long, so the game sees it pressed with the stick over

    def __init__(self):
        self._knife = 0
        self._knife_t = 0.0

    @staticmethod
    def _axis(pad, name: str, cals: dict, up_positive: bool = False) -> int:
        a = pad.axes.get(name)
        if a is None:
            return 0
        cal = {"deadzone": 0.1, **(cals.get(f"{pad.id}/{name}") or {})}
        v = normalise(a["value"], a, cal)
        return round((-v if up_positive else v) * 32767)

    def report(self, pad, pedals: tuple, cfg, now: float, levers=None) -> tuple:
        """levers: (left, right) joysticks as (forward -1..1, pressed buttons), or None."""
        names: set[str] = set()
        lt = rt = lx = ly = rx = ry = 0
        pressed = pad.pressed if pad is not None else frozenset()
        if pad is not None:
            table = BY_LETTER if cfg.get("virtual_pad_match_letters") else BY_POSITION
            names = {table[b] for b in pressed if b in table}
            hx, hy = pad.hat
            names |= {n for n, on in (("LEFT", hx < 0), ("RIGHT", hx > 0), ("UP", hy < 0), ("DOWN", hy > 0)) if on}
            lt, rt = 255 * (ZL in pressed), 255 * (ZR in pressed)
            cals = cfg.get("pilot_axes_cal") or {}
            lx, ly = self._axis(pad, "X", cals), self._axis(pad, "Y", cals, True)
            rx, ry = self._axis(pad, "Rx", cals), self._axis(pad, "Ry", cals, True)

        knife = 0
        if cfg.get("knife_edge"):
            extra = cfg.get("knife_edge_buttons") or {}
            left = bool(pressed & set(extra.get("left", ())))
            right = bool(pressed & set(extra.get("right", ())))
            if pad is not None:                        # they're knife edge buttons only, here
                names -= {table[b] for side in extra.values() for b in side if b in table}
            if not (left or right) and "X" in names:
                left, right = "LB" in names, "RB" in names
            knife = right - left
        if knife != self._knife:
            self._knife, self._knife_t = knife, now
        if knife:
            names -= {"LB", "RB", "X"}
            lx = 32767 * knife

        presses = [((cfg.get("pedal_buttons") or {}).get(side), level)
                   for side, level in zip(("left", "right"), pedals)]
        if levers is not None:
            pod = cfg.get("podracer") or {}
            thrust, steer = podracer(levers[0][0], levers[1][0], float(pod.get("steer_gain", 1.0)))
            presses.append((pod.get("thrust", "RT"), max(0.0, thrust)))
            presses.append((pod.get("brake", "LT"), max(0.0, -thrust)))
            for side, (_, held) in zip(("left", "right"), levers):
                for number, target in (pod.get(f"{side}_buttons") or {}).items():
                    presses.append((target, float(int(number) in held)))
            if not knife and abs(steer) * 32767 > abs(lx):       # the pad's stick still works
                lx = round(steer * 32767)
        for target, level in presses:
            if target == "LT":
                lt = max(lt, round(level * 255))
            elif target == "RT":
                rt = max(rt, round(level * 255))
            elif target in BITS and level > 0.15:
                names.add(target)
        if knife:                                      # after the pedals and levers: X is the knife's now
            names.discard("X")
            if now - self._knife_t >= self.REPRESS_S:
                names.add("X")
        return sum(BITS[n] for n in names), lt, rt, lx, ly, rx, ry


class VirtualPad(threading.Thread):
    """Plugs the virtual controller in once there's something to feed it (a Switch-protocol
    pad is awake, or this game's pedals press buttons) and keeps it until the option or the
    program is switched off, so games don't lose their controller when the pad sleeps."""

    def __init__(self, cfg: dict, pilot, tracker, log=print):
        super().__init__(daemon=True, name="virtual-pad")
        self.cfg, self.pilot, self.tracker, self.log = cfg, pilot, tracker, log
        self.game_cfg = cfg                            # with the active game's profile on top
        self._halt = threading.Event()
        self._wake = threading.Event()
        self.mapper = Mapper()
        self.bus: Bus | None = None
        self.state = {"on": False, "error": None, "slot": None}
        self._retry = 0.0
        self._key_down = False

    def stop(self):
        self._halt.set()
        self._wake.set()

    def game_rumble(self) -> tuple[float, float]:
        return self.bus.motors if self.bus is not None else (0.0, 0.0)

    def _pad(self):
        pads = [p for p in self.tracker.pads() if p.kind == "switch"]
        used = self.tracker.pad
        pad = used if used in pads else pads[0] if pads else None
        if pad is not None:
            pad.on_report = self._wake.set             # pass input on the moment it arrives
        return pad

    def _levers(self, gcfg):
        """Both podracer sticks as Mapper.report wants them, or None when it's off, this game
        has no podracer settings, or a stick is missing."""
        pod = gcfg.get("podracer")
        if not pod or not self.cfg.get("podracer_enabled"):
            return None
        with self.pilot._lock:
            sticks = [c for c in self.pilot.controllers
                      if not (c.is_pad or c.virtual) and {"X", "Y"} <= set(c.axes) and c.is_alive()]
        by_id = {c.id: c for c in sticks}
        pair = [by_id.get(pod.get(s)) for s in ("left", "right")]
        if not pod.get("left") and not pod.get("right") and len(sticks) >= 2:
            pair = sticks[:2]
        if None in pair:
            return None
        cals = self.cfg.get("pilot_axes_cal") or {}
        return [(-normalise(c.axes["Y"]["value"], c.axes["Y"], {"deadzone": 0.0, **(cals.get(f"{c.id}/Y") or {})}),
                 c.pressed) for c in pair]             # forward is -Y

    def _hotkey(self, gcfg):
        vk = int(self.cfg.get("podracer_toggle_key") or 0)
        down = bool(vk and gcfg.get("podracer") and ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
        if down and not self._key_down:
            self.cfg["podracer_enabled"] = not self.cfg.get("podracer_enabled")
            self.log("podracer controls " + ("on" if self.cfg["podracer_enabled"] else "off"))
        self._key_down = down

    def _open(self):
        self.bus = Bus()
        slot, end = None, time.monotonic() + 2.0
        while slot is None and time.monotonic() < end and not self._halt.is_set():
            slot = self.bus.user_index()
            if slot is None:
                time.sleep(0.05)
        self.tracker.own_slot = slot
        self.state.update(on=True, error=None, slot=slot)
        self.log("virtual Xbox controller on" + (f" (slot {slot + 1})" if slot is not None else ""))

    def _close(self):
        if self.bus is not None:
            self.bus.close()
        self.bus = None
        self.tracker.own_slot = None
        self.state.update(on=False, slot=None)

    def run(self):
        sent, sent_t = None, 0.0
        while not self._halt.is_set():
            self._wake.wait(0.01)
            self._wake.clear()
            now = time.monotonic()
            if not self.cfg.get("virtual_pad_enabled"):
                if self.bus is not None:
                    self._close()
                    self.log("virtual Xbox controller off")
                self.state["error"], self._retry = None, 0.0
                self._halt.wait(0.2)
                continue
            gcfg = self.game_cfg
            pad = self._pad()
            self._hotkey(gcfg)
            levers = self._levers(gcfg)
            self.state["podracer"] = levers is not None
            if self.bus is None and (now < self._retry
                                     or (pad is None and levers is None and not gcfg.get("pedal_buttons"))):
                continue
            try:
                if self.bus is None:
                    self._open()
                    sent = None
                rep = self.mapper.report(pad, self.pilot.pedals() if gcfg.get("pedal_buttons") else (0.0, 0.0),
                                         gcfg, now, levers)
                if rep != sent or now - sent_t > 1.0:
                    self.bus.submit(rep)
                    sent, sent_t = rep, now
                self.bus.poll_rumble()
            except OSError as e:
                if self.state["error"] != str(e):
                    self.log(f"virtual Xbox controller: {e}")
                self._close()
                self.state["error"], self._retry = str(e), now + 5.0
        self._close()
