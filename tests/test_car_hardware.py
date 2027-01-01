"""
The car's main loop with simulated motors, sensors and camera, talking to a
scripted server.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import signal
import subprocess
import threading
import time

import pytest

from pi.car_hardware import CarHardware
from pi.config import config
from server.network_server import NetworkServer
from shared.drive_config import STOP_DISTANCE_CM, TURN_STOP_DISTANCE_CM
from shared.protocol import NOT_AN_ANSWER, MotorCommand

REPO = os.path.join(os.path.dirname(__file__), '..')
CLEAR = dict.fromkeys(('fc', 'fl', 'fr', 'rl', 'rr', 'sl', 'sr'), 100.0)


def wait_for(condition, seconds=2.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.005)
    return bool(condition())


class Session:
    """A running car and the server end of its connection."""

    def __init__(self):
        self.server = NetworkServer("127.0.0.1", 0)
        self.server.start()
        self.car = CarHardware(simulate=True)
        self.car.network.host = "127.0.0.1"
        self.car.network.port = self.server.server_socket.getsockname()[1]
        self.world = dict(CLEAR)
        self.car.sensors.distances = lambda now=None: dict(self.world)
        self.car.setup()
        self.port = self.car.motors._port
        self.thread = threading.Thread(target=self.car.run, daemon=True)
        self.thread.start()
        assert wait_for(self.server.get_active_connection)
        self.conn = self.server.get_active_connection()

    def picture(self, timeout=3.0):
        """The next picture's number, or None."""
        result = self.conn.get_frame(timeout=timeout)
        return result[0].frame_id if result else None

    def send(self, command, frame_id=NOT_AN_ANSWER):
        assert self.conn.send_command(command, frame_id)

    @property
    def wheels(self):
        self.port.catch_up()
        return [self.port.wheel_speed(m) for m in (0, 1)]

    def moving(self, within=0.5):
        return wait_for(lambda: any(self.wheels), within)

    def still(self, within=0.5):
        return wait_for(lambda: not any(self.wheels), within)

    def close(self):
        self.car.shut_down()
        self.thread.join(5)
        self.car.cleanup()
        self.server.stop()


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(config, "reconnect_delay", 0.1)
    s = Session()
    yield s
    s.close()


# stop and look

def test_one_picture_then_nothing_until_it_is_answered(session):
    assert session.picture()
    assert session.picture(timeout=0.6) is None


def test_the_next_picture_comes_only_after_the_move_has_ended(session):
    number = session.picture()
    session.send(MotorCommand.forward(200, 700), number)
    assert session.moving()
    assert session.picture(timeout=0.4) is None
    assert session.picture() == number + 1
    assert not any(session.wheels)


def test_an_answer_to_an_older_picture_is_thrown_away(session):
    first = session.picture()
    session.send(MotorCommand.stop(), first)
    second = session.picture()
    session.send(MotorCommand.forward(200, 700), first)
    assert not session.moving(within=0.4)
    session.send(MotorCommand.forward(200, 300), second)
    assert session.moving()


def test_an_extra_answer_during_a_move_is_thrown_away(session):
    number = session.picture()
    session.send(MotorCommand.forward(200, 400), number)
    session.send(MotorCommand.rotate_left(200, 2000), number)
    assert session.moving()
    assert session.wheels[0] > 0
    assert session.picture(timeout=1.5) == number + 1


def test_no_answer_brings_a_new_picture(session, monkeypatch):
    first = session.picture()
    monkeypatch.setattr(config, "answer_timeout", 0.2)
    session.send(MotorCommand.stop(), first)  # start the next wait with the shorter limit
    second = session.picture()
    third = session.picture(timeout=1.5)
    assert third == second + 1


def test_picture_numbers_wrap_without_using_zero(session):
    number = session.picture()
    session.car._frame_id = 65_534
    session.send(MotorCommand.stop(), number)
    assert session.picture() == 65_535
    session.send(MotorCommand.stop(), 65_535)
    assert session.picture() == 1


# manual mode

def test_a_manual_command_moves_the_car_without_answering_a_picture(session):
    session.picture()
    session.send(MotorCommand.forward(200, 500))
    assert session.moving()
    assert session.still(within=0.8)


def test_a_manual_command_replaces_the_move_in_progress(session):
    session.picture()
    session.send(MotorCommand.forward(200, 2000))
    assert session.moving()
    session.send(MotorCommand.rotate_left(200, 1000))
    assert wait_for(lambda: session.wheels[0] < 0 < session.wheels[1], 0.3)


def test_a_manual_stop_stops_at_once(session):
    session.picture()
    session.send(MotorCommand.forward(200, 0))
    assert session.moving()
    session.send(MotorCommand.stop())
    assert session.still(within=0.3)


def test_a_manual_move_with_no_duration_still_ends_at_two_seconds(session):
    session.picture()
    session.send(MotorCommand.forward(200, 0))
    assert session.moving()
    began = time.monotonic()
    assert session.still(within=2.5)
    assert 1.7 < time.monotonic() - began < 2.3


# obstacles, by direction

@pytest.mark.parametrize("command,sensor,limit", [
    (MotorCommand.forward(200, 500), 'fc', STOP_DISTANCE_CM),
    (MotorCommand.forward(200, 500), 'fl', STOP_DISTANCE_CM),
    (MotorCommand.forward(200, 500), 'fr', STOP_DISTANCE_CM),
    (MotorCommand.backward(200, 500), 'rl', STOP_DISTANCE_CM),
    (MotorCommand.backward(200, 500), 'rr', STOP_DISTANCE_CM),
    (MotorCommand.rotate_left(200, 500), 'sl', TURN_STOP_DISTANCE_CM),
    (MotorCommand.rotate_left(200, 500), 'sr', TURN_STOP_DISTANCE_CM),
    (MotorCommand.rotate_right(200, 500), 'fc', TURN_STOP_DISTANCE_CM),
    (MotorCommand.rotate_right(200, 500), 'rl', TURN_STOP_DISTANCE_CM),
])
@pytest.mark.parametrize("state", ["close", "touching", "dead"])
def test_it_will_not_move_toward_something_close_or_a_dead_sensor(command, sensor, limit, state):
    car = CarHardware(simulate=True)
    world = dict(CLEAR)
    car.sensors.distances = lambda now=None: world
    from pi.motor_controller import wheel_targets
    assert car.why_blocked(*wheel_targets(command)) is None
    if state == "dead":
        del world[sensor]
    else:
        world[sensor] = 0.5 if state == "touching" else limit - 0.1
    assert car.why_blocked(*wheel_targets(command))
    world[sensor] = limit + 0.1
    assert car.why_blocked(*wheel_targets(command)) is None


@pytest.mark.parametrize("front", [0.5, None])
def test_something_touching_the_front_still_lets_it_back_away(session, front):
    if front is None:
        del session.world['fc']
    else:
        session.world.update(fc=front, fl=front, fr=front)
    number = session.picture()
    session.send(MotorCommand.forward(200, 500), number)
    assert not session.moving(within=0.3)
    session.send(MotorCommand.backward(200, 500), session.picture())
    assert session.moving()
    assert max(session.wheels) < 0


def test_an_obstacle_that_appears_during_a_move_stops_it_and_the_car_looks_again(session):
    number = session.picture()
    session.send(MotorCommand.forward(200, 2000), number)
    assert session.moving()
    session.world['fc'] = 15.0
    assert session.still(within=0.2)
    assert session.picture(timeout=1) == number + 1


def test_the_picture_header_carries_the_readings(session):
    session.send(MotorCommand.stop(), session.picture())
    session.car.sensors.header_values = lambda now=None: dict(fc=111, fl=0, fr=4000, rl=1, rr=5, sl=6, sr=7)
    data, _ = session.conn.get_frame(timeout=3)
    session.send(MotorCommand.stop(), data.frame_id)
    data, _ = session.conn.get_frame(timeout=3)
    assert (data.fc, data.fl, data.fr, data.rl, data.rr, data.sl, data.sr) == (111, 0, 4000, 1, 5, 6, 7)


def test_the_car_settles_before_it_takes_the_next_picture(session, monkeypatch):
    monkeypatch.setattr(config, "settle_time", 0.6)
    session.send(MotorCommand.forward(200, 200), session.picture())
    assert session.moving() and session.still()
    assert session.picture(timeout=0.4) is None
    assert session.picture()


def test_a_stop_from_the_server_ends_a_move_whatever_picture_it_answers(session):
    number = session.picture()
    session.send(MotorCommand.forward(200, 2000), number)
    assert session.moving()
    session.send(MotorCommand.stop(), number)
    assert session.still(within=0.3)


def test_the_sensors_facing_the_motion_are_read_first(session):
    session.send(MotorCommand.forward(200, 2000), session.picture())
    assert session.moving()
    assert set(session.car.sensors.watching()) == {'fc', 'fl', 'fr'}


# a wheel that doesn't start

def test_after_a_failed_start_the_car_looks_again_before_it_moves(session):
    session.port.false_overcurrent[1] = True
    first = session.picture()
    session.send(MotorCommand.forward(200, 2000), first)
    second = session.picture(timeout=1.5)
    assert second and second != first
    assert session.still(0) and session.car.motors.fault is None
    session.port.false_overcurrent[1] = False
    session.send(MotorCommand.forward(200, 1000), second)
    assert session.moving() and session.picture()
    assert session.car.motors.failed_start is None


# losing things

def test_losing_the_server_stops_the_move_and_the_car_reconnects(session):
    session.send(MotorCommand.forward(200, 2000), session.picture())
    assert session.moving()
    threading.Thread(target=session.conn.stop, daemon=True).start()
    assert session.still(within=0.4)
    assert wait_for(lambda: session.server.get_active_connection() not in (None, session.conn), 3)


def test_the_estop_locks_the_car_and_it_leaves_the_server(session):
    session.send(MotorCommand.forward(200, 2000), session.picture())
    assert session.moving()
    session.port.estop_latched = True
    assert wait_for(lambda: session.car.motors.fault, 0.5)
    session.port.estop_latched = False
    assert wait_for(lambda: session.server.get_active_connection() is None, 2)
    time.sleep(0.5)
    assert session.still(0) and session.server.get_active_connection() is None
    assert session.thread.is_alive(), "it stays locked until Brian stops it"


# shutting down

def test_shut_down_only_sets_flags():
    """It runs inside a signal handler, where taking a lock can hang the program."""
    car = CarHardware(simulate=True)
    with car.motors._changed:
        done = threading.Thread(target=car.shut_down)
        done.start()
        done.join(1)
        assert not done.is_alive()
    assert car.motors.closing and not car.running


def test_a_signal_during_setup_is_not_forgotten():
    car = CarHardware(simulate=True)
    car.shut_down()
    began = time.monotonic()
    car.run()
    assert time.monotonic() - began < 1


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_signals_stop_the_motors_and_end_the_program(sig):
    server = NetworkServer("127.0.0.1", 0)
    server.start()
    port = server.server_socket.getsockname()[1]
    car = subprocess.Popen(
        [sys.executable, "-u", "-m", "pi.car_hardware", "--simulate", "--server", "127.0.0.1", "--port", str(port)],
        cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert wait_for(server.get_active_connection, 10)
        conn = server.get_active_connection()
        data, _ = conn.get_frame(timeout=5)
        conn.send_command(MotorCommand.forward(200, 2000), data.frame_id)
        time.sleep(0.5)
        began = time.monotonic()
        car.send_signal(sig)
        output, _ = car.communicate(timeout=5)
        assert time.monotonic() - began < 2
        assert car.returncode == 0, output
        assert "Motors stopped" in output
        assert "Traceback" not in output
    finally:
        car.kill()
        server.stop()


def test_ctrl_c_while_looking_for_the_server_ends_the_program():
    car = subprocess.Popen(
        [sys.executable, "-u", "-m", "pi.car_hardware", "--simulate", "--server", "127.0.0.1", "--port", "1"],
        cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        time.sleep(1.5)
        car.send_signal(signal.SIGINT)
        output, _ = car.communicate(timeout=4)
        assert car.returncode == 0, output
    finally:
        car.kill()


# no quiet switch to pretend hardware

def test_a_missing_camera_library_is_an_error():
    from pi import camera_streamer
    if camera_streamer.Picamera2 is not None:
        pytest.skip("this machine has a camera library")
    with pytest.raises(RuntimeError):
        camera_streamer.CameraStreamer(simulate=False).setup()


def test_the_motors_are_never_opened_if_the_sensors_fail():
    car = CarHardware(simulate=True)
    opened = []
    car.motors._open_port = lambda: opened.append(1)
    car.sensors.setup = lambda: 1 / 0
    with pytest.raises(ZeroDivisionError):
        car.setup()
    assert not opened
    car.cleanup()


def test_the_motor_test_does_not_pass_if_a_wheel_did_not_start():
    car = CarHardware(simulate=True)
    car.motors.setup()
    car.motors._port.false_overcurrent[0] = True
    assert car.test_motors(ask=lambda prompt: "up", seconds=0.5) is False
    assert car.motors.fault is None, "one failed start doesn't lock the car"
    car.cleanup()


def test_the_motor_test_runs_each_direction_with_the_wheels_up():
    car = CarHardware(simulate=True)
    car.sensors.distances = lambda now=None: {}  # no sensors needed with the wheels off the floor
    seen = []
    car.motors.setup()
    real = car.motors.move
    car.motors.move = lambda c: (seen.append(c), real(c))[1]
    assert car.test_motors(ask=lambda prompt: "up", seconds=0.1)
    assert len(seen) == 4
    seen.clear()
    assert not car.test_motors(ask=lambda prompt: "", seconds=0.1)
    assert not seen
    car.cleanup()
