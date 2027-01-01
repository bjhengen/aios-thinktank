"""
The server's control loop, its connection to the car, and the two together.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import queue
import signal
import socket
import subprocess
import threading
import time

import pytest

from server import server_control
from server.config import config
from server.network_server import CarConnection, NetworkServer
from server.server_control import ServerController
from shared.protocol import (
    COMMAND_SIZE, NOT_AN_ANSWER, Direction, FrameProtocol, MotorCommand, SensorData
)

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
JPEG = b'\xff\xd8\xff\xe0' + bytes(50) + b'\xff\xd9'
FORWARD = "OBSERVATION: clear floor\nASSESSMENT: clear\nLOCATION: office\nCOMMAND: 200,200,1,1,1000\nREASONING: go"
OPEN = dict(fc=1000, fl=1000, fr=1000, rl=1000, rr=1000, sl=1000, sr=1000)


def wait_for(condition, seconds=2.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.005)
    return bool(condition())


class FakeModel:
    model_name = "fake"

    def __init__(self, answer=FORWARD):
        self.answer, self.prompts = answer, []

    def process_frame(self, frame, prompt):
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def unload(self):
        pass


class FakeCar:
    """The car's end of a socket."""

    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.sock.settimeout(2)

    def send_picture(self, number, **distances):
        header = SensorData(**{**OPEN, **distances}, frame_id=number)
        self.sock.sendall(FrameProtocol.encode_frame_with_sensors(JPEG, header))

    def command(self, timeout=2.0):
        """The next command, or None if nothing comes."""
        self.sock.settimeout(timeout)
        data = b""
        try:
            while len(data) < COMMAND_SIZE:
                chunk = self.sock.recv(COMMAND_SIZE - len(data))
                if not chunk:
                    return None
                data += chunk
        except (socket.timeout, ConnectionResetError):
            return None
        return MotorCommand.from_bytes(data)


@pytest.fixture
def drive():
    """Start the AI control loop with a pretend model. Gives (controller, model, car)."""
    running = []

    def start(answer=FORWARD, **options):
        controller = ServerController(manual_mode=True, **options)  # skips the real model and the logger
        controller.manual_mode, controller.no_history = False, True
        controller.vision_model = model = FakeModel(answer)
        controller.network_server = NetworkServer("127.0.0.1", 0)
        controller.network_server.start()
        controller.running = True
        car = FakeCar(controller.network_server.server_socket.getsockname()[1])
        assert wait_for(controller.network_server.get_active_connection)
        thread = threading.Thread(target=controller.run_ai_control, args=("explore",), daemon=True)
        thread.start()
        running.append((controller, thread, car))
        return controller, model, car

    yield start
    for controller, thread, car in running:
        controller.running = False
        thread.join(3)
        controller.network_server.stop()
        car.sock.close()


# one answer for each picture

def test_each_picture_gets_one_answer_with_its_number(drive):
    _, _, car = drive()
    for number in (7, 8, 9):
        car.send_picture(number)
        command = car.command()
        assert command.frame_id == number and command.left_dir == Direction.FORWARD
        assert car.command(timeout=0.2) is None


def test_a_model_error_still_answers_the_picture_with_a_stop(drive):
    _, _, car = drive(answer=RuntimeError("model timed out"))
    car.send_picture(3)
    command = car.command()
    assert command.is_stop and command.frame_id == 3


def test_an_error_after_the_answer_does_not_send_a_second_one(drive):
    controller, _, car = drive()
    controller.command_generator.update_state = lambda parsed: 1 / 0
    car.send_picture(4)
    assert not car.command().is_stop
    assert car.command(timeout=0.3) is None


def test_only_the_newest_waiting_picture_is_answered(drive):
    controller, model, car = drive()
    thinking, release = threading.Event(), threading.Event()
    real = model.process_frame
    model.process_frame = lambda frame, prompt: (thinking.set(), release.wait(2), real(frame, prompt))[-1]
    car.send_picture(1)
    assert thinking.wait(2)
    car.send_picture(2)
    car.send_picture(3)
    time.sleep(0.2)
    release.set()
    assert [car.command().frame_id, car.command().frame_id] == [1, 3]


@pytest.mark.parametrize("sensor", ["fc", "fl", "fr"])
def test_forward_becomes_stop_where_the_car_would_refuse_anyway(drive, sensor):
    _, _, car = drive()
    car.send_picture(1, **{sensor: 190})
    assert car.command().is_stop
    car.send_picture(2, **{sensor: 210})
    assert not car.command().is_stop


# who is on the other end

def connect(payload):
    """A server connection that has just received this payload."""
    ours, theirs = socket.socketpair()
    conn = CarConnection(ours, ("test", 0))
    conn.start()
    if payload is not None:
        theirs.sendall(len(payload).to_bytes(4, "big") + payload)
    return conn, theirs


@pytest.mark.parametrize("payload", [
    b'\x53\x01' + bytes(18) + JPEG,   # the old car program
    JPEG,                             # a picture with no header
    b'\x53\x02' + bytes(3),           # cut short
    b'S',
    b'',
    SensorData(frame_id=0).to_bytes() + JPEG,  # unnumbered, so an answer would look like a manual command
])
def test_anything_but_this_version_of_the_car_is_turned_away(payload):
    conn, theirs = connect(payload)
    assert wait_for(lambda: not conn.is_alive())
    assert conn.get_frame(timeout=0.05) is None
    assert not conn.send_command(MotorCommand.forward(200, 500), NOT_AN_ANSWER)
    theirs.settimeout(1)
    assert theirs.recv(100) == b"", "the old car must not be sent a command it would misread"


def test_a_bad_picture_ends_that_connection_and_the_server_keeps_running(drive):
    controller, _, car = drive()
    car.sock.sendall((4).to_bytes(4, "big") + b"Sxxx")
    assert car.command(timeout=1) is None
    again = FakeCar(controller.network_server.server_socket.getsockname()[1])
    again.send_picture(1)
    assert again.command().frame_id == 1
    again.sock.close()


def test_forgetting_the_picture_number_is_an_error_not_a_manual_command():
    conn, _ = connect(None)
    with pytest.raises(TypeError):
        conn.send_command(MotorCommand.forward(200, 500))
    conn.stop()


def test_nothing_is_sent_until_the_car_has_shown_what_it_is():
    conn, theirs = connect(None)
    assert conn.send_command(MotorCommand.forward(200, 500), NOT_AN_ANSWER) is False
    conn.stop()


# "go to" is off, and the old map is left alone

@pytest.mark.parametrize("option", [["--goto", "kitchen"], ["--home"]])
def test_go_to_is_turned_off(option, monkeypatch, capsys):
    # Stand in for the controller: the real one would load a model on the GPU.
    monkeypatch.setattr(server_control, "ServerController",
                        lambda **options: pytest.fail("the server must not start"))
    monkeypatch.setattr(sys, "argv", ["server_control", *option])
    with pytest.raises(SystemExit) as stopped:
        server_control.main()
    assert stopped.value.code != 0
    assert "turned off" in capsys.readouterr().err


def test_go_to_cannot_be_reached_from_code_either(drive):
    controller, _, car = drive()
    with pytest.raises(RuntimeError, match="turned off"):
        controller.run_goto("kitchen")


def test_the_new_car_starts_a_new_map():
    assert os.path.basename(config.map_file) != "map_data.json"
    ignored = subprocess.run(["git", "check-ignore", "-q", config.map_file], cwd=REPO)
    assert ignored.returncode == 0, "maps describe the inside of the house and stay out of git"


# the real server loop and the real car program together

@pytest.fixture
def car_program(monkeypatch):
    from pi.car_hardware import CarHardware
    from pi.config import config as pi_config
    monkeypatch.setattr(pi_config, "reconnect_delay", 0.1)
    cars = []

    def start(port, distances):
        car = CarHardware(simulate=True)
        car.network.host, car.network.port = "127.0.0.1", port
        car.sensors.distances = lambda now=None: dict(distances)
        car.setup()
        thread = threading.Thread(target=car.run, daemon=True)
        thread.start()
        cars.append((car, thread))
        return car

    yield start
    for car, thread in cars:
        car.shut_down()
        thread.join(5)
        car.cleanup()


def test_the_server_and_the_car_drive_together(drive, car_program):
    controller, model, spare = drive()
    spare.sock.close()
    world = dict.fromkeys(OPEN, 100.0)
    car = car_program(controller.network_server.server_socket.getsockname()[1], world)
    port = car.motors._port
    start = port.count[0]
    assert wait_for(lambda: len(model.prompts) >= 3, 6)
    port.catch_up()
    assert port.count[0] - start > 2000       # it has been going forward
    world['fc'] = 10.0
    assert wait_for(lambda: car.motors.heading() == (0, 0), 1)
    time.sleep(0.3)
    port.catch_up()
    parked = port.count[0]
    nearest = parked
    for _ in range(20):
        time.sleep(0.1)
        port.catch_up()
        nearest = max(nearest, port.count[0])
    assert nearest == parked                  # it won't drive at the obstacle
    assert port.count[0] < parked             # and it backs away, being too close to turn
    assert car.motors.fault is None


def test_manual_mode_drives_the_car(car_program, monkeypatch):
    controller = ServerController(manual_mode=True)
    controller.network_server = NetworkServer("127.0.0.1", 0)
    controller.network_server.start()
    controller.running = True
    car = car_program(controller.network_server.server_socket.getsockname()[1], dict.fromkeys(OPEN, 100.0))
    assert wait_for(lambda: controller.network_server.get_active_connection()
                    and controller.network_server.get_active_connection().ready, 3)
    seen = []

    def typing(*_):
        """What a person types, and what the wheels were doing just before."""
        time.sleep(0.4)
        seen.append(car.motors.heading())
        if len(seen) > len(lines):
            raise EOFError
        return lines[len(seen) - 1]

    lines = ["forward 200", "left 150", "stop"]
    monkeypatch.setattr("builtins.input", typing)
    controller.run_manual_control()
    controller.network_server.stop()
    parked, forward, left, stopped = seen
    assert parked == (0, 0) and stopped == (0, 0)
    assert forward[0] == forward[1] > 0
    assert left[0] < 0 < left[1]


# things typed or sent while there is no car to act on them

@pytest.fixture
def manual(monkeypatch):
    """Manual mode with a pretend keyboard. Gives (controller, type_line)."""
    controller = ServerController(manual_mode=True)
    controller.network_server = NetworkServer("127.0.0.1", 0)
    controller.network_server.start()
    controller.running = True
    typed = queue.Queue()

    def keyboard(*_):
        line = typed.get()
        if line is None:
            raise EOFError
        return line

    monkeypatch.setattr("builtins.input", keyboard)
    thread = threading.Thread(target=controller.run_manual_control, daemon=True)
    thread.start()

    def type_line(line):
        typed.put(line)
        assert wait_for(typed.empty, 3), "the line was left waiting in the terminal"

    yield controller, type_line
    controller.running = False
    typed.put(None)
    thread.join(3)
    controller.network_server.stop()


def test_a_command_typed_while_no_car_is_connected_is_never_sent_later(manual):
    controller, type_line = manual
    type_line("forward 200")
    type_line("forward 200")
    car = FakeCar(controller.network_server.server_socket.getsockname()[1])
    car.send_picture(1)
    assert car.command(timeout=1.5) is None
    type_line("forward 150")
    assert car.command().left_speed == 150


def test_a_typing_mistake_does_not_end_manual_mode(manual):
    controller, type_line = manual
    car = FakeCar(controller.network_server.server_socket.getsockname()[1])
    car.send_picture(1)
    assert wait_for(lambda: getattr(controller.network_server.get_active_connection(), "ready", False))
    for line in ("forward 2oo", "forward 999", "left 200 long", "", "1,2,3,4,5"):
        type_line(line)
    type_line("forward 150")
    assert car.command().left_speed == 150


def test_the_newest_connection_is_the_one_in_use():
    """After the Pi loses power its old connection can look alive for a while."""
    server = NetworkServer("127.0.0.1", 0)
    server.start()
    try:
        port = server.server_socket.getsockname()[1]
        old = FakeCar(port)
        assert wait_for(server.get_active_connection)
        first = server.get_active_connection()
        new = FakeCar(port)
        assert wait_for(lambda: server.get_active_connection() is not first)
        assert server.get_active_connection().is_alive()
        old.sock.close(), new.sock.close()
    finally:
        server.stop()


def test_something_that_only_connects_does_not_take_over_from_the_car(manual):
    """A network scanner, for example, or an old car that is about to be turned away."""
    controller, type_line = manual
    server = controller.network_server
    port = server.server_socket.getsockname()[1]
    car = FakeCar(port)
    car.send_picture(1)
    assert wait_for(lambda: getattr(server.get_active_connection(), "ready", False))
    stranger = FakeCar(port)
    assert wait_for(lambda: len(server.connections) == 2)
    type_line("forward 150")
    assert car.command().left_speed == 150
    type_line("stop")
    assert car.command().is_stop
    stranger.sock.close()


def test_a_typed_stop_reaches_every_car(manual):
    controller, type_line = manual
    server = controller.network_server
    cars = [FakeCar(server.server_socket.getsockname()[1]) for _ in range(2)]
    for car in cars:
        car.send_picture(1)
    assert wait_for(lambda: len(server.connections) == 2 and all(c.ready for c in server.connections))
    type_line("stop")
    assert all(car.command().is_stop for car in cars)


def test_both_ends_give_up_on_a_link_that_has_gone_quiet():
    """Otherwise a command held up by the Wi-Fi moves the car when the link comes back."""
    from pi.network_client import NetworkClient
    server = NetworkServer("127.0.0.1", 0)
    server.start()
    client = NetworkClient()
    client.host, client.port = "127.0.0.1", server.server_socket.getsockname()[1]
    try:
        assert client.connect()
        assert wait_for(server.get_active_connection)
        for sock in (client.socket, server.get_active_connection().conn):
            assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT) == 2000
            assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
            assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE) <= 2
            assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL) <= 2
    finally:
        client.disconnect()
        server.stop()


# stopping the server

AI_MODE = """
import time
from server import server_control
class Model:
    model_name = "fake"
    def __init__(self, *a, **k): pass
    def load(self): pass
    def unload(self): pass
    def process_frame(self, *a, **k): return {answer!r}
    process_with_history = process_frame
server_control.VisionModel = Model
server_control.main()
"""


@pytest.mark.parametrize("mode", ["manual", "ai"])
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_stopping_the_server_stops_the_car_at_once(mode, sig, tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    run = ["-m", "server.server_control", "--manual"] if mode == "manual" else ["-c", AI_MODE.format(answer=FORWARD)]
    server = subprocess.Popen([sys.executable, *run, "--host", "127.0.0.1", "--port", str(port)],
                              cwd=tmp_path, env={**os.environ, "PYTHONPATH": REPO}, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        cars = []

        def connected():
            try:
                cars.append(FakeCar(port))
                return True
            except ConnectionRefusedError:
                return False

        assert wait_for(connected, 10)
        car = cars[0]
        car.send_picture(1)
        time.sleep(0.3)
        if mode == "manual":
            server.stdin.write("forward 200\n")
            server.stdin.flush()
        assert not car.command(timeout=3).is_stop
        # Python can sit on a signal that lands just before it starts waiting for
        # a typed line, so give it the time any person would.
        time.sleep(0.3)
        server.send_signal(sig)
        stop = car.command(timeout=0.5)
        assert stop and stop.is_stop
        assert server.wait(5) == 0
        assert "Traceback" not in server.stdout.read()
    finally:
        server.kill()
        server.wait()


# walls

def test_a_model_that_keeps_driving_at_a_wall_gets_turned_away_from_it(drive):
    _, _, car = drive()
    commands = []
    for number in range(1, 5):
        car.send_picture(number, fc=160)
        commands.append(car.command())
    assert not any(c.left_dir == c.right_dir == Direction.FORWARD for c in commands)
    assert any(not c.is_stop for c in commands), "it would sit at the wall forever"
