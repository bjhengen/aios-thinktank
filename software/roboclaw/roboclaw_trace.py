"""Records what both motors really do while one at a time is asked to turn slowly.

Run:  .venv/bin/python roboclaw_trace.py
Wheels must be off the table. 15% power only, about 5 seconds. Changes no settings.
Everything is added to roboclaw-trace.txt.
"""
import sys
import time

from roboclaw import CommError, RoboClaw
from roboclaw_bench import Bench, Problem, choose_port, count_change

POWER, TOO_MUCH_AMPS = 0.15, 2.5
PLAN = (("LEFT", POWER, 0), ("stop", 0, 0), ("RIGHT", 0, POWER), ("stop", 0, 0))


def sample(rc):
    """counts, amps, applied power (or None) and status."""
    try:
        power = rc._query(48, "hh")
    except CommError:
        power = None
    return rc.counts(), rc.amps(), power, rc.status()


def trace(rc, say, now=time.time, sleep=time.sleep, seconds=1.2):
    rc.status(); sleep(0.6)   # the first reading after power-on holds old startup flags
    say(f"status before: {rc.status():#010x}   battery {rc.volts():.1f}V")
    say(f"current limits x100 (max, min): left {rc._query(135, 'II')}  right {rc._query(136, 'II')}")
    say("asked   time   left/right counts per s   left/right amps   left/right power   status   volts")
    for side, motor in (("LEFT", 0), ("RIGHT", 1)):
        if rc.current_limit(motor)[1] < 1:
            raise Problem(f"the {side} braking limit is still about 0. Run setup first. Nothing was moved")
    if any(rc.power()):
        raise Problem("the board is already powering a motor. SWITCH THE POWER OFF NOW")
    bench = Bench(rc, say=say)
    bench.clock = type("Clock", (), {"time": staticmethod(now), "sleep": staticmethod(sleep)})
    try:
        for name, left, right in PLAN:
            began = before = now()
            old = first = rc.counts()
            high = 0
            while now() - began < seconds:
                rc.drive_power(left, right)
                sleep(0.1)
                counts, amps, power, status = sample(rc)
                t = now()
                rate = [count_change(a, b) / (t - before) for a, b in zip(old, counts)]
                old, before = counts, t
                say(f"{name:5} {t - began:5.2f}  {rate[0]:+7.0f} {rate[1]:+7.0f}  {amps[0]:+6.2f} {amps[1]:+6.2f}  {power}  {status:#010x}  {rc.volts():.1f}V")
                # With the power at 0 the board keeps showing an old current reading, so skip those.
                driven = [abs(a) for a, p in zip(amps, power or (1, 1)) if p]
                high = high + 1 if max(driven, default=0) > TOO_MUCH_AMPS else 0
                if high >= 3:
                    raise Problem("current stayed too high, so I stopped")
                if status & 0xC0000000:
                    raise Problem("the board hit its braking limit again, so I stopped")
                if t - began > 0.5:
                    if name == "stop" and power and any(power):
                        raise Problem("the board kept the power on after a stop")
                    if name != "stop" and counts == first:
                        raise Problem("power was on but no wheel turned, so I stopped")
    finally:
        bench.stop()
    for _ in range(10):
        sleep(0.1)
        counts, amps, power, status = sample(rc)
        say(f"after        {counts}  {amps}  {power}  {status:#010x}")


def main():
    import serial
    from serial.tools import list_ports
    with open("roboclaw-trace.txt", "a") as log:
        def say(text):
            print(text)
            print(text, file=log, flush=True)
        say(f"\n=== trace {time.strftime('%Y-%m-%d %H:%M:%S')} ===")
        if input("Both wheels off the table, hand near the power switch? Type 'up' to go: ").strip().lower() != "up":
            sys.exit(say("Not started.") or 1)
        try:
            name = choose_port([(p.device, p.vid) for p in list_ports.comports()])
            with serial.Serial(name, 115200, timeout=0.5, write_timeout=1) as port:
                trace(RoboClaw(port), say)
        except (Problem, CommError, OSError) as e:
            say(f"STOPPED: {e}")
        except KeyboardInterrupt:
            say("Stopped by you.")
        say("DONE")


if __name__ == "__main__":
    main()
