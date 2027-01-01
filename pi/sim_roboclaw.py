"""
The simulated RoboClaw, for --simulate and the tests.

The simulator itself is software/roboclaw/fake_roboclaw.py. This adds a version
that runs in real time and starts out with the settings the bench script saves.
"""

import threading
import time

from pi.roboclaw_lib import Bench, Clock, FakePort, RoboClaw


def use_bench_settings(port: FakePort) -> None:
    """Put the simulated board in the state the bench script's setup step leaves it in."""
    for *_, apply in Bench(RoboClaw(port))._wanted():
        apply()


class SimulatedPort(FakePort):
    """A simulated RoboClaw whose wheels turn in real time."""

    REPLY_TIMEOUT = 0.05  # how long a real port waits for a reply that never comes

    def __init__(self):
        self._sim = Clock()
        self._began = time.monotonic()
        self._busy = threading.RLock()
        self.ignore_next_queries = 0
        super().__init__(self._sim)
        use_bench_settings(self)

    def catch_up(self) -> None:
        """Move the simulated wheels on to the present."""
        with self._busy:
            self._sim.sleep(time.monotonic() - self._began - self._sim.now)

    def write(self, packet):
        with self._busy:
            self.catch_up()
            if self.ignore_next_queries:
                self.ignore_next_queries -= 1
                return
            super().write(packet)

    def read(self, n):
        out = super().read(n)
        if len(out) < n:
            time.sleep(self.REPLY_TIMEOUT)
        return out
