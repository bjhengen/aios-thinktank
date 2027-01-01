"""
Compares what the wheels were told to do with what the encoders say.

The RoboClaw holds a speed by watching the encoders. If an encoder wire comes
loose it sees no movement and keeps adding power, so the car has to notice.
"""

from collections import deque
from typing import NamedTuple, Optional, Tuple

from pi.roboclaw_lib import count_change

SIDES = ("left", "right")

SPEED_WINDOW = 0.1     # seconds of counts used to measure speed
TURNING_WINDOW = 0.3   # seconds a wheel gets to show it is turning
SETTLING_TIME = 0.6    # seconds to get from one speed to another, or to change direction
FAST_FACTOR, FAST_MARGIN = 1.5, 600   # too fast is 1.5 times the target plus 600 counts/s
LEAST_SHARE = 0.2      # a wheel covering less than this share of what was asked isn't turning
LEAST_ASKED = 300      # counts a wheel must have been asked for before it is judged
WRONG_WAY = 100        # counts backward that can't be play in the gears
SAMPLES_KEPT = 400     # about 20 seconds


class Sample(NamedTuple):
    """Totals for one wheel since the watch began."""
    time: float
    target: float   # counts per second asked for, up to this moment
    asked: float    # counts asked for, whichever way
    turned: float   # counts seen, whichever way
    net: float      # counts seen, forward minus backward


class WheelWatch:
    """
    Watches the wheels from the moment the car leaves rest until it parks.

    It carries on when one move replaces another, so a stream of new commands
    can't keep starting the checks over.
    """

    def __init__(self, counts: Tuple[int, int], now: float):
        self._last = counts
        self._history = [deque([Sample(now, 0, 0, 0, 0)], maxlen=SAMPLES_KEPT) for _ in SIDES]

    def problem(self, targets: Tuple[float, float], counts: Tuple[int, int], now: float) -> Optional[str]:
        """
        Add a reading. Returns what is wrong, or None.

        Args:
            targets: counts per second asked of each wheel since the last reading
            counts: encoder counts now
        """
        changes = [count_change(a, b) for a, b in zip(self._last, counts)]
        self._last = counts
        for side, history, target, change in zip(SIDES, self._history, targets, changes):
            last = history[-1]
            history.append(Sample(now, target, last.asked + abs(target) * (now - last.time),
                                  last.turned + abs(change), last.net + change))
            fault = self._judge(history)
            if fault:
                return f"the {side} wheel {fault}"
        return None

    @staticmethod
    def _judge(history) -> Optional[str]:
        now = history[-1]

        def since(seconds, asked=0):
            """The latest sample at least this long ago, with at least this much asked for since."""
            return next((s for s in reversed(history)
                         if now.time - s.time >= seconds - 1e-6 and now.asked - s.asked >= asked), None)

        # A wheel may still be slowing down from what was asked a moment ago. This
        # goes by what was asked, never by the measured speed, so a runaway can't
        # raise its own limit.
        recent_targets = [s.target for s in history if now.time - s.time <= SETTLING_TIME]
        then = since(SPEED_WINDOW)
        if then:
            speed = (now.turned - then.turned) / (now.time - then.time)
            if speed > max(map(abs, recent_targets)) * FAST_FACTOR + FAST_MARGIN:
                return "is turning much too fast"

        then = since(TURNING_WINDOW)
        if then and now.target and all(t * now.target >= 0 for t in recent_targets):
            if (now.net - then.net) * now.target < -WRONG_WAY * abs(now.target):
                return "is turning the wrong way"

        then = since(TURNING_WINDOW, LEAST_ASKED)
        if then and now.turned - then.turned < LEAST_SHARE * (now.asked - then.asked):
            return "isn't turning, or its encoder isn't counting"
        return None
