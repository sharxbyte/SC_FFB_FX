"""
Star Citizen local telemetry client (gRPC, 127.0.0.1:2942).

Service:  sc.game.telemetry.v1.GameTelemetryService/TelemetryStream
Enable:   4.10.x LIVE  -> user env var  GRPC_CLIENT_SERVER_ENABLED=true
          5.0 PTU      -> user.cfg      server.game.telemetry.enabled=1
Passphrase (5.0 LIVE): every call sends the gRPC header  authorization: Bearer <passphrase>.
          The game's cvar server.game.telemetry.passphrase sets it; left empty, the game
          makes one and saves it in the profile (attributes.xml, GameTelemetryPassphrase),
          which profile_passphrase() reads. A wrong or missing one gives UNAUTHENTICATED.

Field path for the G meter (from the schema embedded in StarCitizen.exe):
  TelemetryStreamResponse.vehicle(3).state(2).flight(8).instruments(3).g_meter(4)
  Gauge { float current = 1; float max = 2; }

Rather than generating code from a .proto (which drifts between patches),
we pull the raw bytes over gRPC and walk the protobuf wire format for just
the fields we need. Unknown or new fields are skipped automatically.
"""
from __future__ import annotations

import struct
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import grpc

METHOD = "/sc.game.telemetry.v1.GameTelemetryService/TelemetryStream"
PASSPHRASE_MAX = 128


def profile_passphrase(channel_dir) -> str | None:
    """The telemetry passphrase the game made and saved in its profile, from a channel
    folder (e.g. .../StarCitizen/LIVE). The most recently saved profile wins."""
    from pathlib import Path
    best = None
    for f in Path(channel_dir).glob("USER/Client/*/Profiles/*/attributes.xml"):
        try:
            t = f.stat().st_mtime
            for a in ET.parse(f).getroot().iter("Attr"):
                if a.get("name") == "GameTelemetryPassphrase" and (a.get("value") or "").strip():
                    if best is None or t > best[0]:
                        best = (t, a.get("value").strip())
        except (OSError, ET.ParseError):
            continue
    return best[1] if best else None


def passphrase_error(err: str | None) -> bool:
    """Does a connection error mean the passphrase is wrong or missing?"""
    return bool(err) and ("UNAUTHENTICATED" in err or "passphrase" in err.lower())

# Field numbers
F_RESP_HEADER, F_RESP_VEHICLE, F_RESP_FFB = 1, 3, 7
F_VFRAME_STATE = 2
F_VSTATE_NAME, F_VSTATE_CLASS, F_VSTATE_FLIGHT = 1, 2, 8
F_VSTATE_ANNUNCIATORS, F_VSTATE_SHIELDS, F_VSTATE_HEALTH = 7, 10, 11
F_FLIGHT_INSTRUMENTS = 3
F_INSTR_SPEED, F_INSTR_GMETER = 1, 4
F_GAUGE_CURRENT, F_GAUGE_MAX = 1, 2
F_SHIELDS_LEVEL, F_SHIELDS_FACES = 1, 2
F_ANN_SHLD, F_ANN_HIT = 4, 9          # AnnunciatorState enum: 1 nominal .. 6 major on
F_RESP_ACTOR, F_AFRAME_STATE, F_ASTATE_OPERATOR_MODE = 6, 2, 5
F_AFRAME_VITALS, F_VITALS_HEALTH = 1, 1   # ActorVitals.health is a Gauge (current, max)
OPERATOR_MODE_MISSILE = 5             # ActorOperatorMode; not sent by 4.10.x
F_FFB_GUNFIRE, F_FFB_STICK_SHAKER = 4, 5
# ForceFeedbackFrame layout (confirmed by Ravaxx from live API queries):
#   angular = 2, linear = 3 : FeedbackAxes { x = 1, y = 2, z = 3 }
#   each axis : AxisFeedback { resistance = 1, damping = 2 }   (field 1 of the frame deleted)
F_FFB_ANGULAR, F_FFB_LINEAR = 2, 3
F_AXES_X, F_AXES_Y, F_AXES_Z = 1, 2, 3
F_AXIS_RESISTANCE, F_AXIS_DAMPING = 1, 2
F_RESP_WEAPONS = 4
F_WFRAME_WEAPON = 4                   # repeated WeaponState
F_WEAPON_NAME, F_WEAPON_POWERED, F_WEAPON_READY, F_WEAPON_IN_PRESET = 1, 2, 3, 4

# The numbers above are only fallbacks. On connect, apply_schema() replaces each one with
# the number the running game's own schema gives that label (read from StarCitizen.exe by
# sc_schema), so renumbered or moved fields are followed by name. A label this build
# doesn't have becomes None, which every reader below treats as "not reported".
LABELS = {
    "F_RESP_HEADER": ("TelemetryStreamResponse", "header"),
    "F_RESP_VEHICLE": ("TelemetryStreamResponse", "vehicle"),
    "F_RESP_FFB": ("TelemetryStreamResponse", "force_feedback"),
    "F_RESP_WEAPONS": ("TelemetryStreamResponse", "weapons"),
    "F_RESP_ACTOR": ("TelemetryStreamResponse", "actor"),
    "F_VFRAME_STATE": ("VehicleFrame", "state"),
    "F_VSTATE_NAME": ("VehicleState", "name"),
    "F_VSTATE_CLASS": ("VehicleState", "class_name"),
    "F_VSTATE_FLIGHT": ("VehicleState", "flight"),
    "F_VSTATE_ANNUNCIATORS": ("VehicleState", "annunciators"),
    "F_VSTATE_SHIELDS": ("VehicleState", "shields"),
    "F_VSTATE_HEALTH": ("VehicleState", "health"),
    "F_FLIGHT_INSTRUMENTS": ("VehicleFlight", "instruments"),
    "F_INSTR_SPEED": ("VehicleFlightInstruments", "speed"),
    "F_INSTR_GMETER": ("VehicleFlightInstruments", "g_meter"),
    "F_GAUGE_CURRENT": ("Gauge", "current"),
    "F_GAUGE_MAX": ("Gauge", "max"),
    "F_SHIELDS_LEVEL": ("VehicleShields", "level"),
    "F_SHIELDS_FACES": ("VehicleShields", "faces"),
    "F_ANN_SHLD": ("VehicleAnnunciator", "shld"),
    "F_ANN_HIT": ("VehicleAnnunciator", "hit"),
    "F_AFRAME_STATE": ("ActorFrame", "state"),
    "F_AFRAME_VITALS": ("ActorFrame", "vitals"),
    "F_ASTATE_OPERATOR_MODE": ("ActorState", "operator_mode"),
    "F_VITALS_HEALTH": ("ActorVitals", "health"),
    "F_FFB_GUNFIRE": ("ForceFeedbackFrame", "gunfire"),
    "F_FFB_STICK_SHAKER": ("ForceFeedbackFrame", "stick_shaker"),
    "F_FFB_ANGULAR": ("ForceFeedbackFrame", "angular"),
    "F_FFB_LINEAR": ("ForceFeedbackFrame", "linear"),
    "F_AXES_X": ("FeedbackAxes", "x"),
    "F_AXES_Y": ("FeedbackAxes", "y"),
    "F_AXES_Z": ("FeedbackAxes", "z"),
    "F_AXIS_RESISTANCE": ("AxisFeedback", "resistance"),
    "F_AXIS_DAMPING": ("AxisFeedback", "damping"),
    "F_WFRAME_WEAPON": ("WeaponsFrame", "weapons"),
    "F_WEAPON_NAME": ("WeaponState", "name"),
    "F_WEAPON_POWERED": ("WeaponState", "is_powered"),
    "F_WEAPON_READY": ("WeaponState", "ready_to_fire"),
    "F_WEAPON_IN_PRESET": ("WeaponState", "contained_in_preset"),
}
ENUM_LABELS = {
    "OPERATOR_MODE_MISSILE": ("ActorOperatorMode", "ACTOR_OPERATOR_MODE_MISSILE"),
}
_FALLBACKS = {k: globals()[k] for k in (*LABELS, *ENUM_LABELS)}


def apply_schema(schema) -> dict:
    """Point every field constant at the running build's own numbers, by label.
    Returns {"reports": [...labels this build has...], "missing": [...]} for display."""
    g = globals()
    have, missing = [], []
    for const, (msg, name) in LABELS.items():
        num = schema.field(msg, name) if schema else _FALLBACKS[const]
        g[const] = num
        (have if num is not None else missing).append(f"{msg}.{name}")
    for const, (enum, value) in ENUM_LABELS.items():
        num = schema.enum_value(enum, value) if schema else None
        g[const] = num if num is not None else _FALLBACKS[const]
    return {"reports": have, "missing": missing}


# --------------------------------------------------------------------------
# Minimal protobuf wire-format reader
# --------------------------------------------------------------------------
def _varint(buf: bytes, i: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7


def fields(buf: bytes):
    """Yield (field_number, wire_type, value) for each field in a message.
    value is int for varint, bytes for length-delimited, raw bytes for fixed."""
    i, n = 0, len(buf)
    while i < n:
        key, i = _varint(buf, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(buf, i)
        elif wt == 1:
            v, i = buf[i:i + 8], i + 8
        elif wt == 2:
            ln, i = _varint(buf, i)
            v, i = buf[i:i + ln], i + ln
        elif wt == 5:
            v, i = buf[i:i + 4], i + 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        yield num, wt, v


def sub(buf: bytes, num: int) -> bytes | None:
    """Return the (last) length-delimited submessage with this field number."""
    out = None
    for n, wt, v in fields(buf):
        if n == num and wt == 2:
            out = v
    return out


def get_float(buf: bytes, num: int, default: float = 0.0) -> float:
    for n, wt, v in fields(buf):
        if n == num and wt == 5:
            default = struct.unpack("<f", v)[0]
    return default


def get_varint(buf: bytes, num: int, default: int = 0) -> int:
    for n, wt, v in fields(buf):
        if n == num and wt == 0:
            default = v
    return default


def has_field(buf: bytes, num: int) -> bool:
    return any(n == num for n, _, _ in fields(buf))


def get_repeated_float(buf: bytes, num: int) -> list[float]:
    """Repeated float, packed (proto3 default) or unpacked."""
    out: list[float] = []
    for n, wt, v in fields(buf):
        if n != num:
            continue
        if wt == 2:
            out.extend(struct.unpack(f"<{len(v) // 4}f", v[: len(v) // 4 * 4]))
        elif wt == 5:
            out.append(struct.unpack("<f", v)[0])
    return out


def get_str(buf: bytes, num: int) -> str | None:
    s = sub(buf, num)
    return s.decode("utf-8", "replace") if s is not None else None


def dump(buf: bytes, depth: int = 0, max_depth: int = 6) -> str:
    """Best-effort tree dump of an unknown message, for debugging schema changes."""
    lines = []
    pad = "  " * depth
    for n, wt, v in fields(buf):
        if wt == 0:
            lines.append(f"{pad}{n}: {v}")
        elif wt == 5:
            lines.append(f"{pad}{n}: {struct.unpack('<f', v)[0]:.4g}f")
        elif wt == 1:
            lines.append(f"{pad}{n}: {struct.unpack('<d', v)[0]:.6g}d")
        else:
            nested = None
            if depth < max_depth and v:
                try:
                    nested = dump(v, depth + 1, max_depth)
                except (ValueError, IndexError, struct.error):
                    nested = None
            if nested:
                lines.append(f"{pad}{n}: {{")
                lines.append(nested)
                lines.append(f"{pad}}}")
            else:
                lines.append(f"{pad}{n}: {v[:60]!r}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------
@dataclass
class TelemetryState:
    connected: bool = False
    g_current: float | None = None     # None = not in a ship / no G meter
    g_max: float | None = None
    vehicle: str | None = None
    last_vehicle_frame: float = 0.0    # time.monotonic() of last vehicle section
    # Damage / weapons (None = not reported by this build / ship)
    shield_level: float | None = None
    shield_faces: tuple = ()
    health: float | None = None
    hit_light: int = 0                 # AnnunciatorState of the "hit" light
    gunfire: float = 0.0               # game's own force feedback gunfire channel
    stick_shaker: float = 0.0
    last_ffb_frame: float = 0.0
    ffb_seq: int = 0                   # increments with every force feedback section received
    # The game's own per-axis force feedback request: {"angular"/"linear": {"x"/"y"/"z":
    # (resistance, damping)}}. Empty until a build sends the ForceFeedbackFrame.
    ffb_axes: dict = field(default_factory=dict)
    # Weapons: tuple of (name, powered, ready_to_fire, in_preset). A weapon drops out of
    # "ready" briefly when it fires, which is how 4.10.x exposes gunfire.
    weapons: tuple = ()
    operator_mode: int | None = None   # None = not reported by this build
    actor_health: float | None = None  # pilot's own health; drops to 0 when you die
    weapons_seq: int = 0
    last_weapons_frame: float = 0.0
    damage_seq: int = 0                # increments whenever shields/health are updated
    frames: int = 0
    last_error: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class TelemetryClient(threading.Thread):
    def __init__(self, address: str = "127.0.0.1:2942", on_raw=None, schema_provider=None,
                 passphrase_provider=None):
        super().__init__(daemon=True, name="sc-telemetry")
        self.address = address
        # Optional callable returning (passphrase or None, where it came from); asked again
        # on every connection attempt, so a new passphrase is picked up without a restart.
        self.passphrase_provider = passphrase_provider
        self.passphrase_source = ""
        self.state = TelemetryState()
        self.on_raw = on_raw            # optional callback(bytes) for debugging
        # Optional callable returning the running game's Schema; applied on every new
        # connection so a patched/switched game build is followed by label.
        self.schema_provider = schema_provider
        self.schema_info: dict | None = None
        self._halt = threading.Event()
        self._call = None

    def _load_schema(self):
        if not self.schema_provider:
            return
        try:
            self.schema_info = apply_schema(self.schema_provider())
        except Exception as e:   # unreadable exe etc.: keep the fallback numbers
            self.schema_info = {"reports": [], "missing": [], "error": str(e)}

    def stop(self):
        self._halt.set()
        if self._call is not None:
            self._call.cancel()

    def run(self):
        backoff = 1.0
        while not self._halt.is_set():
            try:
                metadata = None
                if self.passphrase_provider:
                    phrase, self.passphrase_source = self.passphrase_provider()
                    if phrase:
                        metadata = (("authorization", f"Bearer {phrase}"),)
                with grpc.insecure_channel(self.address) as ch:
                    rpc = ch.unary_stream(METHOD)   # no (de)serializers -> raw bytes
                    self._call = rpc(b"", metadata=metadata, wait_for_ready=False)
                    for raw in self._call:
                        if not self.state.connected:
                            self._load_schema()
                            with self.state.lock:
                                self.state.connected = True
                                self.state.last_error = None
                            backoff = 1.0
                        self._handle(raw)
                        if self._halt.is_set():
                            break
                with self.state.lock:              # the game ended the stream (e.g. a new passphrase)
                    self.state.connected = False
            except grpc.RpcError as e:
                code = e.code() if hasattr(e, "code") else None
                msg = f"{code.name if code else 'RpcError'}: {e.details() if hasattr(e, 'details') else e}"
                with self.state.lock:
                    self.state.connected = False
                    self.state.last_error = msg
            except Exception as e:  # malformed frame etc. - keep going
                with self.state.lock:
                    self.state.connected = False
                    self.state.last_error = f"{type(e).__name__}: {e}"
            if self._halt.wait(backoff):
                break
            # A wrong passphrase is usually fixed by hand: keep checking every 2 s for it.
            backoff = 2.0 if passphrase_error(self.state.last_error) else min(backoff * 2, 10.0)

    def _handle(self, raw: bytes):
        if self.on_raw:
            self.on_raw(raw)
        vframe = sub(raw, F_RESP_VEHICLE)
        ffb = sub(raw, F_RESP_FFB)
        wframe = sub(raw, F_RESP_WEAPONS)
        aframe = sub(raw, F_RESP_ACTOR)
        st = self.state
        with st.lock:
            st.frames += 1
            vit = sub(aframe, F_AFRAME_VITALS) if aframe is not None else None
            hg = sub(vit, F_VITALS_HEALTH) if vit is not None else None
            if hg is not None:
                st.actor_health = get_float(hg, F_GAUGE_CURRENT)
            astate = sub(aframe, F_AFRAME_STATE) if aframe is not None else None
            if astate is not None:
                st.operator_mode = (get_varint(astate, F_ASTATE_OPERATOR_MODE)
                                    if has_field(astate, F_ASTATE_OPERATOR_MODE) else None)
            if wframe is not None:
                st.weapons = tuple(
                    (get_str(w, F_WEAPON_NAME) or "", bool(get_varint(w, F_WEAPON_POWERED)),
                     bool(get_varint(w, F_WEAPON_READY)), bool(get_varint(w, F_WEAPON_IN_PRESET)))
                    for n, wt, w in fields(wframe) if n == F_WFRAME_WEAPON and wt == 2)
                st.weapons_seq += 1
                st.last_weapons_frame = time.monotonic()
            if ffb is not None:
                st.last_ffb_frame = time.monotonic()
                st.ffb_seq += 1
                st.gunfire = get_float(ffb, F_FFB_GUNFIRE)
                st.stick_shaker = get_float(ffb, F_FFB_STICK_SHAKER)
                axes = {}
                for kind, num in (("angular", F_FFB_ANGULAR), ("linear", F_FFB_LINEAR)):
                    fa = sub(ffb, num)
                    if fa is None:
                        continue
                    axes[kind] = {}
                    for ax, anum in (("x", F_AXES_X), ("y", F_AXES_Y), ("z", F_AXES_Z)):
                        af = sub(fa, anum)
                        axes[kind][ax] = ((get_float(af, F_AXIS_RESISTANCE), get_float(af, F_AXIS_DAMPING))
                                          if af is not None else (0.0, 0.0))
                st.ffb_axes = axes
            if vframe is None:
                return          # partial frame without a vehicle section
            st.last_vehicle_frame = time.monotonic()
            vstate = sub(vframe, F_VFRAME_STATE)
            flight = sub(vstate, F_VSTATE_FLIGHT) if vstate is not None else None
            instr = sub(flight, F_FLIGHT_INSTRUMENTS) if flight is not None else None
            gauge = sub(instr, F_INSTR_GMETER) if instr is not None else None
            if vstate is not None:
                name = get_str(vstate, F_VSTATE_NAME) or get_str(vstate, F_VSTATE_CLASS)
                if name != st.vehicle:      # new ship: forget old damage baselines
                    st.shield_level, st.shield_faces, st.health = None, (), None
                st.vehicle = name
                # Sub-sections missing from a frame keep their last value.
                shields = sub(vstate, F_VSTATE_SHIELDS)
                if shields is not None:
                    st.shield_level = get_float(shields, F_SHIELDS_LEVEL)
                    st.shield_faces = tuple(get_repeated_float(shields, F_SHIELDS_FACES))
                    st.damage_seq += 1
                if has_field(vstate, F_VSTATE_HEALTH):
                    st.health = get_float(vstate, F_VSTATE_HEALTH)
                    st.damage_seq += 1
                ann = sub(vstate, F_VSTATE_ANNUNCIATORS)
                if ann is not None:
                    st.hit_light = get_varint(ann, F_ANN_HIT)
            if gauge is None:
                st.g_current = st.g_max = None
            else:
                st.g_current = get_float(gauge, F_GAUGE_CURRENT)
                st.g_max = get_float(gauge, F_GAUGE_MAX)

    def snapshot(self, stale_after: float = 3.0) -> dict:
        """Thread-safe copy of the latest telemetry, with staleness applied."""
        st = self.state
        with st.lock:
            now = time.monotonic()
            fresh = st.connected and (now - st.last_vehicle_frame) < stale_after
            ffb_fresh = st.connected and (now - st.last_ffb_frame) < 0.5
            return {
                "connected": st.connected,
                "error": st.last_error,
                "g": st.g_current if fresh else None,
                "gmax": st.g_max,
                "vehicle": st.vehicle,
                "in_vehicle": fresh,
                "shield_level": st.shield_level if fresh else None,
                "shield_faces": st.shield_faces if fresh else (),
                "health": st.health if fresh else None,
                "hit_light": st.hit_light if fresh else 0,
                "damage_seq": st.damage_seq,
                "gunfire": st.gunfire if ffb_fresh else 0.0,
                "ffb_seq": st.ffb_seq,
                "ffb_axes": st.ffb_axes if ffb_fresh else {},
                "ffb_live": ffb_fresh,
                "weapons": st.weapons if (st.connected and now - st.last_weapons_frame < 1.0) else (),
                "weapons_seq": st.weapons_seq,
                "operator_mode": st.operator_mode if st.connected else None,
                "actor_health": st.actor_health if st.connected else None,
                "stick_shaker": st.stick_shaker if ffb_fresh else 0.0,
            }
