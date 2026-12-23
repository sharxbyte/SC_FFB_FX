"""
Pilot input: stick axes and buttons from any HID game controller (joystick, gamepad,
multi-axis: throttles, pedals, non-FFB sticks too), read on our own handle. The game
still gets its own copy of every report; we only listen.

Devices are named "VID:PID#n" (n counts devices with the same VID:PID, in path order),
e.g. "045E:001B#2". Axes are the Generic Desktop usages X, Y, Z, Rx, Ry, Rz, Slider,
Dial, Wheel.

Each axis is normalised to -1..1 through its calibration ("pilot_axes_cal" in
config.json): min / centre / max captured by the "move all axes" wizard, then a
deadzone, an invert and a response curve. Uncalibrated axes use the device's own
logical range.

The two chair inputs ("pilot_axes": pitch and roll) each name one device axis. Push
forward = -1 and pull back = +1 on most sticks, roll left = -1 and right = +1, which
match the chair's +pitch = tilt back, +roll = tilt right. A button pair can stand in for
an axis (keyboard-style 4DOF games): holding one ramps a virtual axis at a set rate.

Gamepads are told apart from sticks (Controller.kind), because the haptics follow the
controller last used (gamepad.py). While a gamepad is the one in use, the chair's pitch
and roll come from its "pad_axes" (default the left stick) plus the D-pad.

Switch Pro Controllers, and licensed or clone pads speaking the same protocol, have their
reports decoded here: which report format they send can change while they're connected, and
only one of the two matches what their HID descriptor says. Some clones report VID:PID
0000:0000 over Bluetooth, so the name and output reports identify them too.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time

import ffb_hid as H

GENERIC_DESKTOP = 0x01
BUTTON_PAGE = 0x09
GAME_USAGES = {0x04, 0x05, 0x08}          # joystick, gamepad, multi-axis controller
AXES = {0x30: "X", 0x31: "Y", 0x32: "Z", 0x33: "Rx", 0x34: "Ry", 0x35: "Rz",
        0x36: "Slider", 0x37: "Dial", 0x38: "Wheel"}
OK = H.HIDP_STATUS_SUCCESS
HIDP_STATUS_NULL = -0x7FEEFFFF            # 0x80110001: a hat switch at rest
HAT = 0x39
HAT_XY = ((0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1))   # clockwise from up
SWITCH_IDS = {(0x057E, 0x2009)}           # Nintendo Switch Pro Controller
PAD_KINDS = ("switch", "xinput", "pad")

_hid = H.hid
_hid.HidP_GetValueCaps.restype = ctypes.c_long
_hid.HidP_GetValueCaps.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wt.USHORT), ctypes.c_void_p]
_hid.HidP_GetUsageValue.restype = ctypes.c_long
_hid.HidP_GetUsageValue.argtypes = [ctypes.c_int, wt.USHORT, wt.USHORT, wt.USHORT,
                                    ctypes.POINTER(wt.ULONG), ctypes.c_void_p, ctypes.c_void_p, wt.ULONG]
_hid.HidP_GetUsages.restype = ctypes.c_long
_hid.HidP_GetUsages.argtypes = [ctypes.c_int, wt.USHORT, wt.USHORT, ctypes.POINTER(wt.USHORT),
                                ctypes.POINTER(wt.ULONG), ctypes.c_void_p, ctypes.c_void_p, wt.ULONG]
H.kernel32.ReadFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
H.kernel32.CancelIoEx.argtypes = [wt.HANDLE, ctypes.c_void_p]


def _signed(v: int, bits: int) -> int:
    return v - (1 << bits) if bits and v >= 1 << (bits - 1) else v


def _switch_stick(b, i: int) -> tuple[float, float]:
    """A packed 12-bit stick from a full Switch report, as 0..65535 with down positive
    (the pads' sticks reach about +-1400 counts from centre)."""
    x = b[i] | (b[i + 1] & 0x0F) << 8
    y = b[i + 1] >> 4 | b[i + 2] << 4

    def scale(v):
        return 32767.5 * (1 + max(-1.0, min(1.0, v)))
    return scale((x - 2048) / 1400), scale((2048 - y) / 1400)


def parse_switch(b) -> tuple[dict, frozenset, tuple] | None:
    """(axes, buttons, hat) from a Switch pad's input report, or None if it holds no
    controls. Buttons are numbered as in the simple report: 1 B, 2 A, 3 Y, 4 X, 5 L, 6 R,
    7 ZL, 8 ZR, 9 minus, 10 plus, 11 left stick, 12 right stick, 13 home, 14 capture; 15 and
    16 are spare bits some pads use for extra buttons."""
    if b[0] == 0x3F and len(b) >= 12:                              # simple report
        bits = b[1] | b[2] << 8
        axes = {n: float(b[i] | b[i + 1] << 8) for n, i in (("X", 4), ("Y", 6), ("Rx", 8), ("Ry", 10))}
        return (axes, frozenset(i + 1 for i in range(16) if bits >> i & 1),
                HAT_XY[b[3]] if b[3] < 8 else (0, 0))
    if b[0] in (0x21, 0x30, 0x31) and len(b) >= 12:                # full report
        r, mid, l = b[3], b[4], b[5]
        flags = (r & 4, r & 8, r & 1, r & 2, l & 0x40, r & 0x40, l & 0x80, r & 0x80,
                 mid & 1, mid & 2, mid & 8, mid & 4, mid & 0x10, mid & 0x20)
        lx, ly = _switch_stick(b, 6)
        rx, ry = _switch_stick(b, 9)
        hat = (bool(l & 4) - bool(l & 8), bool(l & 1) - bool(l & 2))
        return {"X": lx, "Y": ly, "Rx": rx, "Ry": ry}, frozenset(i + 1 for i, f in enumerate(flags) if f), hat
    return None


class Controller(threading.Thread):
    """One open game controller: reads input reports and keeps the latest raw axis
    values and pressed buttons."""

    def __init__(self, path: str, handle, pp, caps, vid: int, pid: int, product: str,
                 kind: str = "stick"):
        super().__init__(daemon=True, name="pilot-input")
        self.path, self.h, self.pp = path, handle, pp
        self.vid, self.pid, self.product = vid, pid, product
        self.kind = kind                               # "stick" or one of PAD_KINDS
        self.n = caps.InputReportByteLength
        self.out_len = caps.OutputReportByteLength
        self.hat = (0, 0)                              # x right, y down (toward you)
        self._hat_range = None
        self.id = ""                                   # "VID:PID#n", set by the scanner
        self.axes: dict[str, dict] = {}                # name -> {min, max, bits, signed, value}
        self.pressed: frozenset = frozenset()
        self.updated = 0.0
        self.on_report = None                          # called after each decoded Switch report
        self._halt = False
        count = wt.USHORT(caps.NumberInputValueCaps)
        vc = (H.HIDP_VALUE_CAPS * max(1, count.value))()
        if count.value and _hid.HidP_GetValueCaps(0, vc, ctypes.byref(count), pp) == OK:
            for v in vc[:count.value]:
                if v.UsagePage == GENERIC_DESKTOP and not v.IsRange and v.Usage == HAT and self._hat_range is None:
                    self._hat_range = (v.LogicalMin, v.LogicalMax)
                if v.UsagePage != GENERIC_DESKTOP or v.IsRange or v.Usage not in AXES:
                    continue
                lo, hi = v.LogicalMin, v.LogicalMax
                signed = lo < 0
                if hi <= lo:                           # unsigned field read with the sign bit set
                    lo, hi, signed = 0, (1 << v.BitSize) - 1, False
                self.axes[AXES[v.Usage]] = {"usage": v.Usage, "min": lo, "max": hi, "bits": v.BitSize,
                                            "signed": signed, "value": (lo + hi) / 2}
        if kind == "switch":
            self.axes = {n: {"min": 0, "max": 65535, "bits": 16, "signed": False, "value": 32767.5}
                         for n in ("X", "Y", "Rx", "Ry")}
        elif kind == "pad" and not {"X", "Y"} <= set(self.axes):
            self.kind = "stick"                        # e.g. T-Pedals call themselves a gamepad

    @property
    def is_pad(self) -> bool:
        return self.kind in PAD_KINDS

    @property
    def virtual(self) -> bool:
        """vJoy and the like: fed by software, so its movement isn't somebody's hand."""
        return H._is_virtual(self.vid, self.pid, self.product, self.path)

    def _read_hat(self, buf, val):
        lo, hi = self._hat_range
        st = _hid.HidP_GetUsageValue(0, GENERIC_DESKTOP, 0, HAT, ctypes.byref(val), self.pp, buf, self.n)
        if st == OK and lo <= val.value <= hi:
            i = val.value - lo
            self.hat = HAT_XY[(i * 2 if hi - lo == 3 else i) % 8]      # 4-way or 8-way
        elif st in (OK, HIDP_STATUS_NULL):
            self.hat = (0, 0)

    def run(self):
        buf = (ctypes.c_ubyte * self.n)()
        val = wt.ULONG()
        while not self._halt:
            got = wt.DWORD()
            if not H.kernel32.ReadFile(self.h, buf, self.n, ctypes.byref(got), None):
                break                                  # unplugged or closed
            if self.kind == "switch":
                got_controls = parse_switch(bytes(buf))
                if got_controls:
                    axes, self.pressed, self.hat = got_controls
                    for name, v in axes.items():
                        self.axes[name]["value"] = v
                    self.updated = time.monotonic()
                    if self.on_report:
                        self.on_report()
                continue
            if self._hat_range:
                self._read_hat(buf, val)
            for name, a in self.axes.items():
                # an axis missing from this report (multi-report devices) keeps its value
                if _hid.HidP_GetUsageValue(0, GENERIC_DESKTOP, 0, a["usage"], ctypes.byref(val),
                                           self.pp, buf, self.n) == OK:
                    raw = val.value
                    a["value"] = _signed(raw, a["bits"]) if a["signed"] else raw
            us = (wt.USHORT * 128)()
            cnt = wt.ULONG(128)
            if _hid.HidP_GetUsages(0, BUTTON_PAGE, 0, us, ctypes.byref(cnt), self.pp, buf, self.n) == OK:
                self.pressed = frozenset(us[:cnt.value])
            self.updated = time.monotonic()

    def stop(self):
        self._halt = True
        H.kernel32.CancelIoEx(self.h, None)
        H.kernel32.CloseHandle(self.h)
        if self.pp:
            _hid.HidD_FreePreparsedData(self.pp)
            self.pp = None


def _output_report_ids(pp, caps) -> set[int]:
    ids: set[int] = set()
    count = wt.USHORT(caps.NumberOutputValueCaps)
    if count.value:
        vc = (H.HIDP_VALUE_CAPS * count.value)()
        if _hid.HidP_GetValueCaps(H.HIDP_OUTPUT, vc, ctypes.byref(count), pp) == OK:
            ids = {v.ReportID for v in vc[:count.value]}
    return ids


def classify(path: str, vid: int, pid: int, product: str, usage: int, out_len: int,
             out_ids: set, switch_include=()) -> str:
    """"switch" (Switch Pro protocol), "xinput" (the HID side of an Xbox-style pad), "pad"
    (any other gamepad) or "stick"."""
    if "ig_" in path.lower():
        return "xinput"
    if (vid, pid) in SWITCH_IDS or H._matches(vid, pid, switch_include):
        return "switch"
    # Clones: the name, or the protocol's rumble (0x10) and command (0x01) output reports.
    if out_len >= 12 and vid in (0, 0x057E) and ("pro controller" in product.lower()
                                                 or {0x01, 0x10} <= out_ids):
        return "switch"
    return "pad" if usage == 0x05 else "stick"


def find_controllers(switch_include=()) -> list[Controller]:
    """Open every present HID joystick / gamepad / multi-axis controller for reading."""
    found = []
    for path in H._hid_interface_paths():
        h = H.kernel32.CreateFileW(path, H.GENERIC_READ, H.FILE_SHARE_READ | H.FILE_SHARE_WRITE,
                                   None, H.OPEN_EXISTING, 0, None)
        if h in (None, H.INVALID_HANDLE_VALUE):
            continue
        pp = ctypes.c_void_p()
        keep = False
        try:
            if not _hid.HidD_GetPreparsedData(h, ctypes.byref(pp)):
                continue
            caps = H.HIDP_CAPS()
            _hid.HidP_GetCaps(pp, ctypes.byref(caps))
            if caps.UsagePage != GENERIC_DESKTOP or caps.Usage not in GAME_USAGES:
                continue
            attrs = H.HIDD_ATTRIBUTES(Size=ctypes.sizeof(H.HIDD_ATTRIBUTES))
            _hid.HidD_GetAttributes(h, ctypes.byref(attrs))
            name = ctypes.create_unicode_buffer(128)
            _hid.HidD_GetProductString(h, name, ctypes.sizeof(name))
            product = name.value or "controller"
            kind = classify(path, attrs.VendorID, attrs.ProductID, product, caps.Usage,
                            caps.OutputReportByteLength, _output_report_ids(pp, caps), switch_include)
            c = Controller(path, h, pp, caps, attrs.VendorID, attrs.ProductID, product, kind)
            if c.axes or caps.NumberInputButtonCaps:
                found.append(c)
                keep = True
        finally:
            if not keep:
                if pp:
                    _hid.HidD_FreePreparsedData(pp)
                H.kernel32.CloseHandle(h)
    found.sort(key=lambda c: (c.vid, c.pid, c.path.lower()))
    seen: dict[tuple, int] = {}
    for c in found:
        k = (c.vid, c.pid)
        seen[k] = seen.get(k, 0) + 1
        c.id = f"{c.vid:04X}:{c.pid:04X}#{seen[k]}"
    return found


# --------------------------------------------------------------------------
# Normalisation
# --------------------------------------------------------------------------
def normalise(raw: float, axis: dict, cal: dict | None) -> float:
    """Raw HID value -> -1..1 with calibration (min/centre/max), deadzone, invert, curve."""
    cal = cal or {}
    lo = cal.get("min", axis["min"])
    hi = cal.get("max", axis["max"])
    mid = cal.get("centre", (axis["min"] + axis["max"]) / 2)
    if raw >= mid:
        x = (raw - mid) / (hi - mid) if hi != mid else 0.0
    else:
        x = (raw - mid) / (mid - lo) if mid != lo else 0.0
    x = max(-1.0, min(1.0, x))
    dz = float(cal.get("deadzone", 0.03))
    if abs(x) <= dz:
        x = 0.0
    else:
        x = (abs(x) - dz) / (1 - dz) * (1 if x > 0 else -1)
    curve = float(cal.get("curve", 1.0))
    if curve != 1.0:
        x = (abs(x) ** curve) * (1 if x > 0 else -1)
    return -x if cal.get("invert") else x


class PilotInput:
    """All controllers, rescanned now and then; resolves the configured chair inputs.

    cfg keys:
      "pilot_axes":     {"pitch": {"device": "045E:001B#2", "axis": "Y"},
                         "roll":  {"device": "045E:001B#2", "axis": "X"}}
                        device "" = the first stick that has that axis (not a gamepad
                        or a virtual device).
      "pad_axes":       {"pitch": "Y", "roll": "X", "dpad": true}, used while a gamepad
                        is the controller last used.
      "pedal_axes":     {"device": "", "left": "Z", "right": "Rz"}, separate pedals that
                        push the chair forward (right) and pull it back (left).
      "gamepad_switch_include": ["VID:PID"] of pads to treat as Switch Pro Controllers.
      "pilot_axes_cal": {"045E:001B#2/Y": {"min":0,"centre":512,"max":1023,
                                            "deadzone":0.03,"invert":false,"curve":1.0}}
      "button_axes":    {"name": {"device": "...", "neg": 3, "pos": 4, "rate": 2.0}}
    """

    def __init__(self, cfg: dict, log=print):
        self.cfg, self.log = cfg, log
        self.controllers: list[Controller] = []
        self._last_scan = -1e9
        self._virtual: dict[str, float] = {}
        self._vt: dict[str, float] = {}
        self._lock = threading.Lock()
        self._scan_lock = threading.Lock()             # the chair and gamepad.LastUsed share us
        self._pedal_rest: dict[str, float] = {}
        self.active_pad = lambda: None                 # the gamepad in use, set by gamepad.LastUsed

    def rescan(self, force: bool = False):
        with self._scan_lock:
            self._rescan(force)

    def _rescan(self, force: bool):
        now = time.monotonic()
        if not force and now - self._last_scan < self.cfg.get("rescan_s", 3.0):
            return
        self._last_scan = now
        try:
            fresh = find_controllers(self.cfg.get("gamepad_switch_include") or ())
        except OSError as e:
            self.log(f"pilot input: scan failed: {e}")
            return
        with self._lock:
            old = {c.path: c for c in self.controllers}
            keep, new = [], []
            for c in fresh:
                if c.path in old and old[c.path].is_alive():
                    o = old.pop(c.path)
                    o.id = c.id
                    keep.append(o)
                    c.stop()                           # the duplicate handle we just opened
                else:
                    c.start()
                    new.append(c)
            for o in old.values():
                o.stop()
            self.controllers = keep + new
        for c in new:
            self.log(f"pilot input: {c.product} ({c.id}), axes {', '.join(c.axes) or 'none'}")

    def close(self):
        with self._lock:
            for c in self.controllers:
                c.stop()
            self.controllers = []

    def device(self, dev_id: str, axis: str | None = None) -> Controller | None:
        with self._lock:
            for c in self.controllers:
                if (c.id == dev_id or (not dev_id and not c.is_pad and not c.virtual)) and (axis is None or axis in c.axes):
                    return c
        return None

    def axis(self, ref: dict | None) -> float | None:
        """Normalised value of {"device", "axis"}; None if that device/axis isn't there."""
        if not ref or not ref.get("axis"):
            return None
        c = self.device(ref.get("device", ""), ref["axis"])
        if c is None:
            return None
        a = c.axes[ref["axis"]]
        cal = (self.cfg.get("pilot_axes_cal") or {}).get(f"{c.id}/{ref['axis']}")
        return normalise(a["value"], a, cal)

    def button_axis(self, name: str) -> float | None:
        """A virtual axis ramped by a button pair (call once per tick)."""
        spec = (self.cfg.get("button_axes") or {}).get(name)
        if not spec:
            return None
        c = self.device(spec.get("device", ""))
        if c is None:
            return None
        now = time.monotonic()
        dt = min(0.1, now - self._vt.get(name, now))
        self._vt[name] = now
        v = self._virtual.get(name, 0.0)
        rate = float(spec.get("rate", 2.0))
        neg, pos = spec.get("neg") in c.pressed, spec.get("pos") in c.pressed
        if pos and not neg:
            v = min(1.0, v + rate * dt)
        elif neg and not pos:
            v = max(-1.0, v - rate * dt)
        else:                                          # released: back to centre
            v = v - min(abs(v), rate * dt) * (1 if v > 0 else -1)
        self._virtual[name] = v
        return v

    def stick(self, which: str) -> float | None:
        """The pilot's pitch or roll: from the gamepad while that's the controller last
        used ("pad_axes" and the D-pad), else from the stick ("pilot_axes")."""
        pad = self.active_pad()
        if pad is not None:
            pa = self.cfg.get("pad_axes") or {}
            a = pad.axes.get(pa.get(which, "Y" if which == "pitch" else "X"))
            v = normalise(a["value"], a, {"deadzone": 0.15}) if a else 0.0
            if pa.get("dpad", True):
                v += pad.hat[1 if which == "pitch" else 0]
            return max(-1.0, min(1.0, v))
        return self.axis((self.cfg.get("pilot_axes") or {}).get(which))

    def pedals(self) -> tuple[float, float]:
        """How far the (left, right) pedals are pressed, 0..1, from "pedal_axes". Device ""
        = the first one with both axes that isn't a stick or gamepad.

        A pedal's released position is its calibrated centre (where it was left when the
        calibration finished), or uncalibrated, the lowest reading so far."""
        pa = self.cfg.get("pedal_axes") or {}
        names = (pa.get("left", "Z"), pa.get("right", "Rz"))
        dev = pa.get("device", "")
        with self._lock:
            c = next((c for c in self.controllers if set(names) <= set(c.axes)
                      and (c.id == dev if dev else not (c.is_pad or c.virtual or {"X", "Y"} <= set(c.axes)))), None)
        if c is None or not c.updated:              # nothing real read yet
            return 0.0, 0.0
        return self._pedal(c, names[0]), self._pedal(c, names[1])

    def _pedal(self, c, name: str) -> float:
        key, a = f"{c.id}/{name}", c.axes[name]
        cal = (self.cfg.get("pilot_axes_cal") or {}).get(key)
        if cal:
            rest, lo, hi = cal["centre"], cal["min"], cal["max"]
            full = hi if hi - rest >= rest - lo else lo
        else:
            rest = self._pedal_rest[key] = min(a["value"], self._pedal_rest.get(key, a["value"]))
            full = a["max"]
        x = (a["value"] - rest) / (full - rest) if full != rest else 0.0
        dz = 0.08
        return max(0.0, min(1.0, (x - dz) / (1 - dz)))

    def snapshot(self) -> list[dict]:
        """Every controller's axes, raw and normalised, for the GUI's binding and
        calibration screens."""
        out = []
        cals = self.cfg.get("pilot_axes_cal") or {}
        with self._lock:
            for c in self.controllers:
                axes = {}
                for name, a in c.axes.items():
                    axes[name] = {"raw": a["value"], "min": a["min"], "max": a["max"],
                                  "value": normalise(a["value"], a, cals.get(f"{c.id}/{name}"))}
                out.append({"id": c.id, "product": c.product, "axes": axes,
                            "buttons": sorted(c.pressed)})
        return out
