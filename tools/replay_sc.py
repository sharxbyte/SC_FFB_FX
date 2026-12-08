"""
Replay Star Citizen recordings (--record files) through a code tree's telemetry decoder,
G curve and effect engine on a simulated clock, and save every frame's stick gain, haptics
levels and last effect event as JSON. Two trees' outputs can then be compared, to prove a
refactor didn't change Star Citizen behaviour.

    python tools/replay_sc.py CODE_DIR OUT.json REC.bin [REC.bin ...]
    python tools/replay_sc.py --compare A.json B.json

Run it from outside both code trees, so the tree under test is the one imported.
"""
from __future__ import annotations

import json
import struct
import sys
import time
from pathlib import Path

# Channels every version has; newer channels are left out so old and new compare.
BASE_CHANNELS = ("gforce", "gain", "gunfire", "missile", "hit", "hit_energy", "hit_ballistic",
                 "hits_sustained", "crash", "stick_shaker")


def replay(code: str, recordings: list[str]) -> dict:
    sys.path.insert(0, code)
    clock = [1000.0]
    time.monotonic = lambda: clock[0]
    import ffb_effects
    import gforce_ffb
    from sc_telemetry import TelemetryClient
    results = {}
    for rec in recordings:
        cfg = dict(gforce_ffb.DEFAULTS)
        client = TelemetryClient()
        client.state.connected = True
        engine = ffb_effects.EffectEngine(cfg, log=lambda m: None)
        scaler = gforce_ffb.Scaler(cfg, write_devices=False, log=lambda m: None)
        rows, t0 = [], None
        with open(rec, "rb") as f:
            while (hdr := f.read(12)) and len(hdr) == 12:
                t, n = struct.unpack("<dI", hdr)
                raw = f.read(n)
                t0 = t if t0 is None else t0
                clock[0] = 1000.0 + (t - t0)
                client._handle(raw)
                snap = client.snapshot(cfg["stale_after_s"])
                if hasattr(scaler, "game_cfg"):
                    gain = scaler.target_gain(snap, scaler.game_cfg("star_citizen"))
                else:                                   # SC FFB FX 1.x
                    gain = scaler.target_gain(snap)
                engine.update(snap, gain)
                bus = engine.bus.snapshot()
                rows.append([round(gain, 6), {k: bus[k] for k in BASE_CHANNELS}, engine.last_event])
        results[Path(rec).name] = rows
    return results


def compare(a_path: str, b_path: str) -> int:
    a, b = json.load(open(a_path)), json.load(open(b_path))
    bad = 0
    for name in sorted(set(a) | set(b)):
        ra, rb = a.get(name, []), b.get(name, [])
        diff = [i for i, (x, y) in enumerate(zip(ra, rb)) if x != y]
        if len(ra) != len(rb) or diff:
            bad += 1
            first = f", first at frame {diff[0]}: {ra[diff[0]]} vs {rb[diff[0]]}" if diff else ""
            print(f"DIFF {name}: {len(ra)} vs {len(rb)} frames, {len(diff)} differ{first}")
        else:
            print(f"same {name}: {len(ra)} frames")
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--compare":
        sys.exit(compare(sys.argv[2], sys.argv[3]))
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    out = replay(sys.argv[1], sys.argv[3:])
    with open(sys.argv[2], "w") as f:
        json.dump(out, f)
    print(f"{sys.argv[2]}: {sum(len(v) for v in out.values())} frames from {len(out)} recordings")
