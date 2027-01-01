"""
Communication protocol definitions for AI Car Control System.

This module defines the binary protocol for communication between
the server (AI) and the Raspberry Pi (hardware proxy).
"""

import struct
from enum import IntEnum
from typing import Dict, Optional, Tuple
from dataclasses import dataclass, field


class Direction(IntEnum):
    """Motor direction values."""
    BACKWARD = 0
    FORWARD = 1
    STOP = 2


COMMAND_MAGIC = b'C\x02'  # 'C' + version 2
COMMAND_FORMAT = '>2sBBBBHH'
COMMAND_SIZE = struct.calcsize(COMMAND_FORMAT)
NOT_AN_ANSWER = 0  # frame_id of a command that doesn't answer a picture, which the car acts on at once


@dataclass
class MotorCommand:
    """
    Motor command for the left and right wheels.

    Attributes:
        left_speed: Left side speed (0-255)
        right_speed: Right side speed (0-255)
        left_dir: Left side direction (Direction enum)
        right_dir: Right side direction (Direction enum)
        duration_ms: Duration in milliseconds (0 = run until next command).
            The Pi ends every move at MAX_MOVE_MS either way.
        frame_id: The picture this command answers, or NOT_AN_ANSWER
    """
    left_speed: int
    right_speed: int
    left_dir: Direction
    right_dir: Direction
    duration_ms: int = 0  # 0 means run until next command
    frame_id: int = NOT_AN_ANSWER

    def validate(self) -> None:
        """Validate command values are in acceptable ranges."""
        if not (0 <= self.left_speed <= 255):
            raise ValueError(f"Invalid left_speed: {self.left_speed}")
        if not (0 <= self.right_speed <= 255):
            raise ValueError(f"Invalid right_speed: {self.right_speed}")
        if self.left_dir not in Direction:
            raise ValueError(f"Invalid left_dir: {self.left_dir}")
        if self.right_dir not in Direction:
            raise ValueError(f"Invalid right_dir: {self.right_dir}")
        if not (0 <= self.duration_ms <= 65535):
            raise ValueError(f"Invalid duration_ms: {self.duration_ms}")
        if not (0 <= self.frame_id <= 65535):
            raise ValueError(f"Invalid frame_id: {self.frame_id}")

    @property
    def is_stop(self) -> bool:
        """True if neither wheel is asked to turn."""
        return all(speed == 0 or direction == Direction.STOP
                   for speed, direction in ((self.left_speed, self.left_dir),
                                            (self.right_speed, self.right_dir)))

    def to_bytes(self) -> bytes:
        """
        Convert command to 10-byte binary format.

        Format: [2-byte magic, left_speed, right_speed, left_dir, right_dir,
                 duration_ms (2 bytes), frame_id (2 bytes)]
        """
        self.validate()
        return struct.pack(COMMAND_FORMAT,
                          COMMAND_MAGIC,
                          self.left_speed,
                          self.right_speed,
                          self.left_dir.value,
                          self.right_dir.value,
                          self.duration_ms,
                          self.frame_id)

    @classmethod
    def from_bytes(cls, data: bytes) -> 'MotorCommand':
        """
        Parse command from 10-byte binary format.

        Args:
            data: 10 bytes containing motor command

        Returns:
            MotorCommand instance
        """
        if len(data) != COMMAND_SIZE:
            raise ValueError(f"Expected {COMMAND_SIZE} bytes, got {len(data)}")

        magic, left_speed, right_speed, left_dir, right_dir, duration_ms, frame_id = \
            struct.unpack(COMMAND_FORMAT, data)
        if magic != COMMAND_MAGIC:
            raise ValueError(f"Not a command from this version of the server: {magic!r}")
        return cls(
            left_speed=left_speed,
            right_speed=right_speed,
            left_dir=Direction(left_dir),
            right_dir=Direction(right_dir),
            duration_ms=duration_ms,
            frame_id=frame_id
        )

    @classmethod
    def stop(cls) -> 'MotorCommand':
        """Create a stop command (all motors stopped)."""
        return cls(0, 0, Direction.STOP, Direction.STOP, 0)

    @classmethod
    def forward(cls, speed: int = 200, duration_ms: int = 0) -> 'MotorCommand':
        """Create a forward movement command."""
        return cls(speed, speed, Direction.FORWARD, Direction.FORWARD, duration_ms)

    @classmethod
    def backward(cls, speed: int = 200, duration_ms: int = 0) -> 'MotorCommand':
        """Create a backward movement command."""
        return cls(speed, speed, Direction.BACKWARD, Direction.BACKWARD, duration_ms)

    @classmethod
    def rotate_left(cls, speed: int = 150, duration_ms: int = 0) -> 'MotorCommand':
        """Create a rotate left command."""
        return cls(speed, speed, Direction.BACKWARD, Direction.FORWARD, duration_ms)

    @classmethod
    def rotate_right(cls, speed: int = 150, duration_ms: int = 0) -> 'MotorCommand':
        """Create a rotate right command."""
        return cls(speed, speed, Direction.FORWARD, Direction.BACKWARD, duration_ms)


# Sensor data constants
SENSOR_MAGIC = b'\x53\x02'  # 'S' + version 2
SENSOR_FORMAT = '>2s7HH2x'
SENSOR_HEADER_SIZE = struct.calcsize(SENSOR_FORMAT)  # 20
SENSOR_KEYS = ['fc', 'fl', 'fr', 'rl', 'rr', 'sl', 'sr']
NOTHING_IN_RANGE_CM = 400  # what a working sensor reports when it sees nothing


@dataclass
class SensorData:
    """
    Ultrasonic sensor distances for 7 positions, and the number of the picture sent with them.

    Distances are stored in millimeters as uint16. 0 means the sensor isn't
    answering, and 4000 means it sees nothing in range.
    Binary format (20 bytes): [2-byte magic][7 x uint16 distances][uint16 frame_id][2 bytes reserved]
    """
    fc: int = 0  # Front Center
    fl: int = 0  # Front Left
    fr: int = 0  # Front Right
    rl: int = 0  # Rear Left
    rr: int = 0  # Rear Right
    sl: int = 0  # Left Side
    sr: int = 0  # Right Side
    frame_id: int = 0

    def to_bytes(self) -> bytes:
        """Serialize to 20-byte binary format."""
        return struct.pack(SENSOR_FORMAT, SENSOR_MAGIC,
                           *(getattr(self, key) for key in SENSOR_KEYS), self.frame_id)

    @classmethod
    def from_bytes(cls, data: bytes) -> 'SensorData':
        """Deserialize from 20-byte binary format."""
        if len(data) < SENSOR_HEADER_SIZE:
            raise ValueError(f"Expected {SENSOR_HEADER_SIZE} bytes, got {len(data)}")
        magic, *distances, frame_id = struct.unpack(SENSOR_FORMAT, data[:SENSOR_HEADER_SIZE])
        if magic != SENSOR_MAGIC:
            raise ValueError(f"Not a picture from this version of the car program: {magic!r}")
        return cls(*distances, frame_id=frame_id)

    @classmethod
    def empty(cls) -> 'SensorData':
        """Create empty sensor data (all invalid)."""
        return cls()

    def to_dict(self) -> Dict[str, Optional[float]]:
        """Return distances in cm, None for invalid (0) readings."""
        result = {}
        for key in SENSOR_KEYS:
            mm = getattr(self, key)
            result[key] = round(mm / 10.0, 1) if mm > 0 else None
        return result


class FrameProtocol:
    """
    Protocol for camera frame transmission.

    Frame format:
        [4 bytes: frame_size (uint32, big-endian)]
        [frame_size bytes: JPEG data]
    """

    @staticmethod
    def encode_frame(jpeg_data: bytes) -> bytes:
        """
        Encode JPEG data with length header.

        Args:
            jpeg_data: JPEG-encoded image data

        Returns:
            Encoded frame with 4-byte size header
        """
        frame_size = len(jpeg_data)
        header = struct.pack('>I', frame_size)  # Big-endian uint32
        return header + jpeg_data

    @staticmethod
    def decode_frame_size(header: bytes) -> int:
        """
        Decode frame size from 4-byte header.

        Args:
            header: 4 bytes containing frame size

        Returns:
            Frame size in bytes
        """
        if len(header) != 4:
            raise ValueError(f"Expected 4 bytes for header, got {len(header)}")
        return struct.unpack('>I', header)[0]

    @staticmethod
    def encode_frame_with_sensors(jpeg_data: bytes, sensor_data: SensorData) -> bytes:
        """
        Encode JPEG data with sensor header.

        Wire format: [4-byte total_size][20-byte sensors][JPEG data]
        total_size = len(sensor_header) + len(jpeg_data)
        """
        sensor_bytes = sensor_data.to_bytes()
        payload = sensor_bytes + jpeg_data
        header = struct.pack('>I', len(payload))
        return header + payload

    @staticmethod
    def decode_frame_payload(data: bytes) -> Tuple[SensorData, bytes]:
        """
        Decode frame payload into sensor data and JPEG bytes.

        A plain JPEG with no sensor header is accepted. A header from another
        version of the car program raises ValueError.
        """
        if data[:1] == SENSOR_MAGIC[:1]:
            sensor_data = SensorData.from_bytes(data[:SENSOR_HEADER_SIZE])
            jpeg_data = data[SENSOR_HEADER_SIZE:]
            return sensor_data, jpeg_data
        return SensorData.empty(), data


# Protocol constants
FRAME_HEADER_SIZE = 4
MAX_FRAME_SIZE = 10 * 1024 * 1024  # 10MB max frame size
DEFAULT_PORT = 5555
KEEPALIVE_INTERVAL = 5  # seconds
CONNECTION_TIMEOUT = 30  # seconds
