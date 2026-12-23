"""
Play our own short force feedback effects (kicks, jolts, shakes) on HID PID devices,
alongside whatever the game is playing.

Star Citizen owns the device through DirectInput, but the PID protocol is just
HID reports, and devices with a *device-managed effect pool* hand out effect
slots to whoever asks. So we:

  1. Create New Effect (feature)  -> PID Block Load (feature) gives us a slot
  2. Set Envelope / Set Constant Force or Set Periodic (output)
  3. Set Effect (output): type, duration, direction
  4. Effect Operation: Start (output)
  5. Block Free once it has finished

Every report ID, field and range comes from the device's own descriptor via the
Windows HID parser, so this works on any compliant PID device, not just the FFB2.
Effects are short-lived and freed right after they finish, so we never hold
slots the game might want.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time

import ffb_hid as H

PID = 0x0F
GENERIC_DESKTOP = 0x01
ORDINAL = 0x0A

# PID usages
U_EFFECT_BLOCK_INDEX = 0x22
U_SET_EFFECT_REPORT = 0x21
U_EFFECT_TYPE = 0x25
U_ET_CONSTANT = 0x26
U_ET_SINE = 0x30
U_DURATION = 0x50
U_SAMPLE_PERIOD = 0x51
U_GAIN = 0x52
U_TRIGGER_BUTTON = 0x53
U_TRIGGER_REPEAT = 0x54
U_AXES_ENABLE = 0x55
U_DIRECTION_ENABLE = 0x56
U_DIRECTION = 0x57
U_START_DELAY = 0xA7
U_SET_ENVELOPE_REPORT = 0x5A
U_ATTACK_LEVEL, U_ATTACK_TIME, U_FADE_LEVEL, U_FADE_TIME = 0x5B, 0x5C, 0x5D, 0x5E
U_SET_PERIODIC_REPORT = 0x6E
U_OFFSET, U_MAGNITUDE, U_PHASE, U_PERIOD = 0x6F, 0x70, 0x71, 0x72
U_SET_CONSTANT_REPORT = 0x73
U_EFFECT_OPERATION_REPORT = 0x77
U_EFFECT_OPERATION = 0x78
U_OP_START = 0x79
U_OP_STOP = 0x7B
U_LOOP_COUNT = 0x7C
U_BLOCK_FREE_REPORT = 0x90
U_CREATE_NEW_EFFECT = 0xAB
U_BLOCK_LOAD_REPORT = 0x89
U_BLOCK_LOAD_STATUS = 0x8B
U_BLOCK_LOAD_SUCCESS = 0x8C
U_POOL_REPORT = 0x7F
U_DEVICE_MANAGED_POOL = 0xA9
U_BYTE_COUNT = 0x3B   # Generic Desktop page


class HIDP_BUTTON_CAPS(ctypes.Structure):
    _fields_ = [("UsagePage", wt.USHORT), ("ReportID", ctypes.c_ubyte), ("IsAlias", wt.BOOLEAN),
                ("BitField", wt.USHORT), ("LinkCollection", wt.USHORT), ("LinkUsage", wt.USHORT),
                ("LinkUsagePage", wt.USHORT), ("IsRange", wt.BOOLEAN), ("IsStringRange", wt.BOOLEAN),
                ("IsDesignatorRange", wt.BOOLEAN), ("IsAbsolute", wt.BOOLEAN),
                ("ReportCount", wt.USHORT), ("Reserved2", wt.USHORT),
                ("Reserved", wt.ULONG * 9),
                ("UsageMin", wt.USHORT), ("UsageMax", wt.USHORT), ("_r", wt.USHORT * 6)]


_hid = H.hid
_hid.HidP_GetButtonCaps.restype = ctypes.c_long
_hid.HidP_GetButtonCaps.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wt.USHORT), ctypes.c_void_p]
_hid.HidP_GetValueCaps.restype = ctypes.c_long
_hid.HidP_GetValueCaps.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wt.USHORT), ctypes.c_void_p]
_hid.HidP_SetUsages.restype = ctypes.c_long
_hid.HidP_SetUsages.argtypes = [ctypes.c_int, wt.USHORT, wt.USHORT, ctypes.POINTER(wt.USHORT),
                                ctypes.POINTER(wt.ULONG), ctypes.c_void_p, ctypes.c_void_p, wt.ULONG]
_hid.HidP_GetUsages.restype = ctypes.c_long
_hid.HidP_GetUsages.argtypes = [ctypes.c_int, wt.USHORT, wt.USHORT, ctypes.POINTER(wt.USHORT),
                                ctypes.POINTER(wt.ULONG), ctypes.c_void_p, ctypes.c_void_p, wt.ULONG]
_hid.HidP_GetUsageValue.restype = ctypes.c_long
_hid.HidP_GetUsageValue.argtypes = [ctypes.c_int, wt.USHORT, wt.USHORT, wt.USHORT,
                                    ctypes.POINTER(wt.ULONG), ctypes.c_void_p, ctypes.c_void_p, wt.ULONG]
_hid.HidD_GetFeature.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.ULONG]
H.kernel32.ReadFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
H.kernel32.CancelIoEx.argtypes = [wt.HANDLE, ctypes.c_void_p]

OK = H.HIDP_STATUS_SUCCESS


class EffectsUnsupported(Exception):
    pass


class _Report:
    """Builder for one HID report, filled by usage using the device's caps."""

    def __init__(self, player: "EffectPlayer", rtype: int, report_id: int):
        self.p, self.rtype, self.rid = player, rtype, report_id
        n = player.out_len if rtype == H.HIDP_OUTPUT else player.feat_len
        self.buf = (ctypes.c_ubyte * n)()
        self.buf[0] = report_id

    def value(self, page: int, usage: int, physical: float, raw: bool = False) -> "_Report":
        """Set a value field. `physical` is in the descriptor's physical units
        (e.g. ms, 0..10000 gain, hundredths of a degree); it's mapped to the logical
        range automatically. raw=True writes the number as-is (e.g. a null value)."""
        c = self.p.vals.get((self.rtype, self.rid, page, usage))
        if c is None:
            return self   # optional field this device doesn't have
        if raw:
            logical = int(physical)
        else:
            pmin, pmax = c.PhysicalMin, c.PhysicalMax
            lmin, lmax = c.LogicalMin, c.LogicalMax
            if lmax < lmin:   # unsigned field reported with sign bit set
                lmin, lmax = 0, (1 << c.BitSize) - 1
            if pmax == pmin:
                pmin, pmax = lmin, lmax
            frac = (physical - pmin) / (pmax - pmin)
            logical = round(lmin + max(0.0, min(1.0, frac)) * (lmax - lmin))
        logical &= (1 << c.BitSize) - 1
        st = _hid.HidP_SetUsageValue(self.rtype, page, c.LinkCollection, usage, logical,
                                     self.p.pp, self.buf, len(self.buf))
        if st != OK:
            raise OSError(f"set value 0x{page:02X}/0x{usage:02X}: 0x{st & 0xFFFFFFFF:08X}")
        return self

    def buttons(self, page: int, *usages: int) -> "_Report":
        for u in usages:
            link = self.p.btns.get((self.rtype, self.rid, page, u))
            if link is None:
                continue
            arr = (wt.USHORT * 1)(u)
            n = wt.ULONG(1)
            st = _hid.HidP_SetUsages(self.rtype, page, link, arr, ctypes.byref(n),
                                     self.p.pp, self.buf, len(self.buf))
            if st != OK:
                raise OSError(f"set button 0x{page:02X}/0x{u:02X}: 0x{st & 0xFFFFFFFF:08X}")
        return self

    def send(self):
        h, n = self.p.dev.handle, len(self.buf)
        if self.rtype == H.HIDP_FEATURE:
            ok = _hid.HidD_SetFeature(h, self.buf, n)
        else:
            written = wt.DWORD()
            ok = H.kernel32.WriteFile(h, self.buf, n, ctypes.byref(written), None) \
                or _hid.HidD_SetOutputReport(h, self.buf, n)
        if not ok:
            raise OSError(f"report {self.rid} write failed, WinError {ctypes.get_last_error()}")


class EffectPlayer:
    """Plays one-shot constant-force kicks and sine shakes on one PID device."""

    def __init__(self, dev: H.PIDDevice):
        self.dev, self.pp = dev, dev._pp
        caps = H.HIDP_CAPS()
        _hid.HidP_GetCaps(self.pp, ctypes.byref(caps))
        self.out_len, self.feat_len = caps.OutputReportByteLength, caps.FeatureReportByteLength
        self.vals: dict = {}
        self.btns: dict = {}
        self._by_link: dict = {}          # (rtype, page, usage, link_usage) -> report id
        for rtype, nb, nv in ((H.HIDP_OUTPUT, caps.NumberOutputButtonCaps, caps.NumberOutputValueCaps),
                              (H.HIDP_FEATURE, caps.NumberFeatureButtonCaps, caps.NumberFeatureValueCaps)):
            if nb:
                bc = (HIDP_BUTTON_CAPS * nb)()
                n = wt.USHORT(nb)
                if _hid.HidP_GetButtonCaps(rtype, bc, ctypes.byref(n), self.pp) == OK:
                    for b in bc[:n.value]:
                        for u in range(b.UsageMin, (b.UsageMax if b.IsRange else b.UsageMin) + 1):
                            self.btns[(rtype, b.ReportID, b.UsagePage, u)] = b.LinkCollection
                            self._by_link.setdefault((rtype, b.UsagePage, u, b.LinkUsage), b.ReportID)
            if nv:
                vc = (H.HIDP_VALUE_CAPS * nv)()
                n = wt.USHORT(nv)
                if _hid.HidP_GetValueCaps(rtype, vc, ctypes.byref(n), self.pp) == OK:
                    for v in vc[:n.value]:
                        self.vals[(rtype, v.ReportID, v.UsagePage, v.Usage)] = v
                        self._by_link.setdefault((rtype, v.UsagePage, v.Usage, v.LinkUsage), v.ReportID)

        O, F = H.HIDP_OUTPUT, H.HIDP_FEATURE
        need = {
            "create": self._rid_any(F, PID, U_ET_CONSTANT),
            "load": self._rid(F, PID, U_EFFECT_BLOCK_INDEX, U_BLOCK_LOAD_REPORT),
            "set_effect": self._rid_any(O, PID, U_DURATION),
            "constant": self._rid(O, PID, U_MAGNITUDE, U_SET_CONSTANT_REPORT),
            "periodic": self._rid(O, PID, U_PERIOD, U_SET_PERIODIC_REPORT),
            "operation": self._rid_any(O, PID, U_LOOP_COUNT),
            "free": self._rid(O, PID, U_EFFECT_BLOCK_INDEX, U_BLOCK_FREE_REPORT),
        }
        missing = [k for k, v in need.items() if v is None]
        if missing:
            raise EffectsUnsupported(f"{dev.product}: PID reports missing: {', '.join(missing)}")
        self.rid = need
        self.rid["envelope"] = self._rid(O, PID, U_ATTACK_LEVEL, U_SET_ENVELOPE_REPORT)
        self.device_managed = self._read_device_managed_pool()
        if self.device_managed is False:
            raise EffectsUnsupported(f"{dev.product}: effect pool is host-managed; "
                                     "can't safely share it with the game")
        self._active: list[tuple[int, float]] = []   # (block index, free-after time)
        self.last_error: str | None = None

    def enable_actuators(self) -> bool:
        """PID Device Control: Enable Actuators only (never reset / stop-all, which would
        kill the game's effects). For devices whose motors start disabled."""
        rid = self._rid_any(H.HIDP_OUTPUT, PID, 0x97)
        if rid is None:
            return False
        try:
            _Report(self, H.HIDP_OUTPUT, rid).buttons(PID, 0x97).send()
            return True
        except OSError as e:
            self.last_error = str(e)
            return False

    def _rid(self, rtype, page, usage, link_usage):
        return self._by_link.get((rtype, page, usage, link_usage))

    def _rid_any(self, rtype, page, usage):
        for (rt, pg, u, _), rid in self._by_link.items():
            if rt == rtype and pg == page and u == usage:
                return rid
        return None

    def _read_device_managed_pool(self):
        rid = self._rid_any(H.HIDP_FEATURE, PID, U_DEVICE_MANAGED_POOL)
        if rid is None:
            return None   # unknown; assume device-managed (the common case)
        buf = (ctypes.c_ubyte * self.feat_len)(rid)
        if not _hid.HidD_GetFeature(self.dev.handle, buf, self.feat_len):
            return None
        usages = (wt.USHORT * 8)()
        n = wt.ULONG(8)
        link = self.btns.get((H.HIDP_FEATURE, rid, PID, U_DEVICE_MANAGED_POOL), 0)
        if _hid.HidP_GetUsages(H.HIDP_FEATURE, PID, link, usages, ctypes.byref(n),
                               self.pp, buf, self.feat_len) != OK:
            return None
        return U_DEVICE_MANAGED_POOL in usages[:n.value]

    # ---- slot management ----
    def _allocate(self, effect_type: int) -> int | None:
        _Report(self, H.HIDP_FEATURE, self.rid["create"]) \
            .buttons(PID, effect_type).value(GENERIC_DESKTOP, U_BYTE_COUNT, 0, raw=True).send()
        rid = self.rid["load"]
        buf = (ctypes.c_ubyte * self.feat_len)(rid)
        if not _hid.HidD_GetFeature(self.dev.handle, buf, self.feat_len):
            raise OSError(f"block load read failed, WinError {ctypes.get_last_error()}")
        usages = (wt.USHORT * 8)()
        n = wt.ULONG(8)
        link = self.btns.get((H.HIDP_FEATURE, rid, PID, U_BLOCK_LOAD_SUCCESS), 0)
        _hid.HidP_GetUsages(H.HIDP_FEATURE, PID, link, usages, ctypes.byref(n), self.pp, buf, self.feat_len)
        if U_BLOCK_LOAD_SUCCESS not in usages[:n.value]:
            return None     # pool full or error: skip this effect
        idx = wt.ULONG()
        c = self.vals[(H.HIDP_FEATURE, rid, PID, U_EFFECT_BLOCK_INDEX)]
        _hid.HidP_GetUsageValue(H.HIDP_FEATURE, PID, c.LinkCollection, U_EFFECT_BLOCK_INDEX,
                                ctypes.byref(idx), self.pp, buf, self.feat_len)
        return idx.value or None

    def _free(self, block: int):
        try:
            _Report(self, H.HIDP_OUTPUT, self.rid["free"]).value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True).send()
        except OSError:
            pass

    def housekeeping(self):
        """Free slots whose effects have finished. Call regularly."""
        now = time.monotonic()
        keep = []
        for block, t in self._active:
            if now >= t:
                self._free(block)
            else:
                keep.append((block, t))
        self._active = keep

    def close(self):
        for block, _ in self._active:
            self._free(block)
        self._active = []

    # ---- effects ----
    HOLD_MS = 600    # held effects live this long on the device unless refreshed

    def refresh(self, block: int):
        """Restart a held effect's clock (Effect Operation: Start again). Held effects are
        kept short and refreshed while needed, so if we're killed mid-effect the device
        stops it on its own within HOLD_MS instead of vibrating on."""
        try:
            _Report(self, H.HIDP_OUTPUT, self.rid["operation"]) \
                .value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True) \
                .buttons(PID, U_OP_START) \
                .value(PID, U_LOOP_COUNT, 1) \
                .send()
        except OSError as e:
            self.last_error = str(e)

    def start_hold_shake(self, direction_deg: float, strength: float, period_ms: int,
                         max_ms: int = HOLD_MS) -> int | None:
        """Sine vibration that runs until stop(block); keep it alive with refresh()."""
        strength = max(0.0, min(1.0, strength))
        try:
            self.housekeeping()
            block = self._allocate(U_ET_SINE)
            if block is None:
                return None
            _Report(self, H.HIDP_OUTPUT, self.rid["periodic"]) \
                .value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True) \
                .value(PID, U_MAGNITUDE, strength * 10000) \
                .value(PID, U_OFFSET, 0) \
                .value(PID, U_PHASE, 0) \
                .value(PID, U_PERIOD, period_ms) \
                .send()
            self._envelope(block, strength, max_ms, 0.0)
            self._start(block, U_ET_SINE, max_ms, direction_deg, auto_free=False)
            return block
        except OSError as e:
            self.last_error = str(e)
            return None

    def update_shake(self, block: int, strength: float, period_ms: int):
        """Change a running sine effect's strength/speed in place (PID allows parameter
        updates on a playing effect), so the shake follows triggers without restarting."""
        try:
            _Report(self, H.HIDP_OUTPUT, self.rid["periodic"]) \
                .value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True) \
                .value(PID, U_MAGNITUDE, max(0.0, min(1.0, strength)) * 10000) \
                .value(PID, U_OFFSET, 0) \
                .value(PID, U_PHASE, 0) \
                .value(PID, U_PERIOD, period_ms) \
                .send()
            if self.rid["envelope"] is not None:
                self._envelope(block, max(0.0, min(1.0, strength)), self.HOLD_MS, 0.0)
            return True
        except OSError as e:
            self.last_error = str(e)
            return False

    def stop(self, block: int):
        """Stop and free an effect started with start_hold_shake."""
        try:
            _Report(self, H.HIDP_OUTPUT, self.rid["operation"]) \
                .value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True) \
                .buttons(PID, U_OP_STOP) \
                .value(PID, U_LOOP_COUNT, 1) \
                .send()
        except OSError as e:
            self.last_error = str(e)
        self._free(block)

    def _start(self, block: int, effect_type: int, duration_ms: int, direction_deg: float,
               auto_free: bool = True):
        O = H.HIDP_OUTPUT
        _Report(self, O, self.rid["set_effect"]) \
            .value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True) \
            .buttons(PID, effect_type) \
            .value(PID, U_DURATION, duration_ms) \
            .value(PID, U_TRIGGER_REPEAT, 0) \
            .value(PID, U_SAMPLE_PERIOD, 0) \
            .value(PID, U_GAIN, 10000) \
            .value(PID, U_TRIGGER_BUTTON, 0xFF, raw=True) \
            .value(PID, U_START_DELAY, 0) \
            .buttons(GENERIC_DESKTOP, 0x30, 0x31) \
            .buttons(PID, U_DIRECTION_ENABLE) \
            .value(ORDINAL, 1, (direction_deg % 360) * 100) \
            .value(ORDINAL, 2, 0) \
            .send()
        _Report(self, O, self.rid["operation"]) \
            .value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True) \
            .buttons(PID, U_OP_START) \
            .value(PID, U_LOOP_COUNT, 1) \
            .send()
        if auto_free:
            self._active.append((block, time.monotonic() + duration_ms / 1000 + 0.15))

    def _envelope(self, block: int, level: float, duration_ms: int, fade_frac: float,
                  attack_ms: int = 0, attack_frac: float = 1.0):
        """attack_ms > 0 ramps in from attack_frac * level (a softer, less percussive onset)."""
        if self.rid["envelope"] is None:
            return
        _Report(self, H.HIDP_OUTPUT, self.rid["envelope"]) \
            .value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True) \
            .value(PID, U_ATTACK_LEVEL, (level * attack_frac if attack_ms else level) * 10000) \
            .value(PID, U_ATTACK_TIME, attack_ms) \
            .value(PID, U_FADE_LEVEL, 0) \
            .value(PID, U_FADE_TIME, int(duration_ms * fade_frac)) \
            .send()

    def kick(self, direction_deg: float, strength: float, duration_ms: int, fade: float = 0.5,
             attack_ms: int = 0) -> bool:
        """Constant-force push. direction_deg is the HID/DirectInput polar direction.
        attack_ms > 0 eases in from 30% instead of slamming (used for energy hits)."""
        strength = max(0.0, min(1.0, strength))
        try:
            self.housekeeping()
            block = self._allocate(U_ET_CONSTANT)
            if block is None:
                return False
            _Report(self, H.HIDP_OUTPUT, self.rid["constant"]) \
                .value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True) \
                .value(PID, U_MAGNITUDE, strength * 10000) \
                .send()
            self._envelope(block, strength, duration_ms, fade, attack_ms, 0.3)
            self._start(block, U_ET_CONSTANT, duration_ms, direction_deg)
            return True
        except OSError as e:
            self.last_error = str(e)
            return False

    def shake(self, direction_deg: float, strength: float, period_ms: int, duration_ms: int,
              fade: float = 0.6) -> bool:
        """Sine vibration along direction_deg."""
        strength = max(0.0, min(1.0, strength))
        try:
            self.housekeeping()
            block = self._allocate(U_ET_SINE)
            if block is None:
                return False
            _Report(self, H.HIDP_OUTPUT, self.rid["periodic"]) \
                .value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True) \
                .value(PID, U_MAGNITUDE, strength * 10000) \
                .value(PID, U_OFFSET, 0) \
                .value(PID, U_PHASE, 0) \
                .value(PID, U_PERIOD, period_ms) \
                .send()
            self._envelope(block, strength, duration_ms, fade)
            self._start(block, U_ET_SINE, duration_ms, direction_deg)
            return True
        except OSError as e:
            self.last_error = str(e)
            return False


# --------------------------------------------------------------------------
# Telemetry -> effects
# --------------------------------------------------------------------------
import math  # noqa: E402

FACE_NAMES = {1: ["bubble"], 2: ["front", "back"], 4: ["front", "back", "left", "right"],
              6: ["front", "back", "left", "right", "top", "bottom"]}


def _lerp(a, b, t):
    return a + (b - a) * t


class ButtonWatcher(threading.Thread):
    """Reads a device's input reports on its own handle and tracks which buttons are held.
    A separate handle keeps blocking reads from stalling our output writes; reading input
    doesn't interfere with the game, which gets its own copy of every report."""

    def __init__(self, dev: H.PIDDevice):
        super().__init__(daemon=True, name="buttons")
        self.path = dev.path
        self.pressed: frozenset = frozenset()
        self._halt = False
        self.h = H.kernel32.CreateFileW(dev.path, H.GENERIC_READ,
                                        H.FILE_SHARE_READ | H.FILE_SHARE_WRITE, None,
                                        H.OPEN_EXISTING, 0, None)
        if self.h in (None, H.INVALID_HANDLE_VALUE):
            raise OSError(f"can't open for input, WinError {ctypes.get_last_error()}")
        self.pp = ctypes.c_void_p()
        _hid.HidD_GetPreparsedData(self.h, ctypes.byref(self.pp))
        caps = H.HIDP_CAPS()
        _hid.HidP_GetCaps(self.pp, ctypes.byref(caps))
        self.n = caps.InputReportByteLength

    def run(self):
        buf = (ctypes.c_ubyte * self.n)()
        while not self._halt:
            got = wt.DWORD()
            if not H.kernel32.ReadFile(self.h, buf, self.n, ctypes.byref(got), None):
                break   # device gone or handle closed
            us = (wt.USHORT * 64)()
            cnt = wt.ULONG(64)
            if _hid.HidP_GetUsages(0, 0x09, 0, us, ctypes.byref(cnt), self.pp, buf, self.n) == OK:
                self.pressed = frozenset(us[:cnt.value])

    def stop(self):
        self._halt = True
        H.kernel32.CancelIoEx(self.h, None)
        H.kernel32.CloseHandle(self.h)
        if self.pp:
            _hid.HidD_FreePreparsedData(self.pp)
            self.pp = None


class EffectEngine:
    """Turns telemetry changes into kicks/shakes on every effect-capable device.

    Directions here are "where the stick gets pushed": 0 = forward (away from you),
    90 = right, 180 = back (toward you), 270 = left. They're converted to the
    device's polar convention with effect_direction_offset_deg / flips.
    """

    def __init__(self, cfg: dict, log=print):
        self.cfg, self.log = cfg, log
        self.players: dict[str, EffectPlayer] = {}
        self.unsupported: set[str] = set()
        self._reset_baselines()
        self.next_fire = 0.0
        self.next_shield = 0.0
        self.pending: list[tuple[float, str, tuple]] = []   # scheduled (time, method, args)
        self.last_event = ""
        self._test_face = 0
        self.watchers: dict[str, ButtonWatcher] = {}
        self._fire_blocks: dict[str, int] = {}   # player path -> running hold-shake block
        self._fire_restart = 0.0
        self._test_fire_until = 0.0
        # Effects ride on top of the device gain, which the G-force curve may hold very
        # low. While an effect plays we raise the gain to at least its strength.
        self.apply_gain = None                    # callback(gain) to write it immediately
        self._floor, self._floor_until = 0.0, 0.0
        from haptics_out import HapticBus
        self.bus = HapticBus()                    # live levels for external haptics
        self._holds: dict[str, dict[str, int]] = {}   # generic held shakes by name
        # Set from gamepad.LastUsed: while a gamepad is the controller in use the sticks
        # get no effects, and the pad's own fire buttons count.
        self.sticks_active = True
        self.pad_buttons = frozenset               # callable -> the pad's pressed buttons
        self._hold_refresh: dict[str, float] = {}

    def gain_floor(self) -> float:
        return self._floor if time.monotonic() < self._floor_until else 0.0

    def _reset_baselines(self):
        self.vehicle = None
        self.prev_faces: tuple = ()
        self.max_faces: list[float] = []
        self.prev_level = None
        self.max_level = 0.0
        self.prev_health = None
        self.max_health = 0.0
        self.prev_hit_light = 0
        self.seq = -1
        self.missile_mode = False      # new ship / left the seat: back to guns

    # ---- devices ----
    def sync(self, devices):
        paths = {d.path for d in devices}
        for p in list(self.players):
            if p not in paths:
                del self.players[p]
        for p in list(self.watchers):
            if p not in paths:
                self.watchers.pop(p).stop()
        for d in devices:
            if d.path not in self.watchers:
                try:
                    w = ButtonWatcher(d)
                    w.start()
                    self.watchers[d.path] = w
                except OSError as e:
                    self.log(f"can't read buttons on {d.product}: {e}")
            if d.path in self.players or d.path in self.unsupported:
                continue
            try:
                self.players[d.path] = EffectPlayer(d)
                if self.cfg.get("effects_enable_actuators"):
                    self.players[d.path].enable_actuators()
            except EffectsUnsupported as e:
                self.unsupported.add(d.path)
                self.log(f"effects unavailable: {e}")
            except OSError as e:
                self.unsupported.add(d.path)
                self.log(f"effects unavailable on {d.product}: {e}")

    def forget(self, devices):
        """Free our slots before the device handles get closed."""
        for d in devices:
            p = self.players.pop(d.path, None)
            if p:
                for blocks in (self._fire_blocks, *self._holds.values()):
                    blk = blocks.pop(d.path, None)
                    if blk:
                        p.stop(blk)
                p.close()
            w = self.watchers.pop(d.path, None)
            if w:
                w.stop()
        self.unsupported -= {d.path for d in devices}

    def close(self):
        self._stop_fire()
        self._stop_hit()
        for p in self.players.values():
            p.close()
        self.players.clear()
        for w in self.watchers.values():
            w.stop()
        self.watchers.clear()

    # ---- output helpers ----
    def _dir(self, push_deg: float) -> float:
        c = self.cfg
        d = push_deg % 360
        if c["effect_flip_x"]:
            d = (360 - d) % 360
        if c["effect_flip_y"]:
            d = (180 - d) % 360
        return (d + c["effect_direction_offset_deg"]) % 360

    def _boost(self, g: float, ms: float):
        """Hold the device gain at >= g for the next ms (applied immediately)."""
        g = min(1.0, g)
        now = time.monotonic()
        if now >= self._floor_until:
            self._floor = 0.0
        self._floor = max(self._floor, g)
        self._floor_until = max(self._floor_until, now + ms / 1000 + 0.05)
        if g > self._gain + 0.01:
            self._gain = g
            if self.apply_gain:
                self.apply_gain(g)

    def _strength(self, s: float, ms: float) -> float:
        """Effect magnitude to send so the felt strength is s, given the device gain."""
        s = max(0.0, min(1.0, s))
        if self.cfg["effects_boost_gain"]:
            self._boost(s, ms)
        if self.cfg["effects_ignore_gforce_gain"] and self._gain > 0.01:
            s /= self._gain   # the device gain scales our effects too; undo that
        return max(0.0, min(1.0, s))

    def _kick(self, push_deg, strength, ms, fade=0.5, attack_ms=0):
        if not self.sticks_active:
            return
        mag = self._strength(strength, ms)
        for p in self.players.values():
            p.kick(self._dir(push_deg), mag, int(ms), fade, attack_ms)

    def _shake(self, push_deg, strength, period_ms, ms):
        if not self.sticks_active:
            return
        mag = self._strength(strength, ms)
        for p in self.players.values():
            p.shake(self._dir(push_deg), mag, int(period_ms), int(ms))

    # ---- main update ----
    _gain = 1.0

    def update(self, snap: dict, device_gain: float):
        self._gain = max(device_gain, self.gain_floor())
        now = time.monotonic()
        for p in self.players.values():
            p.housekeeping()
        due = [x for x in self.pending if x[0] <= now]
        if due:
            self.pending = [x for x in self.pending if x[0] > now]
            for _, meth, args in due:
                getattr(self, meth)(*args)
        # No early exit without FFB sticks: effects still drive external haptics outputs
        # (SimHub, Arduino); with no players the stick writes are simply no-ops.

        c = self.cfg
        self._publish_raw(snap)
        self._stick_shaker(snap)
        self._update_missile_mode(snap)
        self._crash_and_explosion(snap, now)
        if self.missile_mode:
            self._stop_fire()
            self._missile_launches(now)
        elif not snap.get("ffb_live"):
            # 4.10.x has no gunfire telemetry: shake while a fire button is held. Runs even
            # outside a ship so the GUI Test button and trigger always work.
            self._gunfire_trigger(now, snap)
        if not snap.get("in_vehicle"):
            self._stop_hit()
            self._reset_baselines()
            return
        if snap.get("vehicle") != self.vehicle:
            self._reset_baselines()
            self.vehicle = snap.get("vehicle")

        if snap.get("ffb_live"):
            self._stop_fire()
            self._gunfire_channel(snap, now)   # 5.0+: the game's own gunfire channel

        # Shields / hull only change when a new damage frame arrives.
        self._hit_light_shake(snap)

        if snap.get("damage_seq") == self.seq:
            return
        self.seq = snap.get("damage_seq")
        self._damage(snap, now)

    @staticmethod
    def _gun_weight(name: str, cfg) -> float:
        """Size multiplier relative to S8, the heaviest common gun: (size/8) ** exponent.
        With 1.5: S1 0.04, S3 0.23, S4 0.35, S5 0.49, S8 1.0, S10 (Idris railgun) 1.4."""
        import re
        m = re.search(r"_S(\d+)", name or "")
        size = int(m.group(1)) if m else 4
        return (size / 8) ** cfg["gunfire_size_exponent"]

    def _fire_guns(self, snap, now) -> tuple[float, float]:
        """(number of guns firing, their average size weight). (0, 0) = not firing.

        fire_groups maps a stick (substring of its device path) + buttons to a gun count,
        e.g. left stick = 2 guns, right stick = "all". The game doesn't say which guns are
        in which group, so a partial group uses the loadout's average gun size."""
        c = self.cfg
        guns = [w for w in (snap.get("weapons") or ()) if w[1] and w[3]]   # powered, in preset
        weights = [self._gun_weight(w[0], c) for w in guns]
        n_all = len(weights) or 4                  # no loadout info: assume 4 medium guns
        avg = (sum(weights) / len(weights)) if weights else self._gun_weight("_S4_", c)
        if now < self._test_fire_until:
            return float(n_all), avg
        if self._pad_fire():
            return float(n_all), avg
        groups = c["fire_groups"] or [{"device": "", "buttons": c["fire_buttons"], "weapons": "all"}]
        count = 0.0
        for path, w in self.watchers.items():
            for g in groups:
                if g.get("device", "").lower() not in path.lower():
                    continue
                if not set(g.get("buttons", c["fire_buttons"])) & w.pressed:
                    continue
                n = g.get("weapons", "all")
                count += n_all if n == "all" else min(int(n), n_all)
        count = min(count, n_all)                  # both triggers can't exceed the loadout
        return (count, avg) if count else (0.0, 0.0)

    def _pad_fire(self) -> bool:
        return bool(set(self.cfg.get("gamepad_fire_buttons", ())) & self.pad_buttons())

    def _fire_strength(self, count: float, avg_w: float) -> float:
        """Gun size matters a lot, gun count a little (tuned: 2 guns 17%, 4 guns 19% on a
        2xS5 + 2xS4 loadout). Size factor = avg_w ** size_curve, where avg_w is 1.0 for S8,
        so an S1 loadout is far lighter; count factor = (count / full_count) ** count_curve."""
        c = self.cfg
        size_f = avg_w ** c["gunfire_size_curve"]
        count_f = (count / c["gunfire_full_count"]) ** c["gunfire_count_curve"]
        return min(1.0, c["gunfire_intensity"] * size_f * count_f)

    def _gunfire_trigger(self, now, snap=None):
        """While fire buttons are held, shake every stick forward/back, sized to the guns
        being fired. Starts on press, follows trigger changes live, stops on release."""
        c = self.cfg
        count, avg_w = self._fire_guns(snap or {}, now) if c["gunfire_enabled"] else (0.0, 0.0)
        if count <= 0:
            self.bus.hold("gunfire", 0.0)
            if self._fire_blocks:
                self._stop_fire()
            return
        s = self._fire_strength(count, avg_w)
        self.bus.hold("gunfire", s)
        if not self.sticks_active:
            if self._fire_blocks:
                self._stop_fire()
            return
        period = int(c["gunfire_shake_period_ms"])
        if self._fire_blocks:
            if abs(s - self._fire_s) > 0.01:          # trigger set changed: adjust in place
                mag = self._strength(s, 150)
                for path, blk in self._fire_blocks.items():
                    p = self.players.get(path)
                    if p:
                        p.update_shake(blk, mag, period)
                self._fire_s = s
            elif c["effects_boost_gain"]:
                self._boost(s, 150)                    # keep the gain up while still firing
            if now >= self._fire_restart:              # keep the short-lived effect alive
                for path, blk in self._fire_blocks.items():
                    p = self.players.get(path)
                    if p:
                        p.refresh(blk)
                self._fire_restart = now + self.cfg["hold_refresh_s"]
            return
        mag = self._strength(s, 150)
        for path, p in self.players.items():
            blk = p.start_hold_shake(self._dir(0), mag, period)
            if blk:
                self._fire_blocks[path] = blk
        self._fire_s = s
        self._fire_restart = now + self.cfg["hold_refresh_s"]
        self.last_event = f"firing: shake {s:.0%} ({count:g} guns)"

    # ---- hits via the HIT warning light ----
    def _hit_light_shake(self, snap):
        """4.10.x sends no shield or hull values, only the HUD's HIT light. It comes on at an
        impact and latches about 1.0-1.4 s; under sustained fire it stays lit throughout.
        - light comes on            -> one jerk (assumed hit_light_size)
        - lit longer than sustained_hit_s -> constant hits: shake until it clears
        Only used when the game doesn't send shield/hull values; 5.0+ gets one jerk per real
        impact sized to the drop."""
        c = self.cfg
        now = time.monotonic()
        level = snap.get("hit_light") or 0
        has_values = snap.get("health") is not None or bool(snap.get("shield_faces")) \
            or snap.get("shield_level") is not None
        prev = getattr(self, "_hit_light_prev", 0)
        self._hit_light_prev = level
        lit = level >= 3 and not has_values and c["hull_hit_enabled"] and snap.get("in_vehicle")
        if lit:
            self._last_hit_t = now
        if lit and prev < 3:
            self._hit_on_since = now
            self._impact(c["hit_light_size"], c["hull_hit_intensity"])
            self.last_event = "hit"
        sustained = lit and now - getattr(self, "_hit_on_since", now) >= c["sustained_hit_s"]
        self.bus.hold("hits_sustained", c["hull_hit_intensity"] * c["sustained_hit_strength"]
                      if sustained else 0.0)
        self._hold("hits", sustained, c["hull_hit_intensity"] * c["sustained_hit_strength"],
                   c["hit_shake_period_ms"], 45, "taking sustained hits")

    def _crash_and_explosion(self, snap, now):
        """No crash/explosion telemetry on 4.10.x, so two heuristics (unconfirmed until we
        record one):
        - crash: the G meter going past the ship's own G limit (gmax), which normal flight
          can't do; shake sized by how far past.
        - explosion: the ship's data stopping abruptly while flying, shortly after hits.
        Both play a short shake (crash_shake_ms)."""
        c = self.cfg
        if not c["crash_enabled"]:
            return
        g, gmax = snap.get("g"), snap.get("gmax")
        if g is not None and gmax and abs(g) > gmax * c["crash_g_over_limit"]:
            # Confirmed on 4.10.3: a 425 m/s impact read 1289 G against a 22.9 G limit.
            # Log scale: just over the limit (a scrape) is light, 10x the limit is full.
            n = min(1.0, max(0.0, math.log(abs(g) / gmax) / math.log(10)))
            self._burst("crash", c["crash_intensity"] * _lerp(0.3, 1.0, n), now)
        # Death: the pilot's health drops to 0 (confirmed right after the crash above).
        hp = snap.get("actor_health")
        prev_hp = getattr(self, "_prev_actor_hp", None)
        self._prev_actor_hp = hp
        if hp is not None and prev_hp is not None and prev_hp > 0 and hp <= 0:
            self._burst("explosion", c["crash_intensity"], now)
        if g is not None:
            self._last_flying = (now, abs(g) > 0.05)
        lf = getattr(self, "_last_flying", None)
        if (snap.get("g") is None and lf and lf[1] and now - lf[0] < 0.5
                and now - getattr(self, "_last_hit_t", -99) < 3.0):
            self._last_flying = None
            self._burst("explosion", c["crash_intensity"], now)

    def _burst(self, kind, s, now):
        if now < getattr(self, "_burst_until", 0.0):
            return
        self._burst_until = now + self.cfg["crash_shake_ms"] / 1000
        self._shake(45, s, 35, self.cfg["crash_shake_ms"])
        self.bus.pulse("crash", s, self.cfg["crash_shake_ms"])
        self.last_event = f"{kind}!"

    def _hold(self, key, active, s, period_ms, direction, label):
        """Generic held shake: start when active, follow strength, refresh, stop when not."""
        active = active and self.sticks_active
        blocks = self._holds.setdefault(key, {})
        now = time.monotonic()
        if not active:
            if blocks:
                for path, blk in blocks.items():
                    p = self.players.get(path)
                    if p:
                        p.stop(blk)
                blocks.clear()
            return
        if blocks:
            if self.cfg["effects_boost_gain"]:
                self._boost(s, 150)
            if now >= self._hold_refresh.get(key, 0.0):
                for path, blk in blocks.items():
                    p = self.players.get(path)
                    if p:
                        p.refresh(blk)
                self._hold_refresh[key] = now + self.cfg["hold_refresh_s"]
            return
        mag = self._strength(s, 150)
        for path, p in self.players.items():
            blk = p.start_hold_shake(self._dir(direction), mag, int(period_ms))
            if blk:
                blocks[path] = blk
        self._hold_refresh[key] = now + self.cfg["hold_refresh_s"]
        self.last_event = label

    def _publish_raw(self, snap):
        """Raw values for external haptics (G, and the game's own per-axis FFB request)."""
        g, gmax = snap.get("g"), snap.get("gmax")
        raw = {"g": round(g, 3) if g is not None else 0.0, "g_max": gmax or 0.0}
        lim = self.cfg["g_high"] if not (self.cfg.get("g_high_from_ship") and gmax) else gmax
        self.bus.hold("gforce", min(1.0, abs(g or 0.0) / lim) if lim else 0.0)
        for kind, axes in (snap.get("ffb_axes") or {}).items():
            for ax, (res, damp) in axes.items():
                raw[f"ffb_{kind}_{ax}_resistance"] = round(res, 4)
                raw[f"ffb_{kind}_{ax}_damping"] = round(damp, 4)
        self.bus.set_raw(**raw)

    def _stick_shaker(self, snap):
        """The game's own stick-shaker channel (5.0+ ForceFeedbackFrame.stick_shaker, e.g.
        stall/overspeed warnings): a fast held shake while it's above the threshold."""
        c = self.cfg
        v = snap.get("stick_shaker") or 0.0
        active = (c["stick_shaker_enabled"] and bool(snap.get("ffb_live"))
                  and v > c["stick_shaker_threshold"])
        s = c["stick_shaker_intensity"] * min(1.0, v)
        self.bus.hold("stick_shaker", s if active else 0.0)
        self._hold("stick_shaker", active, s, c["stick_shaker_period_ms"], 0, "stick shaker")

    def _stop_hit(self):
        for key in list(self._holds):
            self._hold(key, False, 0, 0, 0, "")

    # ---- missiles ----
    def _update_missile_mode(self, snap):
        """5.0+ reports the operator mode. 4.10.x doesn't, so we follow the key that toggles
        missile mode (default middle mouse) and reset to guns on every ship change."""
        mode = snap.get("operator_mode")
        if mode is not None:
            from sc_telemetry import OPERATOR_MODE_MISSILE
            self.missile_mode = mode == OPERATOR_MODE_MISSILE
            return
        vk = self.cfg["missile_mode_key"]
        if not vk:
            return
        state = ctypes.windll.user32.GetAsyncKeyState(int(vk))
        down = bool(state & 0x8000)
        if down and not getattr(self, "_mode_key_down", False):
            self.missile_mode = not self.missile_mode
            self.last_event = "missile mode" if self.missile_mode else "gun mode"
        self._mode_key_down = down

    def _missile_launches(self, now):
        """In missile mode each fire-button press (debounced, the trigger can bounce) is a
        launch."""
        buttons = set(self.cfg["fire_buttons"])
        prev = getattr(self, "_prev_pressed", {})
        last = getattr(self, "_last_launch", {})
        fire = {path: bool(buttons & w.pressed) for path, w in self.watchers.items()}
        fire["gamepad"] = self._pad_fire()
        for path, held in fire.items():
            if held and not prev.get(path) and now - last.get(path, 0.0) > 0.2:
                last[path] = now
                self.launch_missile()
            prev[path] = held
        self._prev_pressed, self._last_launch = prev, last

    def launch_missile(self, size: float | None = None):
        """One kick back toward you that tapers to nothing over missile_kick_ms, like the
        missile pulling away. Strength grows with size: (size / 9) ** 0.6, so S1 0.27,
        S3 0.52, S5 0.70 and S9 torpedoes 1.0."""
        c = self.cfg
        if not c["missile_enabled"]:
            return
        size = c["missile_size"] if size is None else size
        s = c["missile_intensity"] * min(1.0, (size / 9) ** 0.6)
        self._kick(180, s, c["missile_kick_ms"], fade=1.0)
        self.bus.pulse("missile", s, c["missile_kick_ms"])
        self.last_event = f"missile launch (S{size:g}): kick {s:.0%}"

    def _stop_fire(self):
        for path, blk in list(self._fire_blocks.items()):
            p = self.players.get(path)
            if p:
                p.stop(blk)
        self._fire_blocks.clear()

    def _gunfire_channel(self, snap, now):
        """Recoil tracks the game's gunfire channel, evaluated once per telemetry update:
        - every rising edge (value jumps up) is a shot -> one kick back toward you, so slow
          cannons kick slowly and repeaters kick fast;
        - if the value just sits high while firing (no edges for a moment), fall back to
          one kick per update while it stays above the threshold.
        Nothing runs on a timer: kicks stop the update after firing stops."""
        c = self.cfg
        seq = snap.get("ffb_seq")
        if seq == getattr(self, "_ffb_seq", None):
            return
        self._ffb_seq = seq
        v = snap.get("gunfire") or 0.0
        prev = getattr(self, "_gf_prev", 0.0)
        self._gf_prev = v
        thr = c["gunfire_threshold"]
        if v <= thr:
            self._gf_active_since = None
            return
        if getattr(self, "_gf_active_since", None) is None:
            self._gf_active_since = now
        rising = prev <= thr or (v - prev) > c["gunfire_edge_delta"]
        if rising:
            self._gf_last_edge = now
        plateau = (now - getattr(self, "_gf_last_edge", 0.0) > 0.12
                   and now - self._gf_active_since > 0.12)
        if c["gunfire_enabled"] and (rising or plateau):
            s = c["gunfire_intensity"] * _lerp(0.4, 1.0, min(1.0, v))
            self._kick(180, s, c["gunfire_pulse_ms"], fade=0.7)
            self.bus.pulse("gunfire", s, c["gunfire_pulse_ms"] * 2)
            self.last_event = f"gunfire recoil ({'shot' if rising else 'sustained'}, {v:.2f})"

    # ---- damage (needs shield/hull values: 5.0+) ----
    def _measure_shields(self, snap):
        """Per-face (or whole-bubble) drops since the last update, as (face index, fraction
        of that face's max). Index -1 = total shield level only."""
        c = self.cfg
        faces = tuple(snap.get("shield_faces") or ())
        level = snap.get("shield_level")
        hits = []
        if faces and len(faces) == len(self.prev_faces):
            if len(self.max_faces) != len(faces):
                self.max_faces = list(faces)
            for i, (a, b) in enumerate(zip(self.prev_faces, faces)):
                self.max_faces[i] = max(self.max_faces[i], a, b)
                if self.max_faces[i] > 0 and a - b > 0:
                    frac = (a - b) / self.max_faces[i]
                    if frac >= c["shield_min_drop"]:
                        hits.append((i, frac))
        elif not faces and level is not None and self.prev_level is not None:
            self.max_level = max(self.max_level, level, self.prev_level)
            if self.max_level > 0 and self.prev_level - level > 0:
                frac = (self.prev_level - level) / self.max_level
                if frac >= c["shield_min_drop"]:
                    hits.append((-1, frac))
        self.prev_faces, self.prev_level = faces, level
        if faces:
            self.max_faces = [max(m, f) for m, f in zip(self.max_faces or faces, faces)]
        if level is not None:
            self.max_level = max(self.max_level, level)
        return hits, faces, level

    def _measure_hull(self, snap):
        """Hull drop since the last update as a fraction of max hull, or None."""
        c = self.cfg
        h = snap.get("health")
        frac = None
        if h is not None:
            if self.prev_health is not None:
                self.max_health = max(self.max_health, self.prev_health, h)
                if self.max_health > 0 and self.prev_health - h > 0:
                    f = (self.prev_health - h) / self.max_health
                    if f >= c["hull_min_drop"]:
                        frac = f
            self.prev_health = h
        return frac

    def _shields_up(self, faces, level) -> bool | None:
        """True if the shields can still stop energy fire, False if depleted, None if unknown.
        Multi-face ships: any face at ~0 is an open side, so count that as down."""
        c = self.cfg
        if faces and len(self.max_faces) == len(faces):
            return all(m <= 0 or f > c["shield_down_frac"] * m for f, m in zip(faces, self.max_faces))
        if level is not None and self.max_level > 0:
            return level > c["shield_down_frac"] * self.max_level
        return None

    def _damage(self, snap, now):
        """Classify each update's damage and play one jerk for it:
        - hull drops while shields are up            -> ballistic (projectiles penetrate)
        - shields drop, hull doesn't                 -> energy (absorbed by the shield)
        - hull drops with shields depleted           -> whichever type was hitting just before
        Relative strength (B = a ballistic hit with shields up, sized by the drop):
          energy, shields up     ~1/3 B, mushy: slow onset, long fade
          energy, shields down   slightly harder than B, between mushy and sharp
          ballistic, shields up  B, sharp
          ballistic, shields down 12-15% harder than B (more for bigger hits)"""
        c = self.cfg
        self.prev_hit_light = snap.get("hit_light") or 0
        hits, faces, level = self._measure_shields(snap)
        hull = self._measure_hull(snap)
        if (hull is None and not hits) or now < self.next_shield:
            return
        up = self._shields_up(faces, level)
        recent = getattr(self, "_recent_kind", (None, -99.0))
        if hull is not None:
            if up is None or up:
                kind, shielded = "ballistic", up is not None
            else:
                kind = recent[0] if recent[0] and now - recent[1] < 3.0 else "ballistic"
                shielded = False
            n = min(1.0, hull / c["hull_full_scale_drop"])
            enabled = c["hull_hit_enabled"]
        else:
            kind, shielded = "energy", True
            n = min(1.0, sum(f for _, f in hits) / c["shield_full_scale_drop"])
            enabled = c["shield_hit_enabled"]
        if shielded:
            self._recent_kind = (kind, now)
        if not enabled:
            return

        base = c["hull_hit_intensity"] * n ** 0.7
        if kind == "ballistic":
            mult = 1.0 if shielded else _lerp(c["ballistic_unshielded_mult_min"],
                                              c["ballistic_unshielded_mult_max"], n)
        else:
            mult = c["energy_shielded_mult"] if shielded else c["energy_unshielded_mult"]
        s = base * mult

        # Direction: away from the shield face(s) that took it, else alternate diagonally.
        push = None
        pushes = c["shield_face_push_deg"].get(str(len(faces)))
        if hits and pushes and len(pushes) == len(faces):
            x = y = 0.0
            for i, f in hits:
                if i >= 0:
                    a = math.radians(pushes[i])
                    x += math.sin(a) * f
                    y += math.cos(a) * f
            if math.hypot(x, y) > 1e-6:
                push = math.degrees(math.atan2(x, y)) % 360
        if push is None:
            self._impact_flip = not getattr(self, "_impact_flip", False)
            push = (45 if self._impact_flip else 225) + (now * 997) % 40 - 20

        # Ballistic hits crack, energy absorbed by the shield is mushy, and energy on bare
        # hull lands in between.
        sharp = 1.0 if kind == "ballistic" else 0.0 if shielded else 0.5
        self._hit_kick(push, s, n, sharp)
        self.bus.pulse(f"hit_{kind}", s, self._hit_pulse_ms(n, sharp))
        names = FACE_NAMES.get(len(faces), [])
        where = ", ".join(names[i] if 0 <= i < len(names) else "shield" for i, _ in hits)
        self.last_event = (f"{kind} hit, shields {'up' if shielded else 'down'}"
                           f"{' (' + where + ')' if where else ''}: {s:.0%}")
        self.next_shield = now + 0.06

    @staticmethod
    def _hit_pulse_ms(n: float, sharp: float) -> float:
        return _lerp(_lerp(160, 320, n), _lerp(80, 200, n), sharp)

    def _hit_kick(self, push, s: float, n: float, sharp: float):
        """One hit on the sticks and the bus. sharp 1 = an instant, short crack; 0 = a slow
        swell that fades out. n = the hit's size, 0..1."""
        soft = 1.0 - sharp
        self._kick(push, s, _lerp(_lerp(35, 90, n), _lerp(90, 180, n), soft),
                   fade=_lerp(0.6, 0.85, soft), attack_ms=int(_lerp(0, _lerp(30, 55, n), soft)))
        self.bus.set_raw(hit_sharpness=sharp)
        self.bus.pulse("hit", s, self._hit_pulse_ms(n, sharp))

    def _impact(self, n: float, intensity: float):
        """A single impact: one sharp jerk, sized to the hit (n = 0..1 of a full-scale hit).
        Direction alternates between hits since a bubble/hull hit has no known side.
        Strength follows n ** 0.7, so small-gun hits stay small and only a much larger
        drop reaches full intensity."""
        s = intensity * n ** 0.7
        self._impact_flip = not getattr(self, "_impact_flip", False)
        jitter = (time.monotonic() * 997) % 40 - 20          # vary the angle a little
        push = (45 if self._impact_flip else 225) + jitter    # diagonal: both axes move
        self._hit_kick(push, s, n, 1.0)

    # ---- GUI test buttons ----
    def test(self, name: str):
        c = self.cfg
        now = time.monotonic()
        if name == "gunfire":
            self._test_fire_until = now + 1.5
            self.last_event = "test: firing shake for 1.5 s (sticks shake forward/back)"
        elif name == "shield":
            faces = ["front", "right", "back", "left"]
            pushes = [180, 270, 0, 90]
            i = self._test_face % 4
            self._test_face += 1
            self._hit_kick(pushes[i], c["shield_hit_intensity"] * 0.8, 0.5, 0.0)
            arrow = {0: "forward", 90: "right", 180: "back toward you", 270: "left"}[pushes[i]]
            self.last_event = f"test: hit on {faces[i]} shield -> stick pushed {arrow}"
        elif name == "missile":
            self.launch_missile()
        elif name == "crash":
            self._burst_until = 0.0
            self._burst("test: crash", c["crash_intensity"], now)
        elif name == "hull":
            # A burst of small hits, a pause, then one big hit.
            for k, size in enumerate([0.2, 0.25, 0.2, 0.3, 0.2, 0.25]):
                self.pending.append((now + k * 0.06, "_impact", (size, c["hull_hit_intensity"])))
            self.pending.append((now + 0.9, "_impact", (1.0, c["hull_hit_intensity"])))
            self.last_event = "test: hull hits (burst of small hits, then one big hit)"


if __name__ == "__main__":
    # Hardware test: hold the stick loosely. Kicks in four directions, then a shake.
    import sys
    devs = H.find_pid_devices()
    for d in devs:
        try:
            p = EffectPlayer(d)
        except EffectsUnsupported as e:
            print("unsupported:", e)
            continue
        print(d, "device-managed pool:", p.device_managed, "reports:", p.rid)
        if "--play" in sys.argv:
            for ang in (0, 90, 180, 270):
                print(f"  kick direction {ang} deg:", p.kick(ang, 0.6, 150) or p.last_error)
                time.sleep(0.6)
            print("  shake:", p.shake(90, 0.6, 40, 500) or p.last_error)
            time.sleep(0.8)
        p.housekeeping()
        time.sleep(0.2)
        p.close()
    for d in devs:
        d.close()
