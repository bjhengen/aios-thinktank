"""
The motor controller against the simulated RoboClaw.

Most tests step the motor thread's work by hand on a pretend clock. The ones
at the end run the real thread in real time.
"""
import logging
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import threading
import time
import types

import pytest

from pi import motor_controller
from pi.motor_controller import MotorController, Problem
from pi.roboclaw_lib import Clock, FakePort
from pi.sim_roboclaw import SimulatedPort, use_bench_settings
from shared.drive_config import TOP_COUNTS_PER_SECOND, speed_to_counts
from shared.protocol import Direction, MotorCommand

CLEAR = lambda left, right: None


class Rig:
    """A controller, a simulated board and a pretend clock."""

    def __init__(self, guard=CLEAR, port_type=FakePort):
        self.clock = Clock()
        self.port = port_type(self.clock)
        use_bench_settings(self.port)
        self.motors = MotorController(guard, open_port=lambda: self.port, now=self.clock.time)

    def connect(self):
        self.motors.connect()
        return self

    def run(self, seconds):
        end = self.clock.now + seconds
        while self.clock.now < end - 1e-9:
            wait = self.motors.step()
            self.clock.sleep(min(max(wait, 0.001), end - self.clock.now))

    @property
    def wheels(self):
        return [self.port.wheel_speed(m) for m in (0, 1)]

    @property
    def still(self):
        return self.wheels == [0, 0]


# starting up

def test_it_starts_when_the_bench_settings_are_in_place():
    assert Rig().connect().motors.fault is None


@pytest.mark.parametrize("setting,value,named", [
    ("timeout", 0, "goes quiet"),
    ("vmin", 60, "battery"),
    ("pins", [0, 0, 0, 0, 0], "E-stop"),
    ("imax", [500, 1500], "LEFT current limit"),
    ("iregen", [1500, 0], "RIGHT braking limit"),  # at 0 the board ignores a stop
])
def test_it_refuses_to_start_if_a_safety_setting_is_wrong(setting, value, named):
    r = Rig()
    r.port.s[setting] = value
    with pytest.raises(Problem, match=named):
        r.connect()


def test_it_refuses_to_start_while_the_estop_is_on():
    r = Rig()
    r.port.estop_latched = True
    with pytest.raises(Problem, match="e-stop"):
        r.connect()


def test_it_refuses_to_start_if_the_board_is_silent():
    r = Rig()
    r.port.dead = True
    with pytest.raises(Problem, match="isn't answering"):
        r.connect()
    assert r.motors.move(MotorCommand.forward(200, 500)) is False


def test_the_port_gets_a_short_timeout(monkeypatch):
    opened = {}
    fake_serial = types.ModuleType("serial")
    fake_serial.Serial = lambda name, baud, **kw: opened.update(kw, name=name)
    tools = types.ModuleType("serial.tools")
    tools.list_ports = types.SimpleNamespace(comports=lambda: [
        types.SimpleNamespace(device="/dev/ttyUSB0", vid=0x1234),
        types.SimpleNamespace(device="/dev/ttyACM1", vid=0x03EB)])
    monkeypatch.setitem(sys.modules, "serial", fake_serial)
    monkeypatch.setitem(sys.modules, "serial.tools", tools)
    motor_controller.open_roboclaw_port()
    assert opened["name"] == "/dev/ttyACM1"
    assert 0.05 <= opened["timeout"] <= 0.1
    assert 0.05 <= opened["write_timeout"] <= 0.1


# moving

@pytest.mark.parametrize("command,left,right", [
    (MotorCommand.forward(200, 500), 1, 1),
    (MotorCommand.backward(200, 500), -1, -1),
    (MotorCommand.rotate_left(200, 500), -1, 1),
    (MotorCommand.rotate_right(200, 500), 1, -1),
    (MotorCommand(200, 200, Direction.STOP, Direction.FORWARD, 500), 0, 1),
])
def test_commands_turn_the_right_wheels_the_right_way(command, left, right):
    r = Rig().connect()
    r.motors.move(command)
    r.run(0.1)
    want = speed_to_counts(200)
    assert r.wheels == pytest.approx([left * want, right * want], abs=1)


def test_the_fastest_command_is_a_quarter_metre_per_second():
    r = Rig().connect()
    r.motors.move(MotorCommand.forward(255, 2000))
    r.run(1)
    assert max(r.wheels) <= TOP_COUNTS_PER_SECOND + 1


def test_a_two_second_move_runs_two_seconds_with_the_one_second_timeout_on():
    r = Rig().connect()
    assert r.port.s["timeout"] == 10
    start = r.port.count[0]
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(1.95)
    assert not r.still
    r.run(0.1)
    assert r.still
    assert r.port.count[0] - start == pytest.approx(2 * speed_to_counts(200), rel=0.02)


@pytest.mark.parametrize("duration", [0, 2001, 60_000])
def test_no_move_lasts_more_than_two_seconds(duration):
    r = Rig().connect()
    r.motors.move(MotorCommand.forward(200, duration))
    r.run(1.9)
    assert not r.still
    r.run(0.15)
    assert r.still
    r.run(5)
    assert r.still and not r.motors.busy


def test_a_newer_move_replaces_the_current_one():
    r = Rig().connect()
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.5)
    r.motors.move(MotorCommand.rotate_left(200, 300))
    r.run(0.1)
    assert r.wheels[0] < 0 < r.wheels[1]
    r.run(0.3)
    assert r.still


def test_busy_lasts_until_the_stop_has_been_sent():
    r = Rig().connect()
    r.motors.move(MotorCommand.forward(200, 200))
    assert r.motors.busy
    r.run(0.15)
    assert r.motors.busy
    r.motors.stop("test")
    assert r.motors.busy and not r.still
    r.motors.step()
    assert not r.motors.busy and r.still


def test_heading_is_what_the_wheels_are_being_told():
    r = Rig().connect()
    assert r.motors.heading() == (0, 0)
    r.motors.move(MotorCommand.rotate_left(200, 200))
    left, right = r.motors.heading()
    assert left < 0 < right


# stopping

def test_stop_in_the_middle_of_a_move_sticks():
    r = Rig().connect()
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.5)
    r.motors.stop("test")
    r.motors.step()
    assert r.still
    for _ in range(50):
        r.run(0.05)
        assert r.still
    assert r.motors.fault is None


def test_a_stop_command_stops():
    r = Rig().connect()
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.2)
    r.motors.move(MotorCommand.stop())
    r.motors.step()
    assert r.still


def test_a_blocked_move_never_starts():
    r = Rig(guard=lambda left, right: "front center 14 cm").connect()
    r.motors.move(MotorCommand.forward(200, 1000))
    r.run(1.5)
    assert r.port.fastest == 0
    assert not r.motors.busy


def test_an_obstacle_that_appears_during_a_move_stops_it():
    blocked = []
    r = Rig(guard=lambda left, right: "front center 14 cm" if blocked else None).connect()
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.5)
    assert not r.still
    blocked.append(True)
    r.run(0.06)
    assert r.still
    blocked.clear()
    r.run(2)
    assert r.still, "the move must not resume when the obstacle goes away"


def test_an_obstacle_does_not_lock_the_car():
    r = Rig(guard=lambda left, right: "too close" if left > 0 else None).connect()
    r.motors.move(MotorCommand.forward(200, 500))
    r.run(0.2)
    assert r.still and r.motors.fault is None
    assert r.motors.move(MotorCommand.backward(200, 500))
    r.run(0.2)
    assert max(r.wheels) < 0


# the lockout: only a restart of the program clears it

def assert_locked(r, reason):
    """The car is stopped, says why, and no command or wait gets it going."""
    assert r.still
    assert reason in r.motors.fault
    assert not r.motors.busy
    for command in (MotorCommand.forward(200, 500), MotorCommand.stop(), MotorCommand.backward(200, 0)):
        r.motors.move(command)
        r.run(0.5)
        assert r.still
    assert r.motors.move(MotorCommand.forward(200, 500)) is False


def power_cycle(r):
    """What clears the e-stop: the car's switch, off and on."""
    r.port.estop_latched = False
    r.port.target = [0, 0]


def test_estop_during_a_move_locks_the_car_even_after_it_is_cleared():
    r = Rig().connect()
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.5)
    r.port.estop_latched = True
    r.run(0.1)
    power_cycle(r)
    assert_locked(r, "e-stop")


def test_estop_while_parked_locks_the_car():
    r = Rig().connect()
    r.run(1)
    r.port.estop_latched = True
    r.run(0.5)
    power_cycle(r)
    assert_locked(r, "e-stop")


class RefusesWhenStopped(FakePort):
    """A board that won't accept drive commands while the e-stop is on."""
    def _apply(self, cmd, d):
        return not (self.estop_latched and cmd in (34, 37)) and super()._apply(cmd, d)


def test_estop_is_named_even_if_the_board_refuses_commands():
    r = Rig(port_type=RefusesWhenStopped).connect()
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.5)
    r.port.estop_latched = True
    r.run(0.1)
    power_cycle(r)
    assert_locked(r, "e-stop")


class Unpluggable(FakePort):
    error = None

    def write(self, packet):
        if self.error:
            raise self.error
        super().write(packet)

    def reset_input_buffer(self):
        if self.error:
            raise self.error
        super().reset_input_buffer()


class TermiosError(Exception):
    """pyserial lets termios.error through when USB vanishes, and that isn't an OSError."""


@pytest.mark.parametrize("error", [OSError("Input/output error"), TermiosError(5, "Input/output error")])
@pytest.mark.parametrize("moving", [True, False])
def test_losing_usb_and_getting_it_back_leaves_the_car_locked(error, moving):
    r = Rig(port_type=Unpluggable).connect()
    if moving:
        r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.5)
    r.port.error = error
    r.run(1.5)  # the board stops by itself after a second of silence
    r.port.error = None
    assert_locked(r, "lost contact")


@pytest.mark.parametrize("wheel", [0, 1])
def test_missing_encoder_counts_stop_and_lock_the_car(wheel):
    r = Rig().connect()
    r.port.encoder_wires[wheel] = 0
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.5)
    assert_locked(r, ("left", "right")[wheel])


@pytest.mark.parametrize("every", [0.05, 0.1, 0.2])
def test_new_commands_in_quick_succession_do_not_hide_missing_counts(every):
    r = Rig().connect()
    r.port.encoder_wires[1] = 0
    for i in range(round(0.8 / every)):
        r.motors.move(MotorCommand.forward(200 + i % 2, 2000))
        r.run(every)
    assert_locked(r, "right")


def test_a_runaway_stops_and_locks_the_car():
    r = Rig().connect()
    r.port.encoder_wires[1] = -1  # power keeps rising because the count goes the wrong way
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.25)
    assert_locked(r, "right wheel")


def test_a_wheel_running_much_too_fast_locks_the_car():
    r = Rig().connect()
    r.port.speed_error = -1.0  # both wheels at twice the speed
    r.motors.move(MotorCommand.forward(255, 2000))
    r.run(0.25)
    assert_locked(r, "too fast")


@pytest.mark.parametrize("moving", [True, False])
def test_a_fault_reported_by_the_board_locks_the_car(moving):
    r = Rig().connect()
    if moving:
        r.motors.move(MotorCommand.forward(200, 2000))
    r.port.extra_status = 0x0040
    r.run(0.5)
    assert_locked(r, "left motor driver fault")


def test_a_low_battery_warning_does_not_lock_the_car():
    r = Rig().connect()
    r.port.extra_status = 0x080000
    r.motors.move(MotorCommand.forward(200, 500))
    r.run(0.3)
    assert not r.still and r.motors.fault is None


def test_a_wheel_fault_mentions_what_the_board_was_warning_about():
    r = Rig().connect()
    r.port.extra_status = 0x080000
    r.port.encoder_wires[0] = 0
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.5)
    assert "battery voltage low" in r.motors.fault


def test_a_bug_in_the_sensor_rules_stops_and_locks_the_car():
    def broken(left, right):
        raise KeyError("fc")
    r = Rig(guard=broken).connect()
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.2)
    assert r.port.fastest == 0
    assert r.motors.fault


def test_restarting_the_program_clears_the_lockout():
    r = Rig().connect()
    r.port.extra_status = 0x0040
    r.run(0.5)
    assert r.motors.fault
    r.port.extra_status = 0
    again = MotorController(CLEAR, open_port=lambda: r.port, now=r.clock.time)
    again.connect()
    assert again.move(MotorCommand.forward(200, 500)) is True


# a stop that arrives at an awkward moment

class CallsDuring(FakePort):
    """Runs during(speeds) while a drive message is being sent."""
    during = None

    def _apply(self, cmd, d):
        if self.during and cmd in (34, 37):
            call, self.during = self.during, None
            call()
        return super()._apply(cmd, d)


def test_a_stop_during_the_sensor_check_keeps_the_drive_message_from_going_out():
    r = Rig(guard=lambda left, right: r.motors.stop("test")).connect()
    r.motors.move(MotorCommand.forward(200, 2000))
    r.motors.step()
    assert r.still


def test_a_stop_while_the_drive_message_is_going_out_follows_it_at_once():
    r = Rig(port_type=CallsDuring).connect()
    r.motors.move(MotorCommand.forward(200, 2000))
    r.port.during = lambda: r.motors.stop("test")
    assert r.motors.step() == 0
    r.motors.step()
    assert r.still


def test_a_move_that_arrives_while_the_car_is_being_stopped_is_not_lost():
    r = Rig(port_type=CallsDuring).connect()
    r.motors.move(MotorCommand.forward(200, 2000))
    r.run(0.2)
    r.motors.stop("test")
    r.port.during = lambda: r.motors.move(MotorCommand.backward(200, 2000))
    r.motors.step()
    assert r.motors.busy
    r.run(0.2)
    assert max(r.wheels) < 0


# the real thread, in real time

@pytest.fixture
def live():
    made = []

    def make(guard=CLEAR, port=None):
        port = port or SimulatedPort()
        motors = MotorController(guard, open_port=lambda: port)
        motors.setup()
        made.append(motors)
        return motors, port

    yield make
    for motors in made:
        motors.cleanup()


def still(port):
    port.catch_up()
    return [port.wheel_speed(m) for m in (0, 1)] == [0, 0]


def wait_for(condition, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.005)
    return condition()


def test_a_live_move_runs_and_ends_by_itself(live):
    motors, port = live()
    began = time.monotonic()
    motors.move(MotorCommand.forward(200, 1300))  # longer than the board's 1 s timeout
    time.sleep(1.15)
    assert not still(port)
    assert wait_for(lambda: not motors.busy, 1)
    assert 1.25 < time.monotonic() - began < 1.5
    assert still(port)


class OneThreadOnly(SimulatedPort):
    """Remembers who touched the port, and whether two threads were ever inside at once."""
    def __init__(self):
        self.threads, self.inside, self.mixed = set(), 0, False
        super().__init__()

    def _seen(self, call, *args):
        self.threads.add(threading.get_ident())
        self.inside += 1
        self.mixed |= self.inside > 1
        try:
            return call(*args)
        finally:
            self.inside -= 1

    def write(self, packet):
        return self._seen(super().write, packet)

    def read(self, n):
        return self._seen(super().read, n)


def test_many_threads_never_mix_messages(live):
    motors, port = live(port=OneThreadOnly())
    port.threads.clear()  # setup() ran on this thread, before the motor thread began
    done = time.monotonic() + 1.0

    def pester(i):
        while time.monotonic() < done:
            motors.move(MotorCommand.forward(100 + i, 100))
            motors.stop("test")
            motors.heading(), motors.busy
            time.sleep(0.001)

    threads = [threading.Thread(target=pester, args=(i,)) for i in range(4)]
    for t in threads: t.start()
    for t in threads: t.join()
    motors.stop("test")
    assert wait_for(lambda: still(port), 0.5)
    assert len(port.threads) == 1 and not port.mixed
    assert motors.fault is None


def test_a_stop_waits_only_briefly_behind_a_failed_read(live):
    motors, port = live()
    motors.move(MotorCommand.forward(200, 2000))
    time.sleep(0.3)
    port.ignore_next_queries = 3  # one whole failed exchange: three tries, no reply
    assert wait_for(lambda: port.ignore_next_queries < 3, 0.2)
    asked = time.monotonic()
    motors.stop("test")
    assert wait_for(lambda: still(port), 1)
    assert time.monotonic() - asked < 0.3


@pytest.fixture
def frozen_terminal():
    """Writing to the log hangs, as it does after Ctrl-S or when an SSH session stalls."""
    hung, release = threading.Event(), threading.Event()

    class Frozen(logging.Handler):
        def emit(self, record):
            hung.set()
            release.wait(3)

    handler = Frozen()
    motor_controller.logger.addHandler(handler)
    yield hung
    release.set()
    motor_controller.logger.removeHandler(handler)


def test_an_obstacle_stops_the_car_even_if_the_terminal_is_frozen(live, frozen_terminal):
    blocked = []
    motors, port = live(guard=lambda left, right: blocked[0] if blocked else None)
    frozen_terminal.clear()
    motors.move(MotorCommand.forward(200, 2000))
    time.sleep(0.2)
    blocked.append("something is close")
    assert wait_for(lambda: still(port), 0.3)
    assert frozen_terminal.wait(0.5), "this test needs something to be logged"


def test_stop_works_even_if_the_terminal_is_frozen(live, frozen_terminal):
    motors, port = live()
    motors.move(MotorCommand.forward(200, 2000))
    time.sleep(0.2)
    threading.Thread(target=motors.stop, args=("test",), daemon=True).start()
    assert wait_for(lambda: still(port), 0.3)
    assert frozen_terminal.wait(0.5), "this test needs something to be logged"


def test_cleanup_in_the_middle_of_a_move_stops_the_motors(live):
    motors, port = live()
    motors.move(MotorCommand.forward(200, 2000))
    time.sleep(0.2)
    assert not still(port)
    motors.cleanup()
    assert still(port)
    assert motors.move(MotorCommand.forward(200, 500)) is False


def test_the_closing_flag_alone_stops_the_motors(live):
    """A signal handler can only set a flag, so the flag has to be enough."""
    motors, port = live()
    motors.move(MotorCommand.forward(200, 2000))
    time.sleep(0.2)
    motors.closing = True
    assert wait_for(lambda: still(port), 0.3)


def test_closing_keeps_trying_through_a_bad_moment(live):
    motors, port = live()
    motors.move(MotorCommand.forward(200, 2000))
    time.sleep(0.2)
    port.ignore_next_queries = 4
    motors.cleanup()
    assert still(port)
