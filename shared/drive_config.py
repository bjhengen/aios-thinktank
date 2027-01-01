"""
The numbers that describe the car and limit how it moves.

The Pi and the server both use these, so a turn the server asks for and the
turn the wheels make come from the same figures.
"""

import math

# The chassis, measured during the build
COUNTS_PER_WHEEL_TURN = 3200
WHEEL_DIAMETER_M = 0.090
WHEEL_SPACING_M = 0.195  # between tire centers

# The speed limit. A command speed of 255 means this, and nothing goes faster.
TOP_SPEED_MPS = 0.25

# The longest the Pi will run one move, whatever the server sends.
MAX_MOVE_MS = 2000

# How close something can get before the car stops moving toward it.
STOP_DISTANCE_CM = 20.0
# Turning in place only swings the corners, so it needs less room. A car that
# stops 15 to 20 cm from a wall can still turn away from it.
TURN_STOP_DISTANCE_CM = 12.0

COUNTS_PER_METER = COUNTS_PER_WHEEL_TURN / (math.pi * WHEEL_DIAMETER_M)
COUNTS_PER_DEGREE = math.pi * WHEEL_SPACING_M / 360 * COUNTS_PER_METER  # each wheel, turning in place
TOP_COUNTS_PER_SECOND = TOP_SPEED_MPS * COUNTS_PER_METER


def speed_to_counts(speed: int) -> float:
    """Encoder counts per second for a command speed of 0 to 255."""
    return max(0, min(255, speed)) / 255 * TOP_COUNTS_PER_SECOND


def turn_ms(degrees: float, speed: int) -> int:
    """How long to turn in place. Calculated from the wheel sizes, not yet driven."""
    return round(degrees * COUNTS_PER_DEGREE / speed_to_counts(speed) * 1000)
