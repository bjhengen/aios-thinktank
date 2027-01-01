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
GOOD_SHARE = 0.5       # a wheel that has covered this share since it set off has started

NOT_TURNING = "isn't turning, or its encoder isn't counting"


class Sample(NamedTuple):
    """Totals for one wheel since the watch began."""
    time: float
    target: float   # counts per second asked for, from this moment on
    asked: float    # counts asked for, whichever way
    asking: float   # seconds it has been asked to turn
    turned: float   # counts seen, whichever way
    net: float      # counts seen, forward minus backward


class WheelWatch:
    """
    Watches the wheels from the moment the car leaves rest until it parks.

    It carries on when one move replaces another, so a stream of new commands
    can't keep starting the checks over.

    The RoboClaw sometimes misreads the current and holds a motor still as it
    sets off. So a wheel that stops before it is properly under way is only a
    failed start, and one that stops later is a fault.
    """

    def __init__(self, counts: Tuple[int, int], now: float):
        self._last = counts
        rest = Sample(now, 0, 0, 0, 0, 0)
        self._history = [deque([rest], maxlen=SAMPLES_KEPT) for _ in SIDES]
        self._set_off = [rest, rest]        # when each wheel was last told to start or reverse
        self._under_way = [False, False]
        self.failed_start = False           # what problem() last found was only a failed start

    def problem(self, targets: Tuple[float, float], counts: Tuple[int, int], now: float) -> Optional[str]:
        """
        Add a reading. Returns what is wrong, or None.

        Args:
            targets: counts per second each wheel has just been told to do. The
                time before this reading counts toward what it was told before.
            counts: encoder counts now
        """
        changes = [count_change(a, b) for a, b in zip(self._last, counts)]
        self._last = counts
        for i, (side, history, target, change) in enumerate(zip(SIDES, self._history, targets, changes)):
            last = history[-1]
            elapsed = now - last.time
            history.append(Sample(now, target, last.asked + abs(last.target) * elapsed,
                                  last.asking + (elapsed if last.target else 0),
                                  last.turned + abs(change), last.net + change))
            if target * last.target <= 0:
                self._set_off[i], self._under_way[i] = history[-1], False
            elif history[-1].asking - self._set_off[i].asking >= SETTLING_TIME and self._started(i):
                self._under_way[i] = True
            fault = self._judge(history)
            if fault:
                self.failed_start = fault == NOT_TURNING and not self._under_way[i]
                return f"the {side} wheel {fault}"
        return None

    def _started(self, i: int) -> bool:
        """True if this wheel has covered enough ground since it set off."""
        now, then = self._history[i][-1], self._set_off[i]
        asked = now.asked - then.asked
        return asked >= LEAST_ASKED and now.turned - then.turned >= GOOD_SHARE * asked

    def _every_turning_wheel(self, test) -> bool:
        wheels = [i for i in (0, 1) if self._history[i][-1].target]
        return bool(wheels) and all(map(test, wheels))

    @property
    def good_start(self) -> bool:
        """True if every wheel that should be turning has started. For judging a move that has ended."""
        return self._every_turning_wheel(self._started)

    @property
    def under_way(self) -> bool:
        """True once every wheel has been going long enough that stopping would be a fault."""
        return self._every_turning_wheel(lambda i: self._under_way[i])

    @staticmethod
    def _judge(history) -> Optional[str]:
        now = history[-1]

        def latest(good):
            return next((s for s in reversed(history) if good(s)), None)

        # A wheel may still be slowing down from what was asked a moment ago. This
        # goes by what was asked, never by the measured speed, so a runaway can't
        # raise its own limit.
        recent_targets = [s.target for s in history if now.time - s.time <= SETTLING_TIME]
        then = latest(lambda s: now.time - s.time >= SPEED_WINDOW - 1e-6)
        if then:
            speed = (now.turned - then.turned) / (now.time - then.time)
            if speed > max(map(abs, recent_targets)) * FAST_FACTOR + FAST_MARGIN:
                return "is turning much too fast"

        then = latest(lambda s: now.time - s.time >= TURNING_WINDOW - 1e-6)
        if then and now.target and all(t * now.target >= 0 for t in recent_targets):
            if (now.net - then.net) * now.target < -WRONG_WAY * abs(now.target):
                return "is turning the wrong way"

        # Time spent being told to stay still doesn't count toward getting started.
        then = latest(lambda s: now.asking - s.asking >= TURNING_WINDOW - 1e-6
                      and now.asked - s.asked >= LEAST_ASKED)
        if then and now.turned - then.turned < LEAST_SHARE * (now.asked - then.asked):
            return NOT_TURNING
        return None
