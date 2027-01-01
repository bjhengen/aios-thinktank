# Wiring guide: the two-wheel car

Pin numbers live in [`pi/config.py`](../pi/config.py). If this page and that file ever disagree, the file is right.

> **Never run the old car's code on this wiring.** It sets GPIO 6, 17, 23 and 27 as motor outputs. They are echo
> inputs now. The same goes for the unfinished Rust version in `pi-rs/`, which still has the old pins.

## Distance sensors

Seven ELEGOO HC-SR04s. GPIO number first, physical pin in brackets.

| Sensor | Where it points | Trigger | Echo |
|---|---|---|---|
| Front center (`fc`) | Straight ahead | 4 (7) | 24 (18) |
| Front left (`fl`) | Front left corner, 45° | 7 (26) | 25 (22) |
| Front right (`fr`) | Front right corner, 45° | 8 (24) | 20 (38) |
| Rear left (`rl`) | Back, from the left corner | 9 (21) | 17 (11) |
| Rear right (`rr`) | Back, from the right corner | 10 (19) | 27 (13) |
| Left side (`sl`) | Straight out to the left | 22 (15) | 23 (16) |
| Right side (`sr`) | Straight out to the right | 5 (29) | 6 (31) |

- Power is 5V from pins 2 and 4, plus ground.
- Each trigger goes straight to its pin.
- Each echo goes through a 1k/2k divider, which brings 5V down to about 3.3V. The Pi's pins can't take 5V.
- Read the labels on each sensor board. The pin order isn't the same as on the old car's sensors.
- Leave SPI off in `raspi-config`. It uses GPIO 7 to 10.

## Motors and encoders

As built, and checked with the bench script on January 1, 2027. Both wheels roll the car forward and count up.

| Wheel | Motor wires | Encoder signal wires |
|---|---|---|
| Left | Black on M1A, red on M1B. **Swapped from the plan** | EN1: white on the outer pin, yellow on the inner. **Swapped from the plan** |
| Right | Red on M2A, black on M2B | EN2: yellow on the outer pin, white on the inner |

The bench script saves these settings in the RoboClaw, and the car won't start without them:

- It stops by itself after 1.0 s of silence.
- The driving and braking limits are both 15A, the factory value. **The braking limit must never be 0.** At 0 the board
  accepts a stop and keeps the power on.
- The e-stop latches (S3 mode 0xC1). Only the power switch clears it.
- It cuts out at 9.6V. The board reads about 0.3V low (12.1V when a meter said 12.39V), so that is really about 9.9V.

The board misreads the motor current at low power, by as much as 22A. Nothing in the car's program uses it.

## Everything else

| Part | Connection |
|---|---|
| RoboClaw | USB. Left motor on M1, right motor on M2. It takes no power from USB, so it disappears when the car's switch is off |
| E-stop | RoboClaw S3 to ground. It doesn't go through the Pi |
| Camera | Ribbon cable |
| IMU, later | GPIO 2 (3) and 3 (5), on 3.3V |
| Kept free for the arm | GPIO 12, 13, 18 and 19 |
| Spare | GPIO 21 |

## Checking it

With the car's wheels off the floor:

```bash
python3 -m pi.car_hardware --test-sensors        # one look at every sensor
python3 -m pi.ultrasonic_sensors --check         # guided check, needed before the first drive
```

"No answer" means the sensor isn't working or isn't connected: check its 5V, ground, trigger and divider. "Nothing in
range" means it works and sees open space.

The order for everything after this is in the [first-drive checklist](FIRST_DRIVE.md).
