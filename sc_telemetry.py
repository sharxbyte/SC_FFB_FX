"""
Star Citizen local telemetry client (gRPC, 127.0.0.1:2942).

Service:  sc.game.telemetry.v1.GameTelemetryService/TelemetryStream
Enable:   4.10.x LIVE  -> user env var  GRPC_CLIENT_SERVER_ENABLED=true
          5.0 PTU      -> user.cfg      server.game.telemetry.enabled=1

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
from dataclasses import dataclass, field

import grpc

METHOD = "/sc.game.telemetry.v1.GameTelemetryService/TelemetryStream"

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
F_FFB_GUNFIRE, F_FFB_STICK_SHAKER = 4, 5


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
    damage_seq: int = 0                # increments whenever shields/health are updated
    frames: int = 0
    last_error: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class TelemetryClient(threading.Thread):
    def __init__(self, address: str = "127.0.0.1:2942", on_raw=None):
        super().__init__(daemon=True, name="sc-telemetry")
        self.address = address
        self.state = TelemetryState()
        self.on_raw = on_raw            # optional callback(bytes) for debugging
        self._stop = threading.Event()
        self._call = None

    def stop(self):
        self._stop.set()
        if self._call is not None:
            self._call.cancel()

    def run(self):
        backoff = 1.0
        while not self._stop.is_set():
            try:
                with grpc.insecure_channel(self.address) as ch:
                    rpc = ch.unary_stream(METHOD)   # no (de)serializers -> raw bytes
                    self._call = rpc(b"", wait_for_ready=False)
                    for raw in self._call:
                        if not self.state.connected:
                            with self.state.lock:
                                self.state.connected = True
                                self.state.last_error = None
                            backoff = 1.0
                        self._handle(raw)
                        if self._stop.is_set():
                            break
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
            if self._stop.wait(backoff):
                break
            backoff = min(backoff * 2, 10.0)

    def _handle(self, raw: bytes):
        if self.on_raw:
            self.on_raw(raw)
        vframe = sub(raw, F_RESP_VEHICLE)
        ffb = sub(raw, F_RESP_FFB)
        st = self.state
        with st.lock:
            st.frames += 1
            if ffb is not None:
                st.last_ffb_frame = time.monotonic()
                st.ffb_seq += 1
                st.gunfire = get_float(ffb, F_FFB_GUNFIRE)
                st.stick_shaker = get_float(ffb, F_FFB_STICK_SHAKER)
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
                "stick_shaker": st.stick_shaker if ffb_fresh else 0.0,
            }
