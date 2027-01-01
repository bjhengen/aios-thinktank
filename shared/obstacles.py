"""
Which distance sensors matter for which motion.

The Pi uses this to stop the car. The server uses it to avoid asking for a turn
the Pi would refuse.
"""

from typing import Dict

from shared.drive_config import STOP_DISTANCE_CM, TURN_STOP_DISTANCE_CM

NAMES = {
    'fc': "front center",
    'fl': "front left",
    'fr': "front right",
    'rl': "rear left",
    'rr': "rear right",
    'sl': "left side",
    'sr': "right side",
}
FRONT = ('fc', 'fl', 'fr')
REAR = ('rl', 'rr')


def watched(left: float, right: float) -> Dict[str, float]:
    """
    The sensors that face where this motion goes, and the closest each may read (cm).

    left and right are signed wheel speeds in any unit. Forward is positive.
    """
    fastest = max(abs(left), abs(right))
    if fastest == 0:
        return {}

    watch = {}
    if left * right <= 0:
        # Turning in place or around one wheel: every corner swings.
        watch = dict.fromkeys(NAMES, TURN_STOP_DISTANCE_CM)
    elif left != right:
        # A curve moves toward the side of the slower wheel, in either direction.
        watch['sl' if abs(left) < abs(right) else 'sr'] = TURN_STOP_DISTANCE_CM

    travel = (left + right) / 2
    if abs(travel) > 0.1 * fastest:
        watch.update(dict.fromkeys(FRONT if travel > 0 else REAR, STOP_DISTANCE_CM))
    return watch
