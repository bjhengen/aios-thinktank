"""Does the RoboClaw still obey "stop" at higher speeds? One wheel at a time, slow to fast.

Run:  .venv/bin/python roboclaw_stops.py
Wheels must be off the table, hand on the power switch. It ends at the first stop the
board ignores. Changes no settings. Results go in roboclaw-results.txt.
"""
import sys
import time

from roboclaw import CommError, RoboClaw
from roboclaw_bench import SIDES, Bench, Problem, choose_port, count_change

LEVELS = (0.2, 0.3, 0.4, 0.6, 0.8)
SLOW_TO_OBEY = 0.25  # seconds for the power to reach 0


def one_stop(bench, m, level):
    rc, clock = bench.rc, bench.clock
    for step in range(1, 11):
        bench._hold(lambda: bench._one(m, level * step / 10), 0.1)
    rate = bench._hold(lambda: bench._one(m, level), 0.6)[m]
    began, before, off, still, seen = clock.time(), rc.counts()[m], None, None, 0
    while clock.time() - began < 1.0:
        rc.drive_power(0, 0)
        clock.sleep(0.03)
        count, t = rc.counts()[m], clock.time() - began
        if off is None and not any(rc.power()):
            off = t
        if still is None and abs(count_change(before, count)) < 3:
            still = t
        before = count
        seen = max(seen, abs(rc.amps()[m]))
        bench.seen |= rc.status()
        if off is None and t > SLOW_TO_OBEY:
            bench.say(f"  {level:.0%} {SIDES[m]}: PROBLEM, the motor kept its power after a stop")
            raise Problem("a stop was ignored")
    if still is None:
        raise Problem(f"at {level:.0%} the {SIDES[m]} wheel was still turning a second after the stop")
    bench.say(f"  {level:.0%} {SIDES[m]:5} {rate:+6.0f} counts/s: power off in {off:.2f}s, "
              f"wheel stopped in {still:.2f}s, highest reading {seen:.1f}A"
              + ("" if abs(rate) > 500 else "   DID NOT TURN, so this proves nothing"))
    bench._say_flags()
    return abs(rate) > 500


def stops(bench):
    bench._ready_to_move()
    bench._check_direction()
    turned = True
    try:
        for level in LEVELS:
            for m in (0, 1):
                turned &= one_stop(bench, m, level)
                bench.clock.sleep(1.2)  # the current reading stays frozen for a second
    finally:
        bench.stop()
    bench.say("Good. Every stop was obeyed." if turned else "PROBLEM: a wheel never turned. See above.")
    return turned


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
    say(f"\n=== stops  {time.strftime('%Y-%m-%d %H:%M:%S')} ===")
    try:
        name = choose_port([(p.device, p.vid) for p in list_ports.comports()])
        with serial.Serial(name, 115200, timeout=0.5, write_timeout=1) as port:
            ok = stops(Bench(RoboClaw(port), ask=ask, say=say))
    except (Problem, CommError, OSError) as e:
        say(f"STOPPED: {e}")
    except KeyboardInterrupt:
        say("Stopped by you.")
    say(f"RESULT: stops {'PASSED' if ok else 'did not pass'}")


if __name__ == "__main__":
    main()
