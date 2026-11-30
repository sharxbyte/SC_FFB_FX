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
    def _start(self, block: int, effect_type: int, duration_ms: int, direction_deg: float):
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
        self._active.append((block, time.monotonic() + duration_ms / 1000 + 0.15))

    def _envelope(self, block: int, level: float, duration_ms: int, fade_frac: float):
        if self.rid["envelope"] is None:
            return
        _Report(self, H.HIDP_OUTPUT, self.rid["envelope"]) \
            .value(PID, U_EFFECT_BLOCK_INDEX, block, raw=True) \
            .value(PID, U_ATTACK_LEVEL, level * 10000) \
            .value(PID, U_ATTACK_TIME, 0) \
            .value(PID, U_FADE_LEVEL, 0) \
            .value(PID, U_FADE_TIME, int(duration_ms * fade_frac)) \
            .send()

    def kick(self, direction_deg: float, strength: float, duration_ms: int, fade: float = 0.5) -> bool:
        """Constant-force push. direction_deg is the HID/DirectInput polar direction."""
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
            self._envelope(block, strength, duration_ms, fade)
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

    # ---- devices ----
    def sync(self, devices):
        paths = {d.path for d in devices}
        for p in list(self.players):
            if p not in paths:
                del self.players[p]
        for d in devices:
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
                p.close()
        self.unsupported -= {d.path for d in devices}

    def close(self):
        for p in self.players.values():
            p.close()
        self.players.clear()

    # ---- output helpers ----
    def _dir(self, push_deg: float) -> float:
        c = self.cfg
        d = push_deg % 360
        if c["effect_flip_x"]:
            d = (360 - d) % 360
        if c["effect_flip_y"]:
            d = (180 - d) % 360
        return (d + c["effect_direction_offset_deg"]) % 360

    def _strength(self, s: float, device_gain: float) -> float:
        if self.cfg["effects_ignore_gforce_gain"] and device_gain > 0.05:
            s /= device_gain   # the device gain scales our effects too; undo that
        return max(0.0, min(1.0, s))

    def _kick(self, push_deg, strength, ms, fade=0.5):
        for p in self.players.values():
            p.kick(self._dir(push_deg), self._strength(strength, self._gain), int(ms), fade)

    def _shake(self, push_deg, strength, period_ms, ms):
        for p in self.players.values():
            p.shake(self._dir(push_deg), self._strength(strength, self._gain), int(period_ms), int(ms))

    # ---- main update ----
    _gain = 1.0

    def update(self, snap: dict, device_gain: float):
        self._gain = device_gain
        now = time.monotonic()
        for p in self.players.values():
            p.housekeeping()
        due = [x for x in self.pending if x[0] <= now]
        if due:
            self.pending = [x for x in self.pending if x[0] > now]
            for _, meth, args in due:
                getattr(self, meth)(*args)
        if not self.players:
            return

        c = self.cfg
        if not snap.get("in_vehicle"):
            self._reset_baselines()
            return
        if snap.get("vehicle") != self.vehicle:
            self._reset_baselines()
            self.vehicle = snap.get("vehicle")

        self._gunfire(snap, now)

        # Shields / hull only change when a new damage frame arrives.
        if snap.get("damage_seq") == self.seq:
            return
        self.seq = snap.get("damage_seq")
        self._shields(snap, now)
        self._hull(snap)

    def _gunfire(self, snap, now):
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
            self.last_event = f"gunfire recoil ({'shot' if rising else 'sustained'}, {v:.2f})"

    def _shields(self, snap, now):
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

        if not hits or not c["shield_hit_enabled"] or now < self.next_shield:
            return
        total = sum(f for _, f in hits)
        n = min(1.0, total / c["shield_full_scale_drop"])
        s = c["shield_hit_intensity"] * _lerp(0.3, 1.0, math.sqrt(n))
        pushes = c["shield_face_push_deg"].get(str(len(faces)))
        x = y = 0.0
        if pushes and len(pushes) == len(faces):
            for i, f in hits:
                a = math.radians(pushes[i])
                x += math.sin(a) * f
                y += math.cos(a) * f
        names = FACE_NAMES.get(len(faces), [])
        where = ", ".join(names[i] if 0 <= i < len(names) else f"face {i}" for i, _ in hits)
        if math.hypot(x, y) > 1e-6:
            push = math.degrees(math.atan2(x, y)) % 360
            self._kick(push, s, _lerp(50, 160, n), fade=0.4)
        else:   # bubble shield / unknown layout: no direction, use a short jolt-shake
            self._shake(45, s, _lerp(45, 25, n), _lerp(90, 220, n))
        self.next_shield = now + 0.06
        self.last_event = f"shield hit: {where or 'shield'} -{total:.0%}"

    def _hull(self, snap):
        """One thud per telemetry update in which the hull lost health, sized to that
        update's damage. Sustained fire becomes a chain of thuds that tracks the hits and
        stops within one update (~60 ms) of the last one; nothing plays on a timer."""
        c = self.cfg
        h = snap.get("health")
        light = snap.get("hit_light") or 0
        n = None
        if h is not None:
            if self.prev_health is not None:
                self.max_health = max(self.max_health, self.prev_health, h)
                if self.max_health > 0 and self.prev_health - h > 0:
                    frac = (self.prev_health - h) / self.max_health
                    if frac >= c["hull_min_drop"]:
                        n = min(1.0, frac / c["hull_full_scale_drop"])
                        self.last_event = f"hull hit: -{frac:.1%}"
            self.prev_health = h
        elif light >= 3 and self.prev_hit_light < 3:   # no health field: HIT warning light came on
            n = 0.8 if light >= 5 else 0.4
            self.last_event = "hull hit (warning light)"
        self.prev_hit_light = light
        if n is not None and c["hull_hit_enabled"]:
            self._impact(n, c["hull_hit_intensity"])

    def _impact(self, n: float, intensity: float):
        """A single impact: a sharp thud whose direction alternates between hits (so a
        stream of hits rattles the stick), plus a short rumble tail only for big hits."""
        s = intensity * _lerp(0.35, 1.0, math.sqrt(n))
        self._impact_flip = not getattr(self, "_impact_flip", False)
        jitter = (time.monotonic() * 997) % 40 - 20          # vary the angle a little
        push = (45 if self._impact_flip else 225) + jitter    # diagonal: both axes move
        self._kick(push, s, _lerp(35, 80, n), fade=0.6)
        if n > 0.35:
            self._shake(push + 90, s * 0.6, _lerp(45, 25, n), _lerp(80, 220, n))

    # ---- GUI test buttons ----
    def test(self, name: str):
        c = self.cfg
        now = time.monotonic()
        if name == "gunfire":
            for k in range(6):
                self.pending.append((now + k * c["gunfire_interval_ms"] / 1000, "_kick",
                                     (180, c["gunfire_intensity"] * 0.8, c["gunfire_pulse_ms"], 0.7)))
            self.last_event = "test: gunfire burst (stick should tug back toward you)"
        elif name == "shield":
            faces = ["front", "right", "back", "left"]
            pushes = [180, 270, 0, 90]
            i = self._test_face % 4
            self._test_face += 1
            self._kick(pushes[i], c["shield_hit_intensity"] * 0.8, 120, fade=0.4)
            arrow = {0: "forward", 90: "right", 180: "back toward you", 270: "left"}[pushes[i]]
            self.last_event = f"test: hit on {faces[i]} shield -> stick pushed {arrow}"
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
