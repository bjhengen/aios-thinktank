"""The Pi's side of the connection, against a real local socket."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import socket
import threading
import time

import pytest

from pi.config import config
from pi.network_client import NetworkClient
from shared.protocol import MotorCommand, SensorData


@pytest.fixture
def link():
    listener = socket.create_server(("127.0.0.1", 0))
    client = NetworkClient("127.0.0.1", listener.getsockname()[1])
    assert client.connect()
    server, _ = listener.accept()
    yield client, server, listener
    client.disconnect()
    server.close()
    listener.close()


def test_a_command_split_across_two_packets_survives_a_timeout_in_between(link):
    client, server, _ = link
    data = MotorCommand.forward(200, 1500).to_bytes() + MotorCommand.stop().to_bytes()
    server.sendall(data[:4])
    assert client.receive_command(timeout=0.05) is None
    server.sendall(data[4:])
    assert client.receive_command(timeout=0.5) == MotorCommand.forward(200, 1500)
    assert client.receive_command(timeout=0.5) == MotorCommand.stop()
    assert client.is_connected()


def test_garbage_drops_the_connection(link):
    client, server, _ = link
    server.sendall(bytes([200, 200, 1, 1, 7, 208] * 2))
    assert client.receive_command(timeout=0.5) is None
    assert not client.is_connected()


def test_a_closed_server_is_noticed(link):
    client, server, _ = link
    server.close()
    assert client.receive_command(timeout=0.5) is None
    assert not client.is_connected()


def test_a_big_picture_goes_out_even_after_a_very_short_receive_timeout(link):
    client, server, _ = link
    client.receive_command(timeout=0.001)
    picture = b"\xff\xd8" + bytes(4_000_000)
    got = []

    def slow_reader():
        time.sleep(0.2)
        total = 0
        while total < len(picture):
            total += len(server.recv(1 << 16))
        got.append(total)

    reader = threading.Thread(target=slow_reader)
    reader.start()
    assert client.send_frame(picture, SensorData(frame_id=1))
    reader.join(5)
    assert got


def test_leftover_bytes_do_not_carry_over_to_a_new_connection(link):
    client, server, listener = link
    server.sendall(MotorCommand.stop().to_bytes()[:3])
    client.receive_command(timeout=0.1)
    client.disconnect()
    assert client.connect()
    second, _ = listener.accept()
    second.sendall(MotorCommand.forward(100, 100).to_bytes())
    assert client.receive_command(timeout=0.5) == MotorCommand.forward(100, 100)
    second.close()


def test_reconnecting_gives_up_when_told_to():
    unused = socket.create_server(("127.0.0.1", 0))
    port = unused.getsockname()[1]
    unused.close()
    client = NetworkClient("127.0.0.1", port)
    stop_at = time.monotonic() + 0.3
    client.reconnect_loop(lambda: time.monotonic() < stop_at)
    assert time.monotonic() - stop_at < 0.5
    assert config.reconnect_delay > 1, "or this test proves nothing"
