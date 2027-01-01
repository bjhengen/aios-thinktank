"""Read-only look at the RoboClaw's warnings. Never moves the motors or changes a setting.

Run:  .venv/bin/python roboclaw_status.py
Everything it prints is also added to roboclaw-status.txt.
"""
import sys
import time

from roboclaw import FAULTS, WARNINGS, CommError, RoboClaw
from roboclaw_bench import Problem, choose_port

READINGS = (  # name, command number, possible reply layouts, all of them read commands
    ("battery volts x10", 24, ("H",)),
    ("logic volts x10", 25, ("H",)),
    ("battery limits x10 (low, high)", 59, ("HH", "HHB")),
    ("logic limits x10 (low, high)", 60, ("HH", "HHB")),
    ("motor current x100 (left, right)", 49, ("hh",)),
    ("motor power (left, right)", 48, ("hh",)),
    ("left current limits x100 (max, min)", 135, ("II",)),
    ("right current limits x100 (max, min)", 136, ("II",)),
    ("temperature x10", 82, ("H",)),
    ("pin modes", 75, ("3B", "5B")),
    ("config", 99, ("H",)),
)


def names(status):
    known = {**FAULTS, **WARNINGS}
    found = [text for bit, text in known.items() if status & bit]
    rest = status & ~sum(known)
    return ", ".join(found + ([f"other bits {rest:#010x}"] if rest else [])) or "nothing"


def report(rc, say, sleep=time.sleep, samples=10):
    for i in range(samples):
        try:
            status = rc.status()
            left, right = rc.amps()
            say(f"{i * 0.5:4.1f}s  status {status:#010x}  {left:.2f}A {right:.2f}A  {rc.volts():.1f}V  {names(status)}")
        except CommError as e:
            say(f"{i * 0.5:4.1f}s  {e}")
        sleep(0.5)
    for name, command, layouts in READINGS:
        try:
            say(f"{name}: {rc._query(command, *layouts)}")
        except CommError as e:
            say(f"{name}: {e}")


def main():
    import serial
    from serial.tools import list_ports
    with open("roboclaw-status.txt", "a") as log:
        def say(text):
            print(text)
            print(text, file=log, flush=True)
        say(f"\n=== status {time.strftime('%Y-%m-%d %H:%M:%S')} ===")
        try:
            name = choose_port([(p.device, p.vid) for p in list_ports.comports()])
            with serial.Serial(name, 115200, timeout=0.5, write_timeout=1) as port:
                report(RoboClaw(port), say)
        except (Problem, CommError, OSError) as e:
            sys.exit(say(f"STOPPED: {e}") or 1)
        say("DONE")


if __name__ == "__main__":
    main()
