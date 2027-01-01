"""
Raspberry Pi configuration for AI Car Control System.

The wiring in this file is the new two-wheel car. Speeds, stop distances and
the wheel sizes are in shared/drive_config.py, because the server needs them too.
"""

from dataclasses import dataclass, field
from typing import Dict, Tuple


@dataclass
class PiConfig:
    """Raspberry Pi configuration parameters."""

    # Server connection
    server_host: str = "192.168.1.234"  # slmbeast AI workstation
    server_port: int = 5555
    reconnect_delay: float = 5.0  # seconds between reconnection attempts
    connection_timeout: float = 3.0
    send_timeout: float = 5.0  # seconds to get a picture out before giving up on the connection

    # How long to wait for the answer to a picture before sending a new one.
    # Longer than the server's own 30 s limit on the vision model.
    answer_timeout: float = 35.0

    # Let the car come to rest after a move, so the next picture is sharp and current
    settle_time: float = 0.25

    # Camera settings
    camera_width: int = 640
    camera_height: int = 480
    camera_fps: int = 10
    jpeg_quality: int = 80  # 0-100, lower = smaller files but worse quality

    # Distance sensors: seven ELEGOO HC-SR04s, as (trigger, echo) GPIO numbers.
    # Each echo goes through a 1k/2k divider down to about 3.3V.
    # GPIO 7 to 10 are also the SPI pins, so leave SPI off.
    # Kept free: 2 and 3 for the IMU, 12, 13, 18 and 19 for the arm servos. Spare: 21.
    # The motors use no GPIO. The RoboClaw is on USB, and the e-stop is wired to it.
    ultrasonic_pins: Dict[str, Tuple[int, int]] = field(default_factory=lambda: {
        'fc': (4, 24),   # front center
        'fl': (7, 25),   # front left, angled 45 degrees
        'fr': (8, 20),   # front right, angled 45 degrees
        'rl': (9, 17),   # rear left
        'rr': (10, 27),  # rear right
        'sl': (22, 23),  # left side
        'sr': (5, 6),    # right side
    })

    # Logging
    log_level: str = "INFO"


# Global config instance
config = PiConfig()
