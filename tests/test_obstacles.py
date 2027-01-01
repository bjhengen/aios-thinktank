"""Which sensors matter for which motion."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import pytest

from shared.drive_config import STOP_DISTANCE_CM, TURN_STOP_DISTANCE_CM
from shared.obstacles import NAMES, watched

ALL = {"fc", "fl", "fr", "rl", "rr", "sl", "sr"}


def test_every_sensor_has_a_name():
    assert set(NAMES) == ALL


def test_standing_still_watches_nothing():
    assert watched(0, 0) == {}


def test_forward_watches_only_the_front():
    assert watched(2000, 2000) == dict.fromkeys(("fc", "fl", "fr"), STOP_DISTANCE_CM)


def test_backward_watches_only_the_rear():
    assert watched(-2000, -2000) == dict.fromkeys(("rl", "rr"), STOP_DISTANCE_CM)


@pytest.mark.parametrize("left,right", [(2000, -2000), (-2000, 2000)])
def test_turning_in_place_watches_everything_at_the_shorter_distance(left, right):
    assert watched(left, right) == dict.fromkeys(ALL, TURN_STOP_DISTANCE_CM)


@pytest.mark.parametrize("left,right,ends,side", [
    (1500, 2000, ("fc", "fl", "fr"), "sl"),      # forward, curving left
    (2000, 1500, ("fc", "fl", "fr"), "sr"),      # forward, curving right
    (-1500, -2000, ("rl", "rr"), "sl"),          # backward, rear swinging left
    (-2000, -1500, ("rl", "rr"), "sr"),
])
def test_a_curve_adds_the_side_it_moves_toward(left, right, ends, side):
    want = dict.fromkeys(ends, STOP_DISTANCE_CM)
    want[side] = TURN_STOP_DISTANCE_CM
    assert watched(left, right) == want


def test_pivoting_on_one_wheel_is_both_a_turn_and_a_drive():
    w = watched(0, 2000)
    assert set(w) == ALL
    assert w["fc"] == w["fl"] == w["fr"] == STOP_DISTANCE_CM
    assert w["rl"] == w["sl"] == w["sr"] == TURN_STOP_DISTANCE_CM


def test_a_lopsided_turn_that_creeps_forward_keeps_the_full_front_distance():
    w = watched(-800, 2000)
    assert set(w) == ALL
    assert w["fc"] == STOP_DISTANCE_CM and w["rr"] == TURN_STOP_DISTANCE_CM


def test_the_turn_distance_clears_the_corners_of_the_plate():
    # 232 x 136 mm plate with sensors about 2.5 cm past its corners. The tightest
    # place is beside the plate, where a corner swings out furthest.
    swing = (11.6 ** 2 + 6.8 ** 2) ** 0.5 + 2.5
    assert TURN_STOP_DISTANCE_CM > swing - 6.8
