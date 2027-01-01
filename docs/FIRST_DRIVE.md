# First-drive checklist

Do these in order. Each one has to pass before the next.

## On the bench

1. Every RoboClaw bench test passes with the settings the car will use: `check, setup, hand, spin, estop, silence,
   stops, top, speed, starts`. See [`software/roboclaw/README.md`](../software/roboclaw/README.md). If a setting in
   the board changes later, run `estop`, `silence`, `stops`, `speed` and `starts` again.
2. The `new-chassis` branch is merged to `main`.

## On the Pi

3. Brian says the new car is ready for the Pi. The old car was filmed on January 1, 2027.
4. Claude Code takes the old program off the Pi, including anything that starts it at boot, and checks SPI is off.
   Then `main` is copied over, with the `software/` folder, since the car drives with the bench-tested files in there,
   and `pip3 install -r requirements-pi.txt` is run.

## On the car, wheels off the floor

5. `python3 -m pi.ultrasonic_sensors --check` passes. It tests two things the car relies on and that nobody has tried
   on the real sensors yet: a working sensor always answers, and something touching it reads as close. **If it fails,
   don't drive.** Send the output to Claude Code.
6. `python3 -m pi.car_hardware --test-motors` turns both wheels forward, backward, left and right.
7. Start the server with `python -m server.server_control --manual` and the car with `python3 -m pi.car_hardware`.
   Type `forward 200`. Then, each on a new try:
   - hold a hand in front of the front center sensor: the wheels stop
   - press the e-stop: the wheels stop and the car says it is locked
   - type `forward 200` while it is locked: nothing moves, and the server says the command was ignored
   - turn the power switch off and on, then restart the program on the Pi: nothing moves until you type a new command
   - start ten short moves, one at a time. If a wheel doesn't start, note it and carry on
   - press Ctrl-C on the server during a move: the wheels stop at once

## On the floor

8. Check the battery with the meter, at the two thick-wire screws on the RoboClaw's green block, with the switch on.
   **Don't measure at the charge jack.** A probe shorted it on January 1, 2027, and it sparked. A full pack is about
   12.6V, and the RoboClaw cuts out at about 9.9V. The board's own reading is about 0.3V low.
9. Cover the charge jack. It has no cap, and it's live whenever the fuse is in.
10. Manual mode on tile, with a hand on the power switch. Hard stops have only been tested with the wheels in the air,
    so start slowly: `forward 100`, then `forward 200`, then `forward 255`. Each time it has to stop cleanly and stay
    stopped.
11. Try `left 220 710`, which should be about 90°. Note what it really turns.
12. AI mode on tile. Then carpet.

## What the car says

| Message | Meaning |
|---|---|
| `Blocked: front center sees something at 14.2 cm` | It won't go that way. It can still go another way |
| `Blocked: the left side sensor isn't answering` | Same, because it can't see that way. Fix the sensor |
| `CAR LOCKED: the e-stop was pressed` | Turn the power switch off and on, then restart the program |
| `CAR LOCKED: lost contact with the RoboClaw` | The switch is off or the USB cable came out. Fix it, then restart the program |
| `A wheel didn't start: ...` | One failed start. The car ends the move and looks again. In manual mode, type the command again |
| `CAR LOCKED: the left wheel isn't turning` | It failed to start twice in a row, or stopped partway through a move. It is stuck, or an encoder wire is loose. Check before restarting |
| `CAR LOCKED: ... SWITCH THE POWER OFF NOW` | The RoboClaw was told to stop and kept the power on. Use the power switch. It always works |
| `CAR LOCKED: ... much too fast` or `... wrong way` | Most likely encoder wiring. Run the bench script's `hand` and `spin` steps |

## Limits built in

- Every stop is checked. If the motors still have power a quarter of a second later, the car locks.
- A wheel that doesn't start ends the move, because the other wheel has already swung the car by up to about 22°. A
  second failed start in a row locks the car. Any good start resets the count.
- 0.25 m/s at most, and 2 seconds per move at most, so about 50 cm.
- The car pauses between moves while the server looks at the new picture.
- It stops 20 cm from anything in its direction of travel. Turning in place needs 12 cm all round. That was worked out
  from the bare plate, so measure again once the sensors and the LEGO body are on, and change
  `TURN_STOP_DISTANCE_CM` in `shared/drive_config.py` if the corners reach further than about 16 cm from the middle.
