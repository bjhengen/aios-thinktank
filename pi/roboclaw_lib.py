"""
The bench-tested RoboClaw driver, imported from software/roboclaw.

The car uses those files as they are, so what Brian tests on the bench is what
drives the car.
"""

import sys
from pathlib import Path

FOLDER = str(Path(__file__).resolve().parent.parent / "software" / "roboclaw")
if FOLDER not in sys.path:
    sys.path.append(FOLDER)

from fake_roboclaw import Clock, FakePort
from roboclaw import FAULTS, WARNINGS, CommError, RoboClaw
from roboclaw_bench import Bench, Problem, choose_port, count_change
