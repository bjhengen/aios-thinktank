"""Does each wheel start every time it is asked? Many short, slow starts from rest.

Run:  .venv/bin/python roboclaw_starts.py
Wheels off the table, hand on the power switch. About a minute. Never goes above about a
third of full speed. Changes no settings. Results go in roboclaw-results.txt.
"""
import sys
import time

from roboclaw import FAULTS, WARNINGS, CommError, RoboClaw
from roboclaw_bench import SIDES, Bench, Problem, choose_port

TRIES = 10
FIRST_DRIVE = 2829  # counts per second, 0.25 m/s


def raw_reply(rc, command):
    """Whatever the board sends back to a read command, as hex. Only for the record."""
    rc.port.reset_input_buffer()
    rc.port.write(bytes([rc.address, command]))
    return rc.port.read(12).hex(" ") or "no reply"


def one_start(bench, drive):
    """Run drive(share) for about a second from rest. Returns speeds, highest amps and flags."""
    bench.seen = 0
    most = [0.0, 0.0]

    def watch():
        for m, a in enumerate(bench.rc.amps()):
            most[m] = max(most[m], abs(a))
    for step in range(1, 7):
        bench._hold(lambda: drive(step / 6), 0.05, watch)
    rates = bench._hold(lambda: drive(1), 0.6, watch)
    bench.stop()
    flags, bench.seen = bench.seen, 0
    return rates, most, flags


def group(bench, name, wheels, drive):
    """TRIES starts, resting 0.3 s and 1.5 s in turn. Returns how many worked."""
    bench.say(f"{name}: watch the {' and '.join(SIDES[m] for m in wheels)} wheel{'s' if len(wheels) > 1 else ''}")
    good = 0
    for n in range(1, TRIES + 1):
        bench.clock.sleep(0.3 if n % 2 else 1.5)
        rates, most, flags = one_start(bench, drive)
        stuck = [SIDES[m] for m in wheels if abs(rates[m]) < 500]
        good += not stuck
        named = [t for bit, t in {**FAULTS, **WARNINGS}.items() if flags & bit]
        bench.say(f"  {n:2}: left {rates[0]:+6.0f} ({most[0]:.1f}A)  right {rates[1]:+6.0f} ({most[1]:.1f}A)"
                  + (f"   {' and '.join(stuck)} DID NOT TURN" if stuck else "")
                  + (f"   [{', '.join(named)}]" if named else ""))
    bench.say(f"  {name}: {good} of {TRIES} starts worked")
    return good


def starts(bench):
    bench._ready_to_move()
    bench.say(f"PWM mode reply: {raw_reply(bench.rc, 149)}    current blanking reply: {raw_reply(bench.rc, 118)}")
    good = 0
    try:
        good += group(bench, "LEFT alone", (0,), lambda s: bench._one(0, 0.2 * s))
        good += group(bench, "RIGHT alone", (1,), lambda s: bench._one(1, 0.2 * s))
        good += group(bench, "BOTH at first-drive speed", (0, 1),
                      lambda s: bench.rc.drive_speed(FIRST_DRIVE, FIRST_DRIVE))
    finally:
        bench.stop()
    bench.say(f"{good} of {3 * TRIES} starts worked.")
    return good == 3 * TRIES


def main():
    import serial
    from serial.tools import list_ports
    log = open("roboclaw-results.txt", "a")

    def say(text):
        print(text)
        print(text, file=log, flush=True)

    def ask(prompt):
        answer = input(prompt)
        print(prompt + answer, file=log, flush=True)
        return answer

    ok = False
    say(f"\n=== starts  {time.strftime('%Y-%m-%d %H:%M:%S')} ===")
    try:
        name = choose_port([(p.device, p.vid) for p in list_ports.comports()])
        with serial.Serial(name, 115200, timeout=0.5, write_timeout=1) as port:
            ok = starts(Bench(RoboClaw(port), ask=ask, say=say))
    except (Problem, CommError, OSError) as e:
        say(f"STOPPED: {e}")
    except KeyboardInterrupt:
        say("Stopped by you.")
    say(f"RESULT: starts {'PASSED' if ok else 'did not pass'}")


if __name__ == "__main__":
    main()
