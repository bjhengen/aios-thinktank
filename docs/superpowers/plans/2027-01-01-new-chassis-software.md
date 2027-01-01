# New-chassis software plan

**Goal:** run the existing Python car program on the new two-wheel chassis, safely enough for a slow first drive.

**Spec:** [the hand-off](../../2026-12-31-claude-code-handoff.md), as changed by Brian's approval on January 1, 2027.
The changes are written into the rules below.

**Out of scope:** the Rust version, the arm, the IMU, and turning by a set number of degrees.

## Rules

1. **Speed.** 0.25 m/s is a hard limit. One number in `shared/drive_config.py` sets what a command speed of 255 means.
2. **No endless moves.** `duration_ms = 0` still means "until the next command", but the Pi ends every move at 2 seconds.
3. **Lockout.** An e-stop, lost USB or a motor fault locks the car. No command clears it. Brian has to stop the
   program on the Pi and start it again.
4. **Motor faults** are a wheel that doesn't turn, turns the wrong way, or turns much too fast, and any fault the
   RoboClaw reports.
5. **Stop and look.** The car sends one picture, waits for the answer to that picture, moves, stops, and repeats.
   An answer to an older picture is thrown away.
6. **Manual mode** sends commands with no picture. They act at once, and a newer one replaces the current move.
7. **Sensors are judged by direction.** The car won't move toward something close or toward a sensor that isn't
   answering. Forward uses the front three, backward uses the rear two, a curve adds the side it curves toward, and
   turning in place uses all seven. Something touching the front must still let the car back away.
8. **RoboClaw port timeout** is 0.05 s, so a stop waits at most about 0.15 s behind a failed read.
9. **"Go to" is off.** It replays recorded moves without looking.
10. **`software/roboclaw/` doesn't change,** so the car runs the same driver that gets bench-tested.
11. **No merge to `main`** until the RoboClaw bench tests pass. **Nothing touches the Pi** until Brian says the old car
    has been filmed. `main` is tagged `old-car`.

## Design

| Piece | File | Job |
|---|---|---|
| Numbers | `shared/drive_config.py` | Wheel sizes, the speed limit, the 2 s cap, stop distances, turn times |
| Direction rules | `shared/obstacles.py` | Which sensors matter for a motion, and how close is too close |
| Messages | `shared/protocol.py` | Seven distances and a picture number going up, a picture number coming back |
| Motor thread | `pi/motor_controller.py` | The only code that talks to the RoboClaw. Others ask it to move or stop |
| Wheel check | `pi/wheel_watch.py` | Compares the encoder counts with what was asked |
| Simulated board | `pi/sim_roboclaw.py` | The RoboClaw simulator running in real time, for `--simulate` and tests |
| Sensors | `pi/ultrasonic_sensors.py` | One thread reads all seven, the ones facing the motion first |
| Main loop | `pi/car_hardware.py` | Stop and look, manual mode, lockout, clean shutdown |
| Server | `server/` | Answers each picture once, calculated turn times, new prompt, new map file |

The motor thread asks the sensor rules before every drive message, about 20 times a second. That replaces the old
watchdog thread and `_last_command`, which could check the wrong move.

Both message formats get a new version number. An old car connecting to the new server is turned away, so neither side
can misread the other.

## Tasks

Each task is tests first, then code, then a commit.

- [x] **1. Shared numbers, direction rules and messages.** `tests/test_drive_config.py`, `tests/test_obstacles.py`,
  `tests/test_protocol.py`
- [x] **2. Motor controller.** `tests/test_wheel_watch.py`, `tests/test_motor_controller.py`. Covers the hand-off's
  motor tests, rules 1 to 4, and rule 8
- [x] **3. Sensors and pins.** `tests/test_ultrasonic_sensors.py`. Includes a guided check,
  `python3 -m pi.ultrasonic_sensors --check`, that tests two assumptions on the real HC-SR04s: a working sensor
  always answers, and something touching it reads as close
- [x] **4. Main loop and network client.** `tests/test_network_client.py`, `tests/test_car_hardware.py`. Covers rules 5
  to 7, Ctrl-C and SIGTERM
- [x] **5. Server.** `tests/test_server_control.py`, `tests/test_command_generator.py`, and a run of the real server
  loop against the simulated car
- [x] **6. Docs.** Wiring guide, first-drive checklist, and warnings on the old wiring and the Rust version
- [ ] **7. Fresh review** of the whole branch, then fixes
