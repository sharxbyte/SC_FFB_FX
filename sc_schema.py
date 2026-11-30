"""
Read Star Citizen's telemetry schema straight out of the game executable, so field
numbers come from the game's own labels (e.g. VehicleFlightInstruments.g_meter) instead
of being hard-coded. If a patch renumbers or moves fields, we follow the names.

StarCitizen.exe embeds the serialized protobuf FileDescriptorProtos for
sc/game/telemetry/v1/*.proto (gRPC needs them). We find each one and walk it with a tiny
wire-format reader, so no protobuf library is required.

    schema = load_schema(exe_path)
    schema.field("VehicleState", "shields")          -> 10 (or None if not in this build)
    schema.enum_value("ActorOperatorMode", "ACTOR_OPERATOR_MODE_MISSILE") -> 5
    schema.has_message("VehicleShields")              -> True / False
"""
from __future__ import annotations

import json
import mmap
import re
from pathlib import Path

PROTO_PREFIX = b"sc/game/telemetry/"


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if i >= len(buf):
            raise ValueError("truncated varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 63:
            raise ValueError("bad varint")


def _fields(buf: bytes, valid: set[int] | None = None, stop_on_invalid: bool = False):
    """Yield (num, wiretype, value, end_offset). With stop_on_invalid, stop cleanly at the
    first field that doesn't belong (used to find where an embedded descriptor ends)."""
    i, n = 0, len(buf)
    while i < n:
        start = i
        try:
            key, i = _varint(buf, i)
            num, wt = key >> 3, key & 7
            if num == 0 or (valid is not None and num not in valid):
                raise ValueError("unexpected field")
            if wt == 0:
                v, i = _varint(buf, i)
            elif wt == 1:
                v, i = buf[i:i + 8], i + 8
            elif wt == 2:
                ln, i = _varint(buf, i)
                if i + ln > n:
                    raise ValueError("overrun")
                v, i = buf[i:i + ln], i + ln
            elif wt == 5:
                v, i = buf[i:i + 4], i + 4
            else:
                raise ValueError("bad wire type")
        except ValueError:
            if stop_on_invalid:
                return
            raise
        yield num, wt, v, i
        _ = start


class Schema:
    def __init__(self, data: dict):
        self.data = data   # {"messages": {name: {field: number}}, "enums": {name: {value: number}}}

    def field(self, message: str, name: str):
        return self.data["messages"].get(message, {}).get(name)

    def has_message(self, message: str) -> bool:
        return message in self.data["messages"]

    def enum_value(self, enum: str, value: str):
        return self.data["enums"].get(enum, {}).get(value)

    def __bool__(self):
        return bool(self.data.get("messages"))


def _parse_enum(buf: bytes, prefix: str, enums: dict):
    name, values = None, {}
    for num, wt, v, _ in _fields(buf):
        if num == 1 and wt == 2:
            name = v.decode("utf-8", "replace")
        elif num == 2 and wt == 2:                       # EnumValueDescriptorProto
            vname = vnum = None
            for n2, w2, v2, _ in _fields(v):
                if n2 == 1 and w2 == 2:
                    vname = v2.decode("utf-8", "replace")
                elif n2 == 2 and w2 == 0:
                    vnum = v2 if v2 < (1 << 63) else v2 - (1 << 64)
            if vname is not None and vnum is not None:
                values[vname] = vnum
    if name:
        enums[prefix + name] = values


def _parse_message(buf: bytes, prefix: str, messages: dict, enums: dict):
    name, flds, nested = None, {}, []
    for num, wt, v, _ in _fields(buf):
        if num == 1 and wt == 2:
            name = v.decode("utf-8", "replace")
        elif num == 2 and wt == 2:                       # FieldDescriptorProto
            fname = fnum = None
            for n2, w2, v2, _ in _fields(v):
                if n2 == 1 and w2 == 2:
                    fname = v2.decode("utf-8", "replace")
                elif n2 == 3 and w2 == 0:
                    fnum = v2
            if fname is not None and fnum is not None:
                flds[fname] = fnum
        elif num == 3 and wt == 2:
            nested.append(("msg", v))
        elif num == 4 and wt == 2:
            nested.append(("enum", v))
    if not name:
        return
    full = prefix + name
    messages[full] = flds
    # Nested types are also registered under their short name ("Gauge", "AnnunciatorState")
    # as long as that doesn't collide, which keeps lookups simple.
    for kind, v in nested:
        if kind == "msg":
            _parse_message(v, full + ".", messages, enums)
        else:
            _parse_enum(v, full + ".", enums)


# FileDescriptorProto fields: name 1, package 2, dependency 3, message_type 4, enum_type 5,
# service 6, extension 7, options 8, source_code_info 9, public_dependency 10,
# weak_dependency 11, syntax 12, edition 14
_FDP_FIELDS = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14}


def extract_schema(exe: Path) -> Schema:
    messages: dict = {}
    enums: dict = {}
    with open(exe, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        for hit in re.finditer(re.escape(PROTO_PREFIX) + rb"[\w/]+\.proto", m):
            name = hit.group()
            # A descriptor starts with field 1 (name): 0x0A, <len>, <name>
            start = hit.start() - 2
            if start < 0 or m[start] != 0x0A or m[start + 1] != len(name):
                continue
            blob = m[start:start + 1 << 20]
            end = 0
            for _, _, _, e in _fields(blob, _FDP_FIELDS, stop_on_invalid=True):
                end = e
            desc = blob[:end]
            for num, wt, v, _ in _fields(desc):
                if num == 4 and wt == 2:
                    try:
                        _parse_message(v, "", messages, enums)
                    except ValueError:
                        pass
                elif num == 5 and wt == 2:
                    try:
                        _parse_enum(v, "", enums)
                    except ValueError:
                        pass
    # short aliases for nested names
    for table in (messages, enums):
        for full in list(table):
            short = full.rsplit(".", 1)[-1]
            if short not in table:
                table[short] = table[full]
    return Schema({"messages": messages, "enums": enums})


def load_schema(exe: Path, cache_dir: Path | None = None) -> Schema:
    """Extract (or reuse a cached copy for this exact exe build)."""
    st = exe.stat()
    key = f"{exe.parent.parent.name}_{st.st_size}_{int(st.st_mtime)}"
    cache = (cache_dir / f"schema_{key}.json") if cache_dir else None
    if cache and cache.exists():
        try:
            return Schema(json.loads(cache.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    schema = extract_schema(exe)
    if cache and schema:
        try:
            cache.write_text(json.dumps(schema.data), encoding="utf-8")
        except OSError:
            pass
    return schema


def running_game_exe(install_dirs) -> Path | None:
    """The StarCitizen.exe that's most likely running: the channel whose Game.log was
    written most recently."""
    best = None
    for root in install_dirs:
        for log in Path(root).glob("*/Game.log"):
            exe = log.parent / "Bin64" / "StarCitizen.exe"
            if exe.exists():
                t = log.stat().st_mtime
                if best is None or t > best[0]:
                    best = (t, exe)
    return best[1] if best else None


if __name__ == "__main__":
    import sys
    s = extract_schema(Path(sys.argv[1]))
    msgs = s.data["messages"]
    print(f"{len([k for k in msgs if '.' not in k])} messages, {len(s.data['enums'])} enums")
    for name in sys.argv[2:] or sorted(k for k in msgs if "." not in k):
        print(f"  {name}: {msgs.get(name)}")
