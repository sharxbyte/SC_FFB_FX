# Motion chair and seat haptics: hardware and wiring

This covers the physical chair: the 2-axis gimbal (pitch and roll), the seat
transducers, the vibration motor, and the single 12 V supply that runs all of them.
It lists parts, wiring, the Arduino pin map, sensors, the power budget, safety
hardware and calibration. How the software drives it (motion cueing, the serial
protocol, the safety layers in the app) is in [DESIGN.md](DESIGN.md) §4.

> **Safety first.** This chair moves a person with two motors that can't easily be
> back-driven. Build the e-stop and the hard stops before the first power-on. Test with
> nobody in the seat and the travel limits set to ±5°.

---

## The chair this was designed for

A home-built chair, not a kit. From the floor up:

1. **Base frame (welded steel, fixed).** The base is 3.5" angle iron, flange out, with
   chamfered corners. Uprights of 1" angle iron rise from it, and two more 1" angle iron
   cross beams bridge the two sides at the top, spaced the chair's width apart.
2. **Slide rails (aluminium extrusion, fixed).** On top of the cross beams, two pieces
   of 1" aluminium extrusion per side, at 90° to the beams, form a rectangle. The longer
   piece spans the gap between the beams. The shorter one is a spacer, there so the seat
   slide can be mounted.
3. **Seat slide (salvaged).** The slide from a Mazda Miata driver's seat. Holes drilled
   in its base bolt it to the extrusion with T-nuts and bolts. It's mounted to the
   frame, **not** under the seat.
4. **Gimbal (welded, sliding).** The welded gimbal assembly sits on the slide. It
   pivots on a vehicle **universal joint** in hand-forged bearing blocks. The joint's
   cross gives both axes, pitch and roll, through one shared centre point.
5. **Motors (sliding).** Two 12 V wiper motors, one per axis, bolted to the gimbal
   frame through aluminium extrusion. They have to ride on the gimbal, because the
   linkages that drive it must slide with it.
6. **Seat sub-frame (aluminium extrusion, tilting).** The Miata seat sits on its own
   extrusion frame, which also carries the **joystick mounts**. That frame is bolted to
   the top of the gimbal.

So the slide moves the **whole gimbal, seat and sticks as one unit**. That lets the
chair roll back out of a wrap-around desk or simpit, and the balance doesn't change
when it does. The sticks tilt with the seat, so they stay where your hands are at any
chair angle.

**Exact dimensions depend on your own seat, sticks, desk or simpit,** so they aren't
given here. Fit the frame to your own hardware and furniture.

What that means for the rest of this guide:

- **One pivot point.** Both axes turn about the U-joint's centre. So that centre is the
  point to balance the seat, the stick mounts and the pilot around (see
  [Balance the seat](#mechanical-balance-the-seat)).
- **Each angle sensor reads one hinge of the cross.** One hinge is between the cross and
  the base yoke; the other is between the cross and the seat yoke. See
  [Angle sensors](#angle-hw-484-one-per-axis).
- **Lock the slide before arming.** An unlatched slide lets the whole gimbal shift fore
  and aft under motion. Don't slide the chair in or out while it's armed.
- **Secure every cable and wire.** Motor and sensor wires, stick USB cables, and the
  transducer and vibration-motor leads all get fixed along the frame with cable mounts,
  zip ties and sleeving. Nothing hangs loose where the gimbal, linkages or slide could
  tangle, snag, catch or shear it.
  - Leave a service loop wherever a cable crosses a moving joint: the tilt, and the
    slide between the fixed base and the sliding gimbal.
  - Fix the cable firmly on both sides of each loop, so the loop is the only part that
    moves.
  - Move the chair through full tilt and full slide by hand, before power-on, and watch
    every loop.
- **The U-joint has its own end of travel,** where the yokes meet the cross. The hard
  stops must sit well inside it, so the joint itself is never the stop.
- **Check the desk clearance at full tilt.** The sticks and the seat sweep further than
  they look when the chair tilts. Check that nothing hits the desk or simpit at the
  hard stops, with the slide pushed fully in.
- **Steel and aluminium are bolted, not welded,** where they meet. Motor reversals and
  transducer vibration loosen bolts over time, so use nylock nuts or thread locker on
  every moving joint, and check them now and then.
- **Forged bearing blocks may have some play.** The angle sensors sit at the pivot (not
  on the motors), so linkage play doesn't fool them. Play in the bearings themselves can
  still make an axis knock when it reverses. If the firmware's tuning shows chatter
  around centre, check the bearings before raising gains.

---

## Parts

| Part | Qty | Notes |
|---|---|---|
| 12 V windshield wiper motor | 2 | One for pitch, one for roll. The worm gear holds position when unpowered. Running draw is about 2–4 A each, with a short surge on start-up and reversal. |
| BTS7960 H-bridge module (43 A, 6–27 V) | 2 | One per wiper motor. Reversible. |
| TPA3116D2 dual-channel amp board (Clyxgs, 12–26 V) | 1 | Drives the transducers. Runs from the same 12 V supply. |
| Dayton Audio TT25-16 puck transducer (16 Ω) | 2, later 4 | Seat bass shakers. They all play the same signal. |
| R555 brushed vibration motor, 12 V, eccentric mass | 1 | Seat rumble, rated 2 A. Switched by a MOSFET module. |
| MOSFET switch module, **logic-level** (e.g. AOD4184/D4184 based) | 1 | Drives the vibration motor from a Nano PWM pin. Avoid IRF520 modules: 5 V from the Nano doesn't fully switch them on. |
| Schottky diode, 3 A (1N5822 or similar) | 1 | Flyback diode across the vibration motor, if the MOSFET module doesn't have one. |
| ACS712 current sensor module, 20 A version | 1 | Measures the **whole** supply current, in the 12 V line before it splits to the loads. |
| 5 V relay module (1 channel) | 1 | Switches the amp's 12 V feed on and off. Only needed if the amp board doesn't expose the TPA3116's shutdown (`SDZ`) pin. |
| 12 V 10 A (120 W) power supply | 1 | Runs everything above. The firmware holds the total under 10 A (see [Power budget](#power-budget-everything-stays-under-10-a)). |
| Arduino Nano | 1 | Controls the chair, the vibration motor and the amp's on/off. The transducers' audio comes from the PC. |
| HW-484 Hall sensor module (49E linear Hall + LM393) | 2 | Angle sensor, one per axis. **Only the AO pin is used.** |
| A3144 Hall switch module (on-board pull-up + LED) | 4 | Limit switches, one just inside each hard stop. |
| Neodymium magnets | 2 per angle sensor + 1 per limit switch | Small disc magnets. |
| Mushroom e-stop switch, rated ≥ 15 A DC | 1 | In the 12 V supply line, ahead of everything. |
| Electrolytic capacitor, 4700 µF, 25 V or higher | 1 | Across the 12 V bus, at the BTS7960 drivers. |
| 10 kΩ resistor | 5 | Pull-downs on A0 and A1; current-sense RC filters on A2 and A3; bottom of the e-stop sense divider (A7). |
| 33 kΩ resistor | 1 | Top of the e-stop sense divider (A7). |
| 0.1 µF ceramic capacitor | 2 | Current-sense RC filters (A2, A3 to GND). |
| Fuse 15 A + holder | 1 | In the 12 V line, next to the supply. |
| 3.5 mm audio cable; ground-loop isolator (optional) | 1 each | From the PC's audio output to the amp input. Add the isolator only if you hear hum. |
| Wire | — | 14–16 AWG for 12 V, ground and motor runs. 18 AWG for speaker wire. Twisted pairs for sensor runs. |

---

## Power and grounds

```
                                             ┌──[ACS712]── 12 V bus ─┬── B+ pitch BTS7960
 12 V PSU (+) ──[15 A fuse]──[E-STOP]────────┘   (total     (+)      ├── B+ roll BTS7960
                                                  current)           ├── 4700 µF (+)
                                                                     ├── amp +12 V   (via relay if used)
                                                                     ├── vibration motor (+)
                                                                     └── 33 kΩ ─┬─ A7 (e-stop sense)
                                                                                10 kΩ
                                                                                 │
 12 V PSU (−) ════ ground bus ═══╤═══ B− pitch BTS7960 ═══╤═══ B− roll BTS7960    GND
                                 ├─── 4700 µF (−)          ├─── amp GND
                                 ├─── MOSFET module GND    │   (vibration motor (−) returns
                                 │                         │    through the MOSFET)
                                 └─── Nano GND  (one wire; sensors ground at the Nano)
 PC USB ──────────────────────────── Nano (powers the Nano, sensors, ACS712 and relay coil)
 PC audio out ──[isolator, optional]── amp input (L and R)
```

**Shared wiring (this is where you save effort and I/O):**
- **One ground bus for all the power loads.** The two drivers, the amp, the MOSFET module
  and the capacitor all return to a single thick bus (a bus bar or terminal strip) at PSU
  (−). Run each load's ground to the bus separately rather than daisy-chaining through
  another load. Otherwise one motor's current shifts another device's ground.
- **The Nano's ground joins the bus with one wire.** All the sensors (HW-484, A3144,
  ACS712) ground at the **Nano**, not at the bus. That keeps motor current out of the
  sensor ground, where it would show up as false angle and current readings. The
  BTS7960 logic `GND` pins also go to the Nano.
- **One current sensor for the whole supply.** The ACS712 sits in the 12 V line before
  it splits, so one analog pin measures everything: both motors, the amp and the
  vibration motor. The drivers' own current-sense pins still say which wiper motor is
  drawing what.
- **One audio signal for all transducers.** The pucks don't need separate control, so
  both amp channels carry the same signal and no Nano pins are spent on them.

**Rules:**
- **The e-stop cuts the 12 V line ahead of everything**, so it works even if the Nano or
  the PC hangs. The worm-gear motors then hold where they are, and the amp and
  vibration motor stop.
- **Don't power the Nano from the 12 V supply.** USB keeps motor noise off its
  regulator.
- **The e-stop sense (A7)** lets the firmware tell that the e-stop was pressed. It then
  disarms, so the chair doesn't jump when power comes back. The 33 kΩ / 10 kΩ divider
  turns 12 V into about 2.8 V.
- Keep the 12 V, ground and motor wires short and twisted, and route them away from the
  sensor wires.

---

## Arduino Nano pin map

| Pin | Use | Notes |
|---|---|---|
| D0, D1 | USB serial to the PC | Reserved. |
| D2 | Limit: pitch, back end | A3144 OUT, LOW = triggered |
| D3 | Roll driver `RPWM` | Timer2, about 31 kHz |
| D4 | Limit: pitch, forward end | A3144 OUT |
| D5 | Vibration motor PWM | To the MOSFET module's signal input. Timer0, about 980 Hz, which is fine for a brushed motor. |
| D6 | **Free** | PWM-capable (Timer0). A second vibration motor later. |
| D7 | Pitch driver enable (`R_EN` + `L_EN`) | LOW = motor off |
| D8 | Roll driver enable (`R_EN` + `L_EN`) | LOW = motor off |
| D9 | Pitch driver `RPWM` | Timer1, about 31 kHz |
| D10 | Pitch driver `LPWM` | Timer1 |
| D11 | Roll driver `LPWM` | Timer2 |
| D12 | Limit: roll, left end | A3144 OUT |
| D13 | **Free** | Has the on-board LED, which blinks during reset, so don't use it for anything that must stay off. Status LED. |
| A0 | Pitch angle (HW-484 AO) | + 10 kΩ to GND |
| A1 | Roll angle (HW-484 AO) | + 10 kΩ to GND |
| A2 | Pitch motor current (BTS7960 `R_IS`+`L_IS`) | 10 kΩ series + 0.1 µF to GND |
| A3 | Roll motor current (BTS7960 `R_IS`+`L_IS`) | 10 kΩ series + 0.1 µF to GND |
| A4 | Limit: roll, right end | A3144 OUT, used as a digital input |
| A5 | Amp enable | To the relay module input (or the amp's `SDZ` pin). LOW = amp off. |
| A6 | Total supply current (ACS712 OUT) | Analog-only pin |
| A7 | E-stop sense (12 V bus divider) | Analog-only pin |

Every pin the chair needs has a place, with D6 and D13 still free. If you run short
later, D7 and D8 can share one enable pin, since any fault disables both drivers
anyway.

The two motor drivers can't share their PWM pins: each needs its own direction and
speed, so `RPWM`/`LPWM` stay separate.

---

## Motors (pitch and roll)

Wiper motors usually have 4–5 wires: common, low speed, high speed and the park switch.
**Use common and low speed only**, and leave high speed and the park-switch wires
insulated and unconnected. Identify them with a bench test first: 12 V briefly across
each pair, with no load.

### BTS7960 → Nano

Each driver has two half-bridges. A PWM signal on `RPWM` turns the motor one way, and
one on `LPWM` turns it the other way. **The firmware never drives both at once.**

| BTS7960 pin | Pitch driver | Roll driver |
|---|---|---|
| `VCC` | Nano 5V | Nano 5V |
| `GND` | Nano GND | Nano GND |
| `R_EN` + `L_EN` (tied together) | D7 | D8 |
| `RPWM` | D9 | D3 |
| `LPWM` | D10 | D11 |
| `R_IS` + `L_IS` (tied together) | A2 (via RC filter) | A3 (via RC filter) |
| `B+` / `B−` | 12 V bus / ground bus | 12 V bus / ground bus |
| `M+` / `M−` | pitch motor | roll motor |

- Swapping a motor's two wires on `M+`/`M−` reverses that axis. The direction can also
  be flipped in firmware.
- Only one half-bridge drives at a time, so tying the two current-sense pins together
  gives one reading of the motor current.
- The enable pins stay LOW (motor off) until the app arms the chair, and drop on any
  fault.

---

## Transducers (TT25-16 pucks) and amp

The pucks are driven by the TPA3116D2 amp, which gets an audio signal from the PC. That
signal comes from SimHub's ShakeIt bass-shaker output, or later from this app's own
audio output. All pucks play the same signal.

**Wiring the pucks:**

| Pucks | Left channel | Right channel | Load per channel |
|---|---|---|---|
| 2 | 1 puck | 1 puck | 16 Ω |
| 4 | 2 pucks **in parallel** | 2 pucks **in parallel** | 8 Ω |

- Keep each puck's polarity consistent (+ to +), so pucks on the same channel push
  together.
- Don't wire pucks in series: four in series is 64 Ω and gets very little power at 12 V.
- Feed the same mono signal to both amp inputs. A plain 3.5 mm stereo cable from a mono
  source, or a stereo source with left and right identical, does this. Keeping two
  channels leaves room to split left/right seat effects later.
- **At 12 V the amp can't overdrive the pucks:** about 4 W per channel into 16 Ω, or
  about 7 W into 8 Ω (3.5 W per puck). That's within the TT25-16's rating. Start with
  the amp's volume knob around half and raise it to taste.

**Amp on/off (A5):** the amp is off until the app arms the chair, and switches off on any
fault or e-stop.
- If the board has a pad or header for the TPA3116's `SDZ` (shutdown) pin, wire A5 to it
  directly: LOW = shut down. No relay is needed.
- Otherwise, put a 5 V relay module in the amp's +12 V feed and drive it from A5.

**Hum:** the PC's ground reaches the 12 V ground through both USB and the audio cable,
which can form a ground loop. If you hear hum from the pucks, add a ground-loop isolator
on the audio cable.

---

## Vibration motor (R555)

| Connection | To |
|---|---|
| Motor (+) | 12 V bus |
| Motor (−) | MOSFET module output (−) |
| MOSFET module `GND` (power) | Ground bus |
| MOSFET module signal / `PWM` | D5 |
| MOSFET module signal `GND` | Nano GND |
| Schottky diode | Across the motor: stripe (cathode) to motor (+) |

- Rated 2 A at 12 V. The MOSFET module and the 3 A diode both handle that with room to
  spare.
- PWM on D5 sets the rumble strength. A brushed eccentric motor needs a minimum duty to
  start turning. The firmware gives it a short starting push, then settles at the asked
  level. That push is a current surge, so it counts in the power budget like a wiper
  motor's start-up.
- Mount it firmly to the seat frame, with its masses clear of wires.

---

## Sensors

### Angle: HW-484 (one per axis)

| HW-484 pin | Pitch | Roll |
|---|---|---|
| `+` | Nano 5V | Nano 5V |
| `G` | Nano GND | Nano GND |
| `AO` | A0 (+ 10 kΩ to GND) | A1 (+ 10 kΩ to GND) |
| `DO` | not connected | not connected |

The pot on the board only sets the `DO` comparator threshold, so leave it alone.

**Mounting:**
- Put each sensor on its own axis's pivot, **not** on the motor shaft, so that gear
  backlash and linkage play don't show up as angle error.
- Mount two magnets on a small arc fixed to the pivot shaft. One faces the sensor with
  its **N** pole and sits on one side of centre; the other faces it with **S** and sits on
  the other side. Fix the sensor to the frame that the pivot turns against, between them.
- As the axis turns, `AO` sweeps smoothly from low to high. It rests near 2.5 V when the
  field is balanced.
- **Set the spacing so `AO` stays between about 1 V and 4 V over the full travel,
  including the hard stops.** If it reaches the ends (about 0.8 V or 4.2 V), the magnets
  are too close and the sensor saturates. The chair would then lose its position near
  the ends.
- **On a U-joint pivot, give each hinge of the cross its own sensor.** Fix one sensor
  to the base yoke, with its magnets on the cross: that reads the first axis. Fix the
  other to the seat yoke, with its magnets on the cross's other arm: that reads the
  second. Each sensor then measures only its own hinge, whatever the other axis is doing.
  The second hinge tilts with the first, so route its wires with enough slack for the
  full travel of both axes.
- Keep sensors and their wires at least 10 cm from the wiper motors, the vibration motor
  and the pucks (all contain strong magnets), and from the 12 V and speaker leads. Use
  twisted pairs for `AO`/`GND`.

The 10 kΩ pull-downs make a broken or unplugged sensor wire read 0 V, which the
firmware catches as a fault, instead of a floating input that could look like a real
angle.

### Limits: A3144 (four)

| Switch | Nano pin |
|---|---|
| Pitch, back end | D2 |
| Pitch, forward end | D4 |
| Roll, left end | D12 |
| Roll, right end | A4 (used as a digital input) |

Wire each module's `VCC` to 5V, `GND` to Nano GND and `OUT` (`DO`) to its pin. The
modules already have a pull-up, so no resistor is needed.

**Mounting:**
- Put each switch just inside its hard stop, beyond the soft limit, with a magnet on the
  moving frame that passes over it near the end of travel.
- **The A3144 responds only to a south pole**, so face the magnet's S side toward it.
- The output goes LOW and the module's LED lights when the magnet is close. Use the LED
  to adjust the trigger point by hand before powering the motors.

The firmware stops driving toward a limit as soon as its switch reads LOW. The switches
are a backup to the soft limits the firmware enforces from the angle sensors, and the
hard stops are the last resort.

### Supply current: ACS712 (20 A)

`VCC` to Nano 5V, `GND` to Nano GND, `OUT` to A6. Its two big terminals go in series in
the 12 V line, after the e-stop and before the split. With no current the output sits at
about 2.5 V, and it rises 100 mV per amp, so 10 A reads about 3.5 V. The firmware
averages it over a few milliseconds, because the raw output is noisy.

---

## Mechanical: balance the seat

**Before tuning anything with a person in the seat, balance the chair so the combined
centre of gravity of seat and pilot sits close to both pivot axes.**

A balanced chair means the motors only accelerate and decelerate the seat. They don't
hold your weight up, which keeps current, heat and wear low and makes the motion crisp.
An unbalanced chair makes one direction sluggish and the other overshoot.

With a U-joint pivot, both axes balance around the joint's centre:

- **Pitch:** sit in the chair with the motors disconnected or switched off. It should
  tip slowly or stay put, not fall to one end. If it falls, move the seat on its
  sub-frame (the extrusion's slots make that easy), or add weight low on the front or
  back, until it doesn't. The sticks are part of the tilting load, so balance with them
  mounted. Recheck when someone of a different size sits in it. The slide doesn't
  affect balance, because it moves the pivot along with the seat.
- **Roll:** a car seat is close to symmetrical, but the stick mounts, the amp and the
  vibration motor may not be. Mount the heavy parts on the centreline, or balance them
  side to side.
- **Height:** the closer the combined centre of gravity is to the joint's height, the
  less the motors work at large angles. Too far above the joint, the chair tries to tip
  over at the ends of travel. Too far below, it swings back toward centre like a
  pendulum.

The hard stops stay as the final mechanical limit. The firmware's soft limits sit
several degrees inside them, so the motors never drive into the stops in normal use.

---

## Firmware behaviour (summary)

Full details are in [DESIGN.md](DESIGN.md) §4.3–4.4. In short:

- **Power-up:** motors disabled, amp off, vibration off. Homing runs only after the app
  arms the chair. Each axis moves slowly toward each limit, confirms the A3144
  triggers, records that angle, then returns to centre.
- **Running (about 1 kHz):**
  1. Read the angles, both motor currents and the total supply current.
  2. Run a PID toward the target from the PC.
  3. Clamp the target to the soft limits.
  4. Limit slew rate and PWM, and fit everything inside the power budget (below).
  5. Cut out on overcurrent.
- **Watchdog:** no valid packet from the PC for 250 ms → ease slowly back to centre,
  then hold, with the vibration motor off.
- **Faults → wiper motors, amp and vibration motor off immediately** (the worm gears
  hold the seat where it is):
  - an angle reading below about 0.5 V or above 4.5 V (broken wire, missing sensor,
    saturated magnet);
  - an angle that jumps further between readings than the motor could physically move;
  - a limit switch that disagrees with the angle: it triggers nowhere near its end, or
    the angle passes the point recorded at homing without it triggering;
  - overcurrent (below). This one **recovers by itself**: see
    [Trip recovery](#trip-recovery-and-the-self-lowering-cap);
  - the e-stop pressed (A7 reads no 12 V).

  Every other fault needs the app to re-arm the chair.

### Power budget: everything stays under 10 A

Everything on the 12 V supply shares one budget: both wiper motors, the amp driving the
pucks, and the vibration motor. The ACS712 measures their combined current.

| Limit | Default | What happens |
|---|---|---|
| Supply rating | 10 A | The hard ceiling. |
| **Hard trip** | 9.8 A total for more than 50 ms | Everything off, then [trip recovery](#trip-recovery-and-the-self-lowering-cap). Also: one wiper motor drawing stall current for more than 250 ms (a jammed axis). |
| **Regulated total ("the cap")** | 9.0 A, lowered 10% by each trip | The firmware keeps the measured total at or under this. |

**Where the current goes:**

| Load | Worst case at 12 V | How it's kept in budget |
|---|---|---|
| Amp + pucks | about 0.8 A with 2 pucks, about 1.5 A with 4 (the amp at full output) | **Reserved.** The audio comes from the PC, so the Nano can't trim it quickly. Instead, the budget always sets aside the amp's worst case, set by how many pucks are fitted. The amp physically can't draw more at 12 V. |
| Vibration motor (R555) | 2 A rated, more for a moment at start | **Trimmed instantly.** The Nano sets its PWM directly, so it can reduce it in the same millisecond. |
| Wiper motors | 2–4 A each running, more for a moment at start and reversal | **Get whatever is left**, regulated as below. |

So the wiper motors' share is: `9.0 A − amp reserve − vibration motor (measured)`.

| Pucks | Amp reserve | Wipers, vibration motor at full (2 A) | Wipers, vibration motor trimmed to 0 |
|---|---|---|---|
| 2 | 0.8 A | 6.2 A | 8.2 A |
| 4 | 1.5 A | 5.5 A | 7.5 A |

Two moving wiper motors draw 4–8 A, so the vibration motor's 2 A is the swing that
matters. When the wipers need more than their share, the vibration motor is trimmed
first (measure 3 below), giving them up to the right-hand column. A balanced seat
mostly runs well inside the left-hand column.

**Three measures keep start-up and reversal surges inside that share** (all in the 1 kHz
loop):

1. **Soft start, never a hard reversal.** A DC motor draws the most current before it's
   turning, because it has no back-EMF yet. So PWM duty changes by at most a fixed step
   per millisecond. A reversal ramps down to zero, pauses about 5 ms, then ramps up the
   other way.
2. **Stagger: only one surge at a time.** A motor counts as "surging" from the moment it
   starts or reverses until its current drops back toward running level (or 150 ms,
   whichever is first). This applies to the vibration motor's starting push too. While
   one motor is surging, the others keep running, but none of them may start or
   reverse. The wait is at most a few tens of milliseconds, which you won't feel. If two
   want to go in the same millisecond, the wiper axis with the larger position error
   goes first and the vibration motor goes last.
3. **Measured limit, with priorities.** Every cycle, the firmware compares the measured
   total with 9.0 A:
   - near the limit, motors that are ramping up hold their duty instead of raising it;
   - over the limit, the **vibration motor is trimmed first**, then the wiper motors are
     scaled back in proportion, until the total is under again.

   Rumble is what gives way, because a slightly weaker rumble goes unnoticed while motion
   that lags the game doesn't.

Because the limit uses the measured total, anything unexpected still counts: more pucks
than configured, a stiff axis, a cold motor. The reserve and the stagger keep you from
reaching the hard trip; the measured limit catches what they miss.

**What you'll notice:** almost nothing. Starts and reversals are rounded off by a few
tens of milliseconds. When everything goes hard at once, the motors take turns starting
by a moment, and the rumble eases slightly.

**Supporting hardware:**
- The RC filters on A2/A3 smooth the BTS7960 current-sense output, which pulses at the
  31 kHz PWM rate.
- The 4700 µF capacitor supplies the very short spikes, under a millisecond, before the
  loop reacts. The supply only sees the averaged current.

### Trip recovery and the self-lowering cap

A hard trip means the regulated cap wasn't enough for this chair, this load and this
supply. So the chair recovers by itself, but with a lower cap, and it keeps that cap.

**After a trip:**

1. **Everything off for 2 s.** Wiper drivers disabled (the worm gears hold the seat),
   amp off, vibration motor off.
2. **Check the idle draw.** With everything off, the total should be close to zero. If
   it's above 0.5 A, something is drawing current that shouldn't be (a short, a stuck
   driver). The chair stays off with a fault that needs you to re-arm it.
3. **Lower the cap to 90% of its current value:** 9.0 A → 8.1 A → 7.3 A, and so on.
4. **Bring each load back one at a time, in this order: pitch, roll, amp, vibration
   motor.**
   - After each one comes back, watch the total for 500 ms. It must stay under the new
     cap.
   - The wiper motors come back with a slow soft start and ease toward the current target
     over about a second, so the seat doesn't jump to where the game has moved on to.
   - Only then does the next load start.
5. **If the total hits the cap again during step 4, or the chair trips again before it's
   stable,** that counts as another trip: back to step 1, and the cap drops another 10%.
6. **Stable** means 60 s of normal running without a trip. From then on the cap stays
   where it is.

**Floor:** the cap never goes below 5.0 A, half the supply. If it would, the chair
stays off and the app tells you why. A chair that can't run on half the supply has a
mechanical or wiring problem, and lowering the cap further won't fix it.

**The cap is kept.** The Nano stores it in EEPROM. The app records it in `config.json`,
with a short note for each trip:

```jsonc
"chair_power_cap_a": 7.3,
"_chair_power_note": "2027-01-14 21:32:07 trip: 9.86 A peak (cap 8.1 A); recovered at 7.3 A, stable after 64 s",
"chair_power_events": [
  "2027-01-14 21:31:40 trip: 9.91 A peak (cap 9.0 A); cap -> 8.1 A, tripped again on re-enabling roll",
  "2027-01-14 21:32:07 trip: 9.86 A peak (cap 8.1 A); recovered at 7.3 A, stable after 64 s"
]
```

`_chair_power_note` is always the latest event. `chair_power_events` keeps the last 20.
Each note gives the time, the peak draw, the cap in force at the time, and the
resolution: the new cap, and either how long it took to stabilise or which load tripped
it again. The GUI shows the cap and the latest note.

To go back to 9.0 A after fixing the cause (rebalancing the seat, freeing a stiff axis),
press **Reset power cap** in the GUI, or set `chair_power_cap_a` back to `9.0`. You
can also lower it by hand at any time.

---

## Calibration (done from the app)

1. With the motors **disabled**, move each axis by hand. The app's calibration screen
   shows the live `AO` voltage. Check it stays within 1–4 V end to end, and adjust the
   magnet spacing if it doesn't.
2. Hold each axis at level and record **centre**.
3. Move each axis to each end and record the reading at each soft limit, a few degrees
   before the hard stop.
4. The app sends these to the Nano, which stores them in EEPROM.
5. **Current readings**, with a multimeter on its 10 A range in the main 12 V line:
   1. With everything off, record the ACS712's zero.
   2. Run each wiper motor unloaded at a few fixed duty levels from the calibration
      screen, and enter the meter's readings. The app fits the ACS712 scale and each
      BTS7960's current-sense scale; their accuracy varies from board to board.
   3. Run the vibration motor at full and enter its current.
   4. Set the number of pucks (2 or 4), which sets the amp reserve.
6. First powered test: empty seat, ±5° travel, low gains, amp and vibration off. Watch
   the app's total-current readout during fast reversals; it should stay under 9 A.
   Then turn on the vibration motor and the pucks and repeat. Then add weight. Raise
   travel only after the empty-seat and weighted runs both behave.
