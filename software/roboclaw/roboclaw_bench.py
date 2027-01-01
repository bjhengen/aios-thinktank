#!/usr/bin/env python3
"""RoboClaw setup and motor tests for the bench. Run one step at a time:

  check     read everything, change nothing
  setup     write the safety settings (asks first), then save them
  hand      turn each wheel by hand; checks the encoders
  spin      each wheel at 15% power; checks the motor wiring
  estop     press the button while the wheels turn slowly
  silence   the script goes quiet; the RoboClaw must stop by itself
  top       FULL POWER, one wheel at a time; measures and saves top speed
  speed     holds set speeds, forward and reverse

Keep both wheels off the table and the e-stop in reach. Ctrl-C stops the motors.
Left motor is M1, right motor is M2.
"""
import argparse
import sys
import time

from roboclaw import ESTOP_LATCHING, FAULTS, JUST_STARTED, WARNINGS, CommError, RoboClaw

SIDES = ("LEFT", "RIGHT")
MIN_VOLTS, TIMEOUT, START_SPEED = 9.6, 1.0, 10700
# The factory value. The motors can't draw more than 5.5A, but this board misreads the
# current at low power, often far above 5A, and a 5A limit made it hold a motor still.
MAX_AMPS = 15.0
BRAKING_AMPS = 15.0  # the factory value. At 0 the board ignores stop commands
DEFAULT_PID = (65536, 32768, 16384)
SLOW = 0.15
SAFE_VOLTS = (10.2, 13.0)
SWAP_ENCODER = "swap that motor's yellow and white encoder wires"
SWAP_MOTOR = "swap that motor's red and black wires"


class Problem(Exception):
    """Something is wrong; the motors have been stopped."""


def count_change(before, after):
    """Difference between two 32-bit counter readings, allowing for rollover."""
    return (after - before + 2 ** 31) % 2 ** 32 - 2 ** 31


def diagnose(count_up, rolled_forward):
    """What to swap so forward power rolls forward and counts up. None if it's right."""
    if rolled_forward:
        return None if count_up else SWAP_ENCODER
    if count_up:
        return "swap both: that motor's red and black wires, and its yellow and white encoder wires"
    return SWAP_MOTOR


def choose_port(ports):
    """Pick the RoboClaw from (device, usb vendor id) pairs."""
    usb = [d for d, vid in ports if vid == 0x03EB] or \
          [d for d, _ in ports if "usbmodem" in d or "ttyACM" in d]
    usb = [d for d in usb if not d.startswith("/dev/tty.")]
    if len(usb) == 1:
        return usb[0]
    if not usb:
        raise Problem("I can't see a RoboClaw on USB. Is the pack on, and is it a data cable?")
    raise Problem("More than one possible port. Run again with --port and one of: " + ", ".join(usb))


class Bench:
    def __init__(self, rc, clock=time, ask=input, say=print):
        self.rc, self.clock, self.ask, self.say = rc, clock, ask, say
        self.seen = 0  # every status flag seen while moving

    # shared pieces
    def _yes(self, question):
        while True:
            answer = self.ask(question + " (y/n) ").strip().lower()
            if answer in ("y", "yes", "n", "no"):
                return answer[0] == "y"

    def stop(self):
        """Stop, and check the power really went to 0. The board can accept a stop and not obey it."""
        silent = 0
        for _ in range(20):
            try:
                self.rc.drive_power(0, 0)
            except CommError:
                pass  # with the e-stop on, the board may refuse
            try:
                if not any(self.rc.power()):
                    return
            except CommError:
                silent += 1
                if silent == 5:
                    break
            self.clock.sleep(0.05)
        try:
            if self.rc.status() & 1:
                return  # the e-stop is holding the motors
        except CommError:
            pass
        raise Problem("!! THE MOTORS DID NOT STOP. SWITCH THE POWER OFF NOW.")

    def _wanted(self):
        """(name, current, wanted, function that sets it) for each setting."""
        rc, rows = self.rc, []
        config = rc.config()
        rows.append(("Control mode bits", hex(config), hex(config & ~0x0703 | 0x0003),
                     lambda: rc.set_config(config & ~0x0703 | 0x0003)))
        rows.append(("Stop if the computer goes quiet (s)", rc.serial_timeout(), TIMEOUT,
                     lambda: rc.set_serial_timeout(TIMEOUT)))
        rows.append(("Lowest battery voltage", rc.voltage_limits()[0], MIN_VOLTS,
                     lambda: rc.set_min_voltage(MIN_VOLTS)))
        rows.append(("E-stop button mode", hex(rc.pin_modes()[0]), hex(ESTOP_LATCHING),
                     lambda: rc.set_s3_mode(ESTOP_LATCHING)))
        for m, side in enumerate(SIDES):
            for what, amps, goal in zip(("current", "braking"), rc.current_limit(m), (MAX_AMPS, BRAKING_AMPS)):
                if abs(amps - goal) <= 0.05:  # the board reads limits back a hair low
                    amps = goal
                rows.append((f"{side} {what} limit (A)", amps, goal,
                             lambda m=m: rc.set_current_limit(m, MAX_AMPS, BRAKING_AMPS)))
        for m, side in enumerate(SIDES):
            p, i, d, q = now = rc.speed_tuning(m)
            pid = (p, i, d) if p or i or d else DEFAULT_PID
            goal = (*pid, q if 5000 <= q <= 16000 else START_SPEED)
            rows.append((f"{side} speed tuning (P, I, D, full speed)", now, goal,
                         lambda m=m, goal=goal: rc.set_speed_tuning(m, *goal)))
        return rows

    def _faults(self):
        """What is wrong right now, as text. Ignores the false alarms every power-on leaves behind."""
        status = self.rc.status()
        if status & JUST_STARTED:
            self.say(f"(Cleared old startup flags: {status:#010x})")
            self.clock.sleep(0.6)
            status = self.rc.status()
        found = [text for bit, text in FAULTS.items() if status & bit]
        return found + [f"code {status:#010x}"] if found else []

    def _say_flags(self):
        """Report any fault or warning seen since last time."""
        found = [text for bit, text in {**FAULTS, **WARNINGS}.items() if self.seen & bit]
        if found:
            self.say(f"    flags seen: {', '.join(found)} ({self.seen:#010x})")
        self.seen = 0

    def _ready_to_move(self):
        todo = [name for name, now, goal, _ in self._wanted() if now != goal]
        if todo:
            raise Problem("Run setup first. Not set yet: " + ", ".join(todo))
        volts = self.rc.volts()
        if not SAFE_VOLTS[0] <= volts <= SAFE_VOLTS[1]:
            raise Problem(f"Battery reads {volts:.1f}V. I want {SAFE_VOLTS[0]} to {SAFE_VOLTS[1]}V before moving.")
        faults = self._faults()
        if faults:
            raise Problem("The RoboClaw reports: " + ", ".join(faults))
        if self.ask("Both wheels off the table, e-stop in reach? Type 'up' to go: ").strip().lower() != "up":
            raise Problem("Not started.")

    def _hold(self, command, seconds, watch=None):
        """Repeat a drive command for a while. Returns counts/s for each side."""
        start, first = self.clock.time(), self.rc.counts()
        while self.clock.time() - start < seconds - 1e-6:
            command()
            self.clock.sleep(0.05)
            self.seen |= self.rc.status()
            if watch:
                watch()
        span = self.clock.time() - start
        return [count_change(a, b) / span for a, b in zip(first, self.rc.counts())]

    def _one(self, motor, power):
        self.rc.drive_power(*(power if m == motor else 0 for m in (0, 1)))

    def _check_direction(self):
        """Low-power pulse on each side. Raises unless forward power counts up."""
        for m, side in enumerate(SIDES):
            try:
                rate = self._hold(lambda: self._one(m, SLOW), 0.5)
            finally:
                self.stop()
            if rate[m] < 100 or abs(rate[1 - m]) > 100:
                raise Problem(f"The {side} encoder isn't counting up with forward power. Run hand and spin again.")
            self.clock.sleep(0.3)

    # steps
    def check(self):
        rc, good = self.rc, True
        self.say(f"Found: {rc.version()}")
        self.say(f"Battery: {rc.volts():.1f}V    Board: {rc.celsius():.0f}C")
        self.say("Motor current: left {:.2f}A, right {:.2f}A".format(*rc.amps()))
        for name, now, goal, _ in self._wanted():
            ok = now == goal
            good &= ok
            self.say(f"  {'ok  ' if ok else 'TODO'} {name}: {now}" + ("" if ok else f"  (want {goal})"))
        status = rc.status()
        for bit, text in {**FAULTS, **WARNINGS}.items():
            if status & bit:
                self.say(f"  PROBLEM: {text}")
                good = False
        self.say("All good." if good else "Not ready yet. See the lines above.")
        return good

    def setup(self):
        changes = [row for row in self._wanted() if row[1] != row[2]]
        if not changes:
            self.say("Every setting is already right. Nothing to change.")
            return True
        self.say("I'd like to change:")
        for name, now, goal, _ in changes:
            self.say(f"  {name}: {now}  ->  {goal}")
        if not self._yes("Make these changes?"):
            self.say("Nothing changed.")
            return False
        for *_, apply in changes:
            apply()
        wrong = [name for name, now, goal, _ in self._wanted() if now != goal]
        if wrong:
            raise Problem("These didn't stick: " + ", ".join(wrong) + ". Nothing was saved.")
        self.rc.save()
        self.say("Saved. Now switch the power off and on, then run check to be sure they stayed.")
        return True

    def hand(self):
        good = True
        for m, side in enumerate(SIDES):
            before = self.rc.counts()
            self.ask(f"Slowly turn the {side} wheel one full turn, the way that rolls the car FORWARD. Then press Enter. ")
            moved = [count_change(a, b) for a, b in zip(before, self.rc.counts())]
            mine, other = moved[m], moved[1 - m]
            self.say(f"  {side} count: {mine:+d}   other side: {other:+d}   (one turn is about 3200)")
            if abs(other) > 200:
                self.say(f"  PROBLEM: the {side} wheel moved the other side's count. The encoder plugs are crossed.")
            elif abs(mine) < 200:
                self.say(f"  PROBLEM: the {side} count didn't change. Check that encoder's gray, blue, yellow and white wires.")
            elif mine < 0:
                self.say(f"  PROBLEM: the {side} count went down. Power off, then {SWAP_ENCODER}.")
            else:
                self.say("  Good.")
                continue
            good = False
        return good

    def spin(self):
        self._ready_to_move()
        good = True
        for m, side in enumerate(SIDES):
            self.say(f"{side} wheel, forward, 15% power...")
            peak = [0.0]
            def watch():
                peak[0] = max(peak[0], abs(self.rc.amps()[m]))
            try:
                rate = self._hold(lambda: self._one(m, SLOW), 1.5, watch)
            finally:
                self.stop()
            self.say(f"  {rate[m]:+.0f} counts/s, up to {peak[0]:.2f}A")
            if abs(rate[1 - m]) > 100:
                self.say("  PROBLEM: the other side's count moved. Motor plugs or encoder plugs are crossed.")
                good = False
                continue
            if abs(rate[m]) < 100:
                self.say(f"  PROBLEM: no counts from the {side} side. If the wheel turned, check the encoder wires. If not, check the red and black wires.")
                good = False
                continue
            fix = diagnose(rate[m] > 0, self._yes(f"Did the {side} wheel turn the way that rolls the car forward?"))
            if fix:
                self.say(f"  {side}: power off, then {fix}.")
                good = False
            else:
                self.say("  Good.")
        return good

    def estop(self):
        self._ready_to_move()
        self.say("Both wheels will turn slowly. Press the e-stop button any time in the next 20 seconds.")

        def push():
            try:
                self.rc.drive_power(SLOW, SLOW)
            except CommError:
                pass  # a stopped board may refuse; status() below still catches a dead link

        try:
            for _ in range(80):
                self._hold(push, 0.25)
                if self.rc.status() & 1:
                    break
            else:
                self.say("PROBLEM: the RoboClaw never saw the button. Check the S3 wiring.")
                return False
            self.clock.sleep(0.5)
            held = self._hold(push, 1.0)
            self.ask("It saw the button. Let go of it, then press Enter. ")
            after = self._hold(push, 1.0)
        finally:
            self.stop()
        if max(map(abs, held + after)) > 50:
            self.say("PROBLEM: the wheels moved after the e-stop. Do not drive the car like this.")
            return False
        self.say("Good. It stopped, and it stayed stopped after you let go.")
        self.say("Now leave USB plugged in, switch the power off and on, and run check. The e-stop should be clear.")
        return True

    def silence(self):
        self._ready_to_move()
        self.say("Both wheels will turn slowly. Then I go quiet, and they should stop within about a second.")
        try:
            moving = self._hold(lambda: self.rc.drive_power(SLOW, SLOW), 1.0)
            self.clock.sleep(TIMEOUT + 0.8)
            first = self.rc.counts()
            self.clock.sleep(0.3)
            drift = [count_change(a, b) for a, b in zip(first, self.rc.counts())]
        finally:
            self.stop()
        if min(map(abs, moving)) < 100:
            self.say("PROBLEM: the wheels weren't moving to begin with. Run spin first.")
            return False
        if max(map(abs, drift)) > 20:
            self.say("PROBLEM: the wheels kept turning with no commands. Do not drive the car like this.")
            return False
        self.say("Good. The RoboClaw stopped the wheels by itself.")
        return True

    def top(self):
        self._ready_to_move()
        self._check_direction()
        found = []
        for m, side in enumerate(SIDES):
            self.say(f"{side} wheel, building up to FULL power...")
            try:
                for step in range(1, 21):
                    self._hold(lambda: self._one(m, step / 20), 0.1)
                self._hold(lambda: self._one(m, 1), 0.5)
                rate = self._hold(lambda: self._one(m, 1), 1.0)[m]
                for step in range(19, -1, -1):  # ease down: a sudden stop could trip the braking limit
                    self._hold(lambda: self._one(m, step / 20), 0.1)
            finally:
                self.stop()
            self.say(f"  {rate:.0f} counts/s, about {rate / 3200 * 60:.0f} turns a minute")
            self._say_flags()
            if not 5000 <= rate <= 16000:
                raise Problem(f"{side} top speed looks wrong. I expected about {START_SPEED}. Nothing was saved.")
            found.append(round(rate))
            self.clock.sleep(1.0)
        if not self._yes("Save these as the full speeds?"):
            return False
        for m, rate in enumerate(found):
            self.rc.set_speed_tuning(m, *self.rc.speed_tuning(m)[:3], rate)
        self.rc.save()
        self.say("Saved.")
        return True

    def speed(self):
        self._ready_to_move()
        self._check_direction()
        good = True
        for target in (2500, 5000, -2500, -5000):
            began = self.clock.time()
            last = [began, self.rc.counts()]

            def watch():
                now, counts = self.clock.time(), self.rc.counts()
                rates = [count_change(a, b) / (now - last[0]) for a, b in zip(last[1], counts)]
                last[:] = [now, counts]
                if now - began < 0.3:
                    return
                for side, rate in zip(SIDES, rates):
                    if rate * target < 0 and abs(rate) > 500:
                        raise Problem(f"{side} wheel went the wrong way. Motors stopped.")
                    if abs(rate) > abs(target) * 1.6 + 1000:
                        raise Problem(f"{side} wheel runaway. Motors stopped.")
            push = lambda: self.rc.drive_speed(target, target)
            try:
                self._hold(push, 1.0, watch)
                rates = self._hold(push, 1.0, watch)
                for step in range(9, -1, -1):
                    self._hold(lambda: self.rc.drive_speed(target * step / 10, target * step / 10), 0.1)
            finally:
                self.stop()
            off = [abs(r - target) / abs(target) for r in rates]
            ok = max(off) <= 0.05
            good &= ok
            self.say(f"  asked {target:+d}: left {rates[0]:+.0f}, right {rates[1]:+.0f}   {'good' if ok else 'more than 5% off'}")
            self._say_flags()
            self.clock.sleep(0.7)
        self.say("Speed control works." if good else "Speed control needs tuning. Send me these numbers.")
        return good


STEPS = ("check", "setup", "hand", "spin", "estop", "silence", "top", "speed")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=STEPS)
    parser.add_argument("--port", help="serial port, if it can't be found automatically")
    args = parser.parse_args()
    try:
        import serial
        from serial.tools import list_ports
    except ImportError:
        sys.exit("One thing to install first:  python3 -m pip install pyserial")

    log = open("roboclaw-results.txt", "a")

    def say(text):
        print(text)
        print(text, file=log, flush=True)

    def ask(prompt):
        answer = input(prompt)
        print(prompt + answer, file=log, flush=True)
        return answer

    port = None
    say(f"\n=== {args.step}  {time.strftime('%Y-%m-%d %H:%M:%S')} ===")
    try:
        name = args.port or choose_port([(p.device, p.vid) for p in list_ports.comports()])
        port = serial.Serial(name, 115200, timeout=0.5, write_timeout=1)
        ok = getattr(Bench(RoboClaw(port), ask=ask, say=say), args.step)()
    except (Problem, CommError, OSError) as e:
        say(f"STOPPED: {e}")
        ok = False
    except KeyboardInterrupt:
        say("Stopped by you.")
        ok = False
    finally:
        if port:
            port.close()
    say(f"RESULT: {args.step} {'PASSED' if ok else 'did not pass'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
