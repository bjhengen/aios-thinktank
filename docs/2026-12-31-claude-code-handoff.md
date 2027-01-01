> **Saved in the repo January 1, 2027.** This is the Claude chat's hand-off as written. The software was built
> from it with the changes Brian approved, listed in
> [the plan](superpowers/plans/2027-01-01-new-chassis-software.md). One point below was wrong: after an e-stop,
> lost USB or a motor fault, a new command must **not** restart the car (point 10 and its test). It stays locked
> until Brian restarts the program.

# Robot car rebuild: hand-off to Claude Code (December 31, 2026)

For planning the software changes on slmbeast. Checked against `main` at `508eafb` (December 31, 3:48 PM), the newest commit on GitHub when this was written. Line numbers refer to that commit.

**The job:** get the existing Python car program (`pi/`) running on the new chassis, safely enough for a slow first drive. Plan first, and show Brian the plan before changing code.

**Not part of this job:** the Rust version, the arm, rotate-by-degrees commands, and the IMU, which hasn't arrived.

## Who does what

**Claude Code on slmbeast writes all of the car's code,** including the new `pi/motor_controller.py`. It also owns `software/roboclaw/` from here, and the repo is the master copy. The Claude chat guides Brian through wiring and bench tests, and won't change the repo. If a bench test shows the RoboClaw script needs a fix, the chat will send the finding here.

## Where the hardware stands

| Part | State |
|---|---|
| Chassis, 2 motors, wheels, casters | Built |
| Battery pack, fuse, switch, charge jack | Built and tested. First charge under way |
| RoboClaw 2x7A | Not wired. Nothing in `software/roboclaw/` has touched the real board; it passes 46 tests against a simulator |
| Pi, camera, sensors | Still on the old car |

The bench tests come first: `check, setup, hand, spin, estop, silence, top, speed`. They prove the wiring, save the RoboClaw's settings and measure the real top speed. **Don't run the car program on the new chassis until they pass.**

## What changed from the old car

| | Old | New |
|---|---|---|
| Drive | 4 mecanum wheels | 2 wheels at the middle, ball caster front and rear |
| Motor control | 2 L298N boards, 12 GPIO pins | RoboClaw over USB (`/dev/ttyACM0`). M1 = left, M2 = right |
| Speed | Raw PWM, stalls below 200 | Closed loop from encoders, so low speeds should work |
| Motor battery | 4 AA | 3 lithium cells, 12.6V full |
| Ultrasonics | 5 fitted, 3 working | 7 HC-SR04 |
| E-stop | None | Button wired to the RoboClaw, not the Pi |

**Numbers**

- Wheels 90 mm, tire centers 195 mm apart, 3,200 counts per wheel turn
- Turning in place: about 19.3 counts per degree on each wheel (calculated, not yet driven)
- Motors: 2 CQRobot 37D, 50:1 gears, 64-count encoders, sold as 6V/12V. The figures here are for **12V**: 200 turns a minute with no load, 5.5A stalled
- Expected full speed at 12V: about 10,700 counts/s, or 0.95 m/s, with no load. At the pack's nominal 11.1V it is about 9,900 counts/s, or 0.87 m/s. These come from the listing; the bench script's `top` step will replace them with measured values

**Settings the bench script saves in the RoboClaw:** stop after 1.0 s of silence, 5A per motor, 9.6V minimum, latching e-stop.

## Full pin map

GPIO number first, physical pin in brackets.

**All seven distance sensors are ultrasonic, and all are the same part: ELEGOO HC-SR04.** No infrared or lidar. The old car's sensors were really Lonely Binary TK50s, not HC-SR04s as the repo says, and none carry over. The pin order on the sensor boards differs, so read the labels.

| Sensor | Where it goes | Trigger | Echo | Change |
|---|---|---|---|---|
| Front center | Front, straight ahead | 4 (7) | 24 (18) | Same pins, reconnected |
| Front left | Front left corner, angled 45° | 7 (26) | 25 (22) | Same |
| Front right | Front right corner, angled 45° | 8 (24) | 20 (38) | Same |
| Rear left | Rear left corner, facing back (angle not decided) | 9 (21) | **17 (11)** | Echo moved from 14 |
| Rear right | Rear right corner, facing back (angle not decided) | 10 (19) | **27 (13)** | Echo moved from 15 |
| Side left | Left side, facing out | **22 (15)** | **23 (16)** | New |
| Side right | Right side, facing out | **5 (29)** | **6 (31)** | New |

| Everything else | Pins |
|---|---|
| Sensor power | 5V from pins 2 and 4, plus ground |
| IMU (BNO085, later): data / clock | 2 (3) / 3 (5), on 3.3V |
| RoboClaw | USB, no GPIO |
| E-stop | RoboClaw S3 to ground, no GPIO |
| Camera | Ribbon cable, unchanged |
| Kept free for arm servos | 12 (32), 13 (33), 18 (12), 19 (35) |
| Spare | 21 (40) |

- Each echo goes through a 1k/2k resistor divider down to about 3.3V. The level shifter is gone
- GPIO 7 to 10 are also the SPI pins, so leave SPI off
- None of the sensors are mounted yet. The positions are the plan, not measured

**Never run the old code on the new wiring.** It sets GPIO 6, 17, 23 and 27 as motor outputs, and those are now echo inputs.

## Your three points: all confirmed

1. **Lock.** Yes. Hold it for a whole exchange in `_query`, `_command` and `version`, including retries. Two related traps:
   - The signal handler (`car_hardware.py:312`) calls `cleanup()` on the main thread. If the signal lands while that thread holds the lock, a plain lock deadlocks, and a re-entrant one lets two messages mix. Have the handler only set `running = False` and the stop flag, with no serial traffic, and leave cleanup to `finally`.
   - With the bench script's 0.5 s read timeout and 3 tries, one failing exchange holds the lock for about 1.5 s, and an emergency stop has to wait for it. Use a much shorter timeout in the car, such as 0.05 to 0.1 s.
2. **Repeating timed moves.** Yes. Check the stop flag inside the same lock that sends the drive command. If the check happens first and the send later, a stop can slip in between and be overwritten. Stop with `drive_power(0, 0)`, which doesn't depend on the encoders.
3. **`_last_command` order.** Yes. Also:
   - Clear it when a timed move ends, or the watchdog keeps reacting to a finished move.
   - Line 173 clears whatever is stored, which may already be a newer command. Clear it only if it is still the one that was checked.

## Other things I found

**Must be fixed before the first drive**

4. **Speeds are far too high for this car.** `MIN_MOVE_SPEED = 200` was a stall workaround. If 255 maps to full speed, the slowest allowed move is about 0.74 m/s. Suggested: a Pi-side setting for what 255 means, starting near 3,000 to 4,000 counts/s (0.27 to 0.35 m/s), and lower or remove the server floor.
5. **Turn times are wrong.** 1050 ms left and 1800 ms right corrected for the old front-heavy chassis. At speed 220, with 255 set to 4,000 counts/s, they work out to roughly 190 and 320 degrees instead of 90. They are in three places in `server/command_generator.py`: lines 202-203, 479-481, and the prompt at 582-590. Left and right should now match.
6. **Front center is hard-coded as disconnected.** `_read_sensors` skips it and sends 0, and `_check_emergency_stop` never looks at it. Add it to the front and rotation checks, and add the sides to the rotation check.
7. **Both threads fire the ultrasonics at once.** The watchdog takes `_sensor_lock`, but the main loop's read at line 212 doesn't. Best fix: one thread reads sensors and everyone else uses its latest values.
8. **The watchdog will be slower than 20 Hz.** Sensors are read one at a time and each can take up to 40 ms or more when nothing echoes, so seven could take about 0.3 s. At 0.9 m/s that is about 27 cm, more than the 20 cm stop distance. Read the sensors facing the direction of travel first, shorten the timeout, and keep the speed low.
9. **A loose encoder wire can cause a runaway.** In speed mode, the RoboClaw adds power when it sees no counts. While moving, compare counts with the target and stop if they disagree. `Bench.speed()` catches overspeed and wrong direction, but **not** missing counts, so the car needs that check added.
10. **USB disappears when the power switch is off.** The RoboClaw's manual says it takes no power from USB, and cycling the switch is how the e-stop is cleared. Reopen the port when it returns, and stay stopped until a new command arrives.

**Easy to miss**

11. Sensor cleanup relies on the motor code to call `GPIO.cleanup()`. The new motor code won't use GPIO, so the sensors must do it.
12. The two side distances fit in the 8 reserved bytes of `SensorData`, so the header can stay 20 bytes. Old senders put zeros there, which already means "no reading".
13. Remove the L298N pins, the `comp_*` values and `rl_motor_dead` from the config. Add `pyserial` to `requirements-pi.txt`.
14. `--test-motors` sends one command and sleeps for 1 second, right at the RoboClaw's timeout.

## Suggested order

1. Driver lock, then the new motor controller, tested with `fake_roboclaw.py`
2. Threading and stop logic in `car_hardware.py`
3. Pins, seven sensors and the protocol
4. Server speeds, turn times and prompt text
5. On the car: wheels up first, then slow on tile with the e-stop in reach, then carpet

## Tests worth having before it moves

- Two threads using the driver never mix messages
- A 2-second move runs the full 2 seconds with the 1-second timeout on
- `emergency_stop()` in the middle of a move stops it, and nothing restarts it
- An obstacle that appears during a timed move stops that move
- Ctrl-C and SIGTERM stop the motors, even in the middle of an exchange
- Losing USB mid-move, then getting it back, leaves the car stopped
- Missing encoder counts stop the motors

At `508eafb`, all 44 existing tests and the 46 RoboClaw tests pass.

## Question for Brian

- What speed feels right for the first drive? I suggest about 0.25 m/s.

## More detail

Older design notes are in the Claude project: `robotcar/2026-10-17-rebuild-plan.md` (design and pin map), `robotcar/2026-12-28-build-plan.md` (bench steps) and `robotcar/build-log.md` (what was actually built). Where they disagree with this file on software, use this file.
