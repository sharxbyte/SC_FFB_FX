# SC FFB FX: chair, routing and pilot input design

Status: **draft.** Nothing here is built yet except the replay tool (`tools/replay_sc.py`).
This doc plans the next features for SC FFB FX, which stays a **Star Citizen-only** tool:

1. send each effect to any combination of outputs (FFB sticks, chair transducers,
   SimHub, Arduino), with a separate **on/off and gain for each effect on each output**;
2. drive a **2-axis chair gimbal** (pitch and roll) from the pilot's stick input,
   blended with the G-force Star Citizen reports;
3. let every haptic option be switched off, whether it's unwanted, not fitted, or not
   yet sent by the game.

Support for other games lives in a separate project,
[PC FFB HPTC FX](https://github.com/sharxbyte/PC-FFB-HPTC-FX), which grew out of this
one. Chair hardware is shared between them: see [CHAIR-HARDWARE.md](CHAIR-HARDWARE.md).

---

## 1. Decisions

| Decision | Choice | Why |
|---|---|---|
| Game | Star Citizen only, from its local telemetry stream | That's this tool's job. Other games are PC FFB HPTC FX's job. |
| What drives the chair gimbal | **This app**, over serial to the chair controller | Lowest latency, and it can use raw stick deflection, which SimHub's motion engine can't. SimHub can still run the transducers if preferred. |
| Platform | Windows, Python, no new required dependencies (pyserial is already optional) | Same as today. |
| Regression safety | Every change is checked by replaying the `.bin` recordings (`tools/replay_sc.py`) | Recordings already exist for fights, shield hits and crashes. |

---

## 2. Architecture

```
  Star Citizen telemetry ──► Effect engine ──► Effect bus (HapticBus)
  (sc_telemetry, sc_schema)  (ffb_effects)     named channels, 0..1
                                  ▲                  │
  Stick axes & buttons ───────────┤                  ▼
  (HID input)                     │            Router: effect × output
        │                         │            (enabled, gain)
        ▼                         │                  │
  Motion cueing ◄── G-force ──────┘                  ▼
  (chair pose)                    ┌─────────────────────────────────────┐
        └────────────────────────►│ Outputs                             │
                                  │  sticks (HID PID FFB)  chair gimbal │
                                  │  chair transducers     SimHub UDP   │
                                  │  Arduino serial                     │
                                  └─────────────────────────────────────┘
```

New files, kept flat:

```
pilot_input.py     HID axis + button reader (grows out of ButtonWatcher)
router.py          effect × output matrix
motion.py          chair pose: input mapping + G cueing + safety limits
gimbal_serial.py   chair controller protocol (§4.4)
tools/replay_sc.py replays recordings for regression checks (exists)
arduino/Chair_Gimbal/  chair firmware
```

---

## 3. Pilot input (stick axes)

Today `ButtonWatcher` reads only buttons (`HidP_GetUsages`). It will be extended into
`pilot_input.py` to also read **axes** with `HidP_GetUsageValue` (Generic Desktop
X/Y/Z/Rx/Ry/Rz/Slider) on **any** HID game controller, not only FFB sticks. That covers
throttles, pedals and a non-FFB stick too. The game still gets its own copy of every
report; we only listen.

Each input is normalised to −1..1 with per-axis calibration (min/centre/max captured by
a "move all axes" wizard), deadzone, invert and curve.

---

## 4. Chair motion (gimbal pitch and roll)

### 4.1 Input mapping (the main cue)

| Pilot action | Chair |
|---|---|
| Pull stick back | tilts **back** |
| Push stick forward | tilts **forward** |
| Roll right / left | tilts **right / left** |

Configured as a binding list, because dual-stick setups differ:

```jsonc
"chair_bindings": {
  "pitch": [{"device": "045E:001B#2", "axis": "Y", "invert": false, "weight": 1.0}],
  "roll":  [{"device": "045E:001B#2", "axis": "X", "weight": 1.0}]
}
```

A binding's source is a **device axis** or a **button pair** (two buttons ramp a virtual
axis at a set rate).

### 4.2 Blending in G-force

```
chair_pitch = clamp( Kin · input_pitch  +  Kg · lean_pitch(G) )
chair_roll  = clamp( Kin · input_roll   +  Kg · lean_roll(G)  )
```

- **Input term:** responsive, the pilot's own intent (§4.1).
- **G term:** Star Citizen 4.10.3 sends only the G magnitude, not its direction. So the
  G term deepens the lean the stick already asks for (more G, more tilt in the same
  direction), through a low-pass filter and a rate limit so it reads as sustained force,
  not a jolt. When a patch sends the acceleration vector, longitudinal G tilts the chair
  back or forward and lateral G tilts it into the turn.
- **No attitude term:** a ship's attitude in space has no meaning relative to gravity.
- **Washout:** a high-pass on the G term lets the chair creep back to centre during long
  sustained manoeuvres, keeping travel free for the next cue.
- **Jolts:** crash and big hits can add a short, limited position offset (§6).

### 4.3 Safety (non-negotiable, built before any motor moves)

A gimbal that can throw a person is the one part of this project that can hurt someone.
Layers, from the outermost in:

1. **Hardware e-stop** that cuts motor power directly, not through software. Mechanical
   end-stops or limit switches on both axes.
2. **Controller firmware:**
   - its own angle and speed limits;
   - **watchdog:** no valid packet for 250 ms → ramp to centre slowly, then hold;
   - homing on power-up;
   - refuses to move until the app sends `ARM`.
3. **App (`motion.py`):**
   - configurable max angle per axis (start at ±5°, then raise it);
   - max angular velocity and acceleration (slew limiting);
   - soft start (fade in over 2 s);
   - a centre-and-disarm hotkey;
   - auto-centre when telemetry goes stale, you leave the seat, or you die or respawn;
   - nothing moves until the user presses **Arm** in the GUI each session.
4. A **visualiser** in the GUI (a chair silhouette tilting live) and a **dry-run mode**
   that computes everything but sends nothing. All tuning happens there first.

### 4.4 Gimbal serial protocol (to the chair controller)

The app sends **normalised targets**, and the firmware owns the motor-specific parts
(PID, Hall angle feedback, the BTS7960 drivers). See [CHAIR-HARDWARE.md](CHAIR-HARDWARE.md).

- Binary, about 100 Hz, little-endian, with a checksum so a corrupted packet is dropped,
  never acted on:

  ```
  0xA5 0x5A | seq u8 | flags u8 (bit0 ARMED, bit1 CENTER, bit2 ESTOP, bit3 AMP_ON) |
  pitch i16 (−32767..32767 = −max..+max) | roll i16 | vibration u8 (0..255) | crc8
  ```

- The controller replies with status lines, which the GUI shows: `HOME OK`, `FAULT …`,
  measured angles, and the measured currents (total, pitch, roll) with the current
  budget's state.
- **Power budget:** the Nano enforces the whole 12 V supply's budget itself (10 A supply,
  9.0 A regulated, 9.8 A hard trip). The app tells it how many transducers are fitted,
  which sets the amp reserve. The vibration motor's level from the app is a request:
  the Nano trims it first when current runs short. See
  [CHAIR-HARDWARE.md](CHAIR-HARDWARE.md), "Power budget".
- **Trips recover by themselves.** After a hard trip, the Nano waits 2 s, checks the idle
  draw, lowers the cap by 10% and brings each load back one at a time, checking the
  draw after each. It repeats until the chair has run 60 s without a trip, never going
  below 5.0 A. It reports each trip, and the app writes the new `chair_power_cap_a`
  plus a short note (time, peak draw, resolution) into `config.json`, so the lower cap
  persists. See CHAIR-HARDWARE.md, "Trip recovery and the self-lowering cap".

### 4.5 Chair hardware

Parts, wiring, the Nano pin plan, sensor mounting and the firmware's fault checks are in
**[CHAIR-HARDWARE.md](CHAIR-HARDWARE.md)**. In short:

- a welded angle-iron base with aluminium extrusion rails carrying a salvaged Mazda
  Miata seat slide; on the slide, a welded gimbal on a vehicle U-joint in hand-forged
  bearing blocks; on the gimbal, the seat and stick mounts on an extrusion sub-frame,
  so the whole chair slides back from the desk as one unit;
- 2× 12 V wiper motors;
- 2× BTS7960 drivers;
- an Arduino Nano;
- 2× HW-484 linear Hall angle sensors;
- 4× A3144 Hall limit switches;
- a TPA3116D2 amp with 2 (later 4) TT25-16 puck transducers, fed audio from the PC;
- an R555 vibration motor on a MOSFET module;
- an ACS712 measuring the whole supply's current;
- a 12 V 10 A supply shared by all of it, with a hardware e-stop.

**One Nano does the chair, the vibration motor and the amp's on/off.** The transducers'
signal is audio from the PC, so they cost no Nano pins and no Nano CPU time, and the
vibration motor is a single PWM write. That leaves the 1 kHz motion loop undisturbed,
and puts every load on the 12 V supply under the one controller that can enforce the
shared current budget.

---

## 5. Effects and their default outputs

The effects stay the ones SC FFB FX has today; what's new is where each one can go.

| Effect | Default outputs |
|---|---|
| G-force stick resistance | sticks |
| Gunfire shake | sticks, transducers |
| Missile kick | sticks, transducers |
| Hits (energy/ballistic split on 5.0+) | sticks, transducers |
| Sustained hits | sticks, transducers |
| Crash / explosion | sticks, transducers, chair (jolt) |
| Stick shaker (5.0+) | sticks |
| G-force rumble | transducers, chair vibration motor |

---

## 6. Router: effect × output matrix

This replaces today's single global on/off per effect, so each effect can be toggled
separately for each haptic output.

```jsonc
"outputs": {
  "sticks":       {"type": "ffb_hid", "enabled": true},
  "simhub":       {"type": "udp_json", "enabled": true, "host": "127.0.0.1", "port": 20777},
  "arduino":      {"type": "serial", "enabled": false, "port": "COM5", "baud": 115200},
  "chair_pucks":  {"type": "audio", "enabled": true},
  "chair_vibe":   {"type": "chair", "enabled": true},
  "gimbal":       {"type": "chair", "enabled": true}
},
"routing": {
  //               output:   enabled, gain
  "gunfire":  {"sticks": [true, 1.0], "chair_pucks": [true, 0.8], "chair_vibe": [false, 0]},
  "crash":    {"sticks": [true, 1.0], "chair_pucks": [true, 1.0], "gimbal": [true, 0.3]},
  "gforce":   {"sticks": [true, 1.0], "chair_pucks": [false, 0],  "chair_vibe": [true, 0.4]}
}
```

- The GUI shows it as a grid: rows are effects, columns are outputs, and each cell has a
  checkbox and a gain slider. The current Effects column becomes the **master** column
  (global on/off and intensity), so a single click still turns an effect off everywhere.
- The gimbal only accepts **jolt-type** effects (crash, big hits) as short, limited
  position offsets. Vibration never goes to the gimbal motors.
- **Migration:** the existing flat keys (`haptic_udp_enabled`, `haptic_serial_*`,
  per-effect `*_enabled` / `*_intensity`) are converted once to the new structure on
  first load, with a backup of the old `config.json`.

### 6.1 Every haptic option can be switched off

Every effect, every output, and every piece of chair hardware has its own on/off. The
app runs correctly with any combination turned off or missing: sticks only, chair only,
pucks but no vibration motor, no current sensor, and so on. Three levels:

1. **Effect master switch** (the Effects column): the effect is off everywhere.
2. **Routing cell** (effect × output): off for that output only.
3. **Output / hardware switch**: the whole output or device is off, as if it weren't
   there.

**Each output and effect has one of four states, and the GUI shows which:**

| State | Meaning | In the GUI |
|---|---|---|
| **On** | Present, supported, switched on | Normal |
| **Off** | Switched off by you | Unticked; its routing cells keep their settings for when you switch it back on |
| **Not present** | Hardware not fitted or not detected (no FFB stick found, no chair controller on its COM port, `chair.pucks` set to 0) | Greyed, with the reason; no errors |
| **Not supported / not implemented** | The running game build doesn't send what it needs (stick shaker on 4.10.3), or the feature isn't built yet | Greyed, with "not sent by this build" or "planned" |

Switching anything off never needs a restart, and never leaves a device mid-effect.
Held shakes stop, the vibration motor ramps to zero, the gimbal eases to centre.

**Chair hardware switches** (`config.json`), each also in the GUI's chair panel. The app
sends them to the Nano, which ignores the pins of anything switched off:

```jsonc
"chair": {
  "enabled": true,              // the whole chair: off = gimbal, pucks and vibe all off
  "port": "COM6",
  "pitch_axis": true,           // a one-axis build works with either axis off
  "roll_axis": true,
  "limit_switches": {"pitch_back": true, "pitch_forward": true,
                     "roll_left": true, "roll_right": true},
  "current_sensor": true,       // ACS712 fitted (see "Without the current sensor" below)
  "estop_sense": true,          // A7 divider fitted
  "pucks": 2,                   // 0, 2 or 4: sets the amp reserve; 0 = amp off
  "amp_switch": "relay",        // "relay", "sdz" or "none" (amp always powered)
  "vibration_motor": true,
  "vibration_motor_a": 2.0      // rated current, for the budget before it's measured
},
"chair_power_cap_a": 9.0        // lowered automatically by trips; see CHAIR-HARDWARE.md
```

Firmware safety checks adapt to what's fitted:
- With a limit switch switched off, its angle cross-check and homing touch are skipped.
  The angle sensor's soft limits and the hard stops still apply.
- **Without the current sensor**, the budget can't measure the amp and vibration motor.
  The firmware then budgets from the wiper motors' own current sense plus the
  configured worst cases (amp reserve, `vibration_motor_a`), and starts from a lower
  cap of 8.0 A.
- An axis can't be switched off while its motor is moving. The firmware first eases it
  to centre, then disables its driver.

---

## 7. Outputs

| Output | Notes |
|---|---|
| Sticks (HID PID) | Existing `DeviceSet` + `EffectPlayer`, unchanged. |
| Chair transducers (PC audio) | New. The seat pucks play audio from the PC through the TPA3116 amp. The signal comes from SimHub's ShakeIt (fed by our UDP JSON channels), or later from an audio output in this app that synthesises each effect's waveform. |
| Chair vibration motor | New. Its level rides in the gimbal packet (§4.4); the Nano trims it under the power budget. |
| Transducers via Arduino | Existing line protocol. For other Arduino builds; the chair uses the two rows above. |
| Transducers via SimHub | Existing UDP JSON. SimHub's ShakeIt can use our channels as custom effects. |
| Chair gimbal | New (§4.4). |

---

## 8. Phases

Each phase ends working and committed. No phase changes the behaviour of an earlier
feature unless that's its purpose, and each is checked with the replay tool.

| Phase | Work | Done when |
|---|---|---|
| **1. Replay tool** | `tools/replay_sc.py` plays the `.bin` recordings through the decoder, G curve and effect engine on a simulated clock, and compares two code trees' outputs. | **Done.** |
| **2. Routing** | Router, config migration, effect × output grid in the GUI | Each effect can be toggled per output, with old configs migrated, and replays unchanged. |
| **3. Pilot input + chair (dry run)** | `pilot_input.py` axes, calibration wizard, `motion.py` cueing and safety, visualiser, gimbal protocol to a **simulated** controller | The chair silhouette moves correctly from stick input and G, with no hardware. |
| **4. Chair hardware** | Arduino gimbal sketch, homing, watchdog, e-stop wiring guide | Bench test with limits at ±5°, then raised step by step. |
| **5. Transducers** | Wiring guide, SimHub profile example | Routing matrix verified on real shakers. |

---

## 9. Open questions

1. **Chair:** the hardware is chosen ([CHAIR-HARDWARE.md](CHAIR-HARDWARE.md)). Still to
   measure on the built chair: usable travel, the sensor voltage range, and motor current
   at the current-sense pins.
2. **Dual-stick chair mapping:** which stick and axis is roll in your bindings (right
   stick X, or left stick X)? The config supports either; only the default needs picking.
3. **G direction:** when a patch sends the acceleration vector, switch the G term from
   "deepen the stick's lean" to true tilt coordination.
