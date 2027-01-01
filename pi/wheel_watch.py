"""
Compares what the wheels were told to do with what the encoders say.

The RoboClaw holds a speed by watching the encoders. If an encoder wire comes
loose it sees no movement and keeps adding power, so the car has to notice.
"""

from typing import Optional, Tuple

from pi.roboclaw_lib import count_change

SIDES = ("left", "right")

SPEED_WINDOW = 0.1     # seconds of counts used to measure speed
TURNING_WINDOW = 0.3   # seconds a wheel gets to show it is turning
SETTLING_TIME = 0.6    # the same, when it was still rolling from the last move
ROLLING = 200          # counts/s that count as still rolling
FAST_FACTOR, FAST_MARGIN = 1.5, 600   # too fast is 1.5 times the target plus 600 counts/s
LEAST_SHARE = 0.2      # a wheel covering less than this share of its target isn't turning
LEAST_EXPECTED = 300   # counts a wheel must have been asked for before it is judged
WRONG_WAY = 100        # counts backward that can't be play in the gears


class WheelWatch:
    """Watches one move."""

    def __init__(self, targets: Tuple[float, float], counts: Tuple[int, int], now: float,
                 rolling: Tuple[float, float] = (0, 0)):
        """
        Args:
            targets: counts per second asked of the left and right wheels
            counts: encoder counts just before the move
            now: time of those counts
            rolling: how fast the wheels were still turning at that moment
        """
        self._targets = targets
        self._rolling = rolling
        self._settled = now + (SETTLING_TIME if max(map(abs, rolling)) > ROLLING else TURNING_WINDOW)
        self._last = counts
        self._history = [(now, 0, 0)]  # time, left and right counts since the start

    def _moved(self, wheel: int, seconds: float) -> Optional[Tuple[float, int]]:
        """(time span, counts moved) over at least the last `seconds`, or None this early on."""
        now = self._history[-1]
        for then in reversed(self._history):
            if now[0] - then[0] >= seconds - 1e-6:
                return now[0] - then[0], now[1 + wheel] - then[1 + wheel]
        return None

    def problem(self, counts: Tuple[int, int], now: float) -> Optional[str]:
        """Add a reading. Returns what is wrong, or None."""
        before = self._history[-1]
        self._history.append((now, *(total + count_change(a, b)
                                     for total, a, b in zip(before[1:], self._last, counts))))
        self._last = counts
        settled = now >= self._settled - 1e-6

        for wheel, side in enumerate(SIDES):
            target = self._targets[wheel]

            recent = self._moved(wheel, SPEED_WINDOW)
            if recent:
                allowed = abs(target) if settled else max(abs(target), abs(self._rolling[wheel]))
                if abs(recent[1]) / recent[0] > allowed * FAST_FACTOR + FAST_MARGIN:
                    return f"the {side} wheel is turning much too fast"

            if not target or not settled:
                continue
            span = self._moved(wheel, max(TURNING_WINDOW, LEAST_EXPECTED / abs(target)))
            if span:
                seconds, moved = span
                moved = moved if target > 0 else -moved
                if moved < -WRONG_WAY:
                    return f"the {side} wheel is turning the wrong way"
                if moved < LEAST_SHARE * abs(target) * seconds:
                    return f"the {side} wheel isn't turning, or its encoder isn't counting"
        return None

    def speeds(self, now: float) -> Tuple[float, float]:
        """Measured counts per second for each wheel, or zero if the last reading is old."""
        if now - self._history[-1][0] > TURNING_WINDOW:
            return 0, 0
        spans = [self._moved(wheel, SPEED_WINDOW) for wheel in (0, 1)]
        return tuple(span[1] / span[0] if span else 0 for span in spans)
