#!/usr/bin/env python3
"""
Test the communication protocol.
"""

import sys
import os

# Add parent directory to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import pytest

from shared.protocol import (
    MotorCommand, Direction, FrameProtocol, SensorData,
    COMMAND_SIZE, SENSOR_HEADER_SIZE, SENSOR_MAGIC
)


def test_motor_command():
    """Test motor command encoding/decoding."""
    print("Testing MotorCommand...")

    # Test basic command (with default duration=0)
    cmd = MotorCommand(200, 200, Direction.FORWARD, Direction.FORWARD)
    data = cmd.to_bytes()
    assert len(data) == COMMAND_SIZE, f"Expected {COMMAND_SIZE} bytes, got {len(data)}"

    cmd2 = MotorCommand.from_bytes(data)
    assert cmd.left_speed == cmd2.left_speed
    assert cmd.right_speed == cmd2.right_speed
    assert cmd.left_dir == cmd2.left_dir
    assert cmd.right_dir == cmd2.right_dir
    assert cmd.duration_ms == cmd2.duration_ms == 0

    print("  ✓ Basic encoding/decoding works")

    # Test command with duration
    cmd_duration = MotorCommand(180, 180, Direction.FORWARD, Direction.FORWARD, 2500)
    data_duration = cmd_duration.to_bytes()
    cmd_duration2 = MotorCommand.from_bytes(data_duration)
    assert cmd_duration2.duration_ms == 2500

    print("  ✓ Duration encoding/decoding works")

    # Test helper methods
    forward = MotorCommand.forward(180, 1500)
    assert forward.left_speed == 180
    assert forward.right_speed == 180
    assert forward.left_dir == Direction.FORWARD
    assert forward.right_dir == Direction.FORWARD
    assert forward.duration_ms == 1500

    print("  ✓ Helper methods work")

    # Test validation
    try:
        bad_cmd = MotorCommand(300, 200, Direction.FORWARD, Direction.FORWARD)
        bad_cmd.validate()
        assert False, "Should have raised ValueError"
    except ValueError:
        print("  ✓ Validation works")

    print("MotorCommand tests passed!\n")


def test_frame_protocol():
    """Test frame encoding/decoding."""
    print("Testing FrameProtocol...")

    # Create fake JPEG data
    fake_jpeg = b'\xff\xd8\xff\xe0' + b'\x00' * 100 + b'\xff\xd9'

    # Encode
    encoded = FrameProtocol.encode_frame(fake_jpeg)
    assert len(encoded) == len(fake_jpeg) + 4

    # Decode size
    header = encoded[:4]
    size = FrameProtocol.decode_frame_size(header)
    assert size == len(fake_jpeg)

    # Extract data
    data = encoded[4:]
    assert data == fake_jpeg

    print("  ✓ Frame encoding/decoding works")
    print("FrameProtocol tests passed!\n")


def test_sensor_data():
    """Test SensorData encoding/decoding."""
    print("Testing SensorData...")

    # Test basic round-trip
    sd = SensorData(fc=0, fl=450, fr=320, rl=1200, rr=800)
    data = sd.to_bytes()
    assert len(data) == SENSOR_HEADER_SIZE, f"Expected {SENSOR_HEADER_SIZE} bytes, got {len(data)}"
    assert data[:2] == SENSOR_MAGIC

    sd2 = SensorData.from_bytes(data)
    assert sd2.fc == 0
    assert sd2.fl == 450
    assert sd2.fr == 320
    assert sd2.rl == 1200
    assert sd2.rr == 800

    print("  ✓ SensorData round-trip works")

    # Test empty sensor data
    empty = SensorData.empty()
    assert empty.fc == 0
    assert empty.fl == 0
    data_empty = empty.to_bytes()
    empty2 = SensorData.from_bytes(data_empty)
    assert empty2.fc == 0 and empty2.fl == 0

    print("  ✓ SensorData.empty() works")

    # Test to_dict conversion (mm to cm, 0 = None)
    sd = SensorData(fc=0, fl=150, fr=0, rl=300, rr=50)
    d = sd.to_dict()
    assert d['fc'] is None  # 0 → None
    assert d['fl'] == 15.0  # 150mm → 15.0cm
    assert d['fr'] is None  # 0 → None
    assert d['rl'] == 30.0  # 300mm → 30.0cm
    assert d['rr'] == 5.0   # 50mm → 5.0cm

    print("  ✓ SensorData.to_dict() works")

    # Test invalid magic
    bad_data = b'\x00\x00' + b'\x00' * 18
    try:
        SensorData.from_bytes(bad_data)
        assert False, "Should have raised ValueError"
    except ValueError:
        pass

    print("  ✓ Invalid magic rejected")

    # Test too-short data
    try:
        SensorData.from_bytes(b'\x53\x01\x00')
        assert False, "Should have raised ValueError"
    except ValueError:
        pass

    print("  ✓ Short data rejected")

    print("SensorData tests passed!\n")


def test_frame_with_sensors():
    """Test frame encoding/decoding with sensor data."""
    print("Testing frame+sensors...")

    fake_jpeg = b'\xff\xd8\xff\xe0' + b'\x00' * 100 + b'\xff\xd9'
    sd = SensorData(fc=0, fl=250, fr=180, rl=500, rr=400)

    # Encode frame with sensors
    encoded = FrameProtocol.encode_frame_with_sensors(fake_jpeg, sd)
    # Format: [4-byte size][20-byte sensor header][JPEG]
    expected_size = 4 + SENSOR_HEADER_SIZE + len(fake_jpeg)
    assert len(encoded) == expected_size, f"Expected {expected_size}, got {len(encoded)}"

    # Decode size header
    size = FrameProtocol.decode_frame_size(encoded[:4])
    assert size == SENSOR_HEADER_SIZE + len(fake_jpeg)

    # Decode payload
    payload = encoded[4:]
    sd2, jpeg2 = FrameProtocol.decode_frame_payload(payload)
    assert jpeg2 == fake_jpeg
    assert sd2.fl == 250
    assert sd2.fr == 180
    assert sd2.rl == 500
    assert sd2.rr == 400

    print("  ✓ Frame+sensors round-trip works")

    # Test backward compatibility: plain JPEG without sensor header
    plain_encoded = FrameProtocol.encode_frame(fake_jpeg)
    plain_payload = plain_encoded[4:]
    sd3, jpeg3 = FrameProtocol.decode_frame_payload(plain_payload)
    assert jpeg3 == fake_jpeg
    assert sd3.fc == 0 and sd3.fl == 0  # Empty sensor data

    print("  ✓ Backward compatibility (plain JPEG) works")

    print("Frame+sensors tests passed!\n")


def test_command_carries_the_picture_it_answers():
    cmd = MotorCommand.forward(200, 1000)
    assert cmd.frame_id == 0  # not an answer to a picture
    cmd.frame_id = 40_000
    assert MotorCommand.from_bytes(cmd.to_bytes()) == cmd


def test_command_bytes_from_the_old_program_are_rejected():
    old_format = bytes([200, 200, 1, 1, 0x07, 0xD0])
    with pytest.raises(ValueError):
        MotorCommand.from_bytes(old_format)
    with pytest.raises(ValueError):
        MotorCommand.from_bytes((old_format * 2)[:COMMAND_SIZE])


@pytest.mark.parametrize("cmd,stops", [
    (MotorCommand.stop(), True),
    (MotorCommand(200, 200, Direction.STOP, Direction.STOP), True),
    (MotorCommand(0, 0, Direction.FORWARD, Direction.FORWARD), True),
    (MotorCommand(0, 200, Direction.STOP, Direction.FORWARD), False),
    (MotorCommand.rotate_left(200), False),
])
def test_is_stop(cmd, stops):
    assert cmd.is_stop == stops


def test_sensor_header_carries_seven_distances_and_the_picture_number_in_20_bytes():
    sd = SensorData(fc=110, fl=120, fr=130, rl=140, rr=150, sl=160, sr=170, frame_id=65_535)
    data = sd.to_bytes()
    assert len(data) == SENSOR_HEADER_SIZE == 20
    assert SensorData.from_bytes(data) == sd
    assert sd.to_dict() == dict(fc=11.0, fl=12.0, fr=13.0, rl=14.0, rr=15.0, sl=16.0, sr=17.0)


def test_picture_header_from_the_old_program_is_rejected():
    old_header = b'\x53\x01' + bytes(18)
    with pytest.raises(ValueError):
        FrameProtocol.decode_frame_payload(old_header + b'\xff\xd8')


if __name__ == "__main__":
    test_motor_command()
    test_frame_protocol()
    test_sensor_data()
    test_frame_with_sensors()
    print("All protocol tests passed!")
