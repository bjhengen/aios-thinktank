# RoboClaw bench script

Sets up the motor controller over USB and tests the motors one step at a time. Written December 31, 2026, for stage 3 of the build plan.

**Status:** every step has passed on the real board (RoboClaw 2x7A, firmware v4.4.8, January 1, 2027). The simulator now copies the faults that board showed.

## Before the first run

- RoboClaw wired as in stage 3 of `robotcar/2026-12-28-build-plan.md`
- Pack fully charged, both wheels off the table, e-stop in reach
- Micro-B **data** cable from the RoboClaw to the Mac. The board gets its power from the pack, not from USB
- Copy this folder onto the Mac itself (not the shared drive), then in that folder, once: `python3 -m venv .venv && .venv/bin/pip install pyserial`

## Steps, in order

Run each with `.venv/bin/python roboclaw_bench.py STEP`

| Step | What it does | Wheels move? |
|---|---|---|
| `check` | Reads everything, changes nothing | No |
| `setup` | Shows the safety settings it wants, asks, writes and saves them | No |
| `check` | Again, after switching the power off and on | No |
| `hand` | You turn each wheel; it checks the encoders | By hand |
| `spin` | Each wheel at 15% power; says which wires to swap if any are wrong | Slowly |
| `estop` | You press the button while the wheels turn | Slowly |
| `silence` | The script goes quiet; the RoboClaw must stop by itself | Slowly |
| `top` | Measures top speed, one wheel at a time | **Full power** |
| `speed` | Holds set speeds, forward and reverse | Up to about half speed |

Two more checks, run the same way without a step name. Do `stops` before `top`:

| Script | What it does | Wheels move? |
|---|---|---|
| `roboclaw_stops.py` | Sudden stops from 20 to 80% power. Each wheel must turn, lose power and stop | Up to 80% power |
| `roboclaw_starts.py` | 30 slow starts from rest. Counts how many worked | Up to about a third of full speed |

For finding faults: `roboclaw_status.py` only reads, and `roboclaw_trace.py` records both motors while each one turns slowly.

Ctrl-C stops the motors. The power switch always does. Every run is added to `roboclaw-results.txt`.

## Built-in limits

- No powered step starts until setup is done, the battery is between 10.2 and 13.0V, no fault is showing, and you confirm the wheels are up
- Full power and speed control start only after a slow pulse shows both encoders counting the right way
- Speed control cuts out if a wheel goes the wrong way or runs away

## What the real board taught us

- **The braking limit must never be 0.** At 0 the board accepts a stop and keeps the power on. `stop()` now checks that the power really reached 0
- **Both current limits stay at the factory 15A.** The board misreads the current at low power, up to 22A on a free wheel. With a 5A limit it sometimes held a motor still. The motors can't draw more than 5.5A
- **E-stop mode is 0xC1** on firmware 4.3 and newer. 0x81 comes from older manuals and does nothing
- **Current errors and braking-limit warnings are normal** during starts and stops. They are false readings, so they are warnings here, not faults
- **The first status reading after power-on shows old alarms.** Reading it once clears them

## Files

- `roboclaw.py`: the driver. The car's own motor code can reuse it
- `roboclaw_bench.py`: the steps above
- `roboclaw_stops.py`, `roboclaw_starts.py`, `roboclaw_status.py`, `roboclaw_trace.py`: described above
- `fake_roboclaw.py` and the `test_*.py` files: the simulator and its tests (`python3 -m pytest`)
