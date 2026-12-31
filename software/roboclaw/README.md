# RoboClaw bench script

Sets up the motor controller over USB and tests the motors one step at a time. Written December 31, 2026, for stage 3 of the build plan.

**Status:** tested against a simulated RoboClaw only. It has not run on the real board yet.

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

Ctrl-C stops the motors. Every run is added to `roboclaw-results.txt`.

## Built-in limits

- No powered step starts until setup is done, the battery is between 10.2 and 13.0V, no fault is showing, and you confirm the wheels are up
- Full power and speed control start only after a slow pulse shows both encoders counting the right way
- Speed control cuts out if a wheel goes the wrong way or runs away

## Files

- `roboclaw.py`: the driver. The car's own motor code can reuse it
- `roboclaw_bench.py`: the steps above
- `fake_roboclaw.py`, `test_roboclaw.py`: the simulator and its tests (`python3 -m pytest`)
