"""Checking the encoder counts against what the wheels were told to do."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import pytest

from pi.wheel_watch import WheelWatch


def drive(targets, speed_at, seconds=2.0, step=0.05, rolling=(0, 0)):
    """Feed a watch with wheels that follow speed_at(t). Returns (problem, when)."""
    counts, t = [1000.0, 4294967000.0], 0.0
    watch = WheelWatch(targets, tuple(map(int, counts)), t, rolling)
    while t < seconds:
        for _ in range(10):
            t += step / 10
            counts = [(c + v * step / 10) % 2 ** 32 for c, v in zip(counts, speed_at(t))]
        problem = watch.problem(tuple(map(int, counts)), t)
        if problem:
            return problem, t
    return None, t


@pytest.mark.parametrize("targets", [(2400, 2400), (-2400, -2400), (2400, -2400), (1600, 2200), (0, 2000)])
def test_wheels_that_do_as_told_are_fine(targets):
    assert drive(targets, lambda t: targets)[0] is None


def test_a_gentle_start_is_fine():
    ramp = lambda t: [2400 * min(1, t / 0.4)] * 2
    assert drive((2400, 2400), ramp)[0] is None


@pytest.mark.parametrize("dead,name", [(0, "left"), (1, "right")])
def test_a_wheel_with_no_counts_is_caught_within_half_a_second(dead, name):
    speeds = [2400, 2400]
    speeds[dead] = 0
    problem, when = drive((2400, 2400), lambda t: speeds)
    assert name in problem and "isn't turning" in problem
    assert when < 0.5


def test_counts_that_stop_halfway_through_a_move_are_caught():
    problem, when = drive((2400, 2400), lambda t: (2400, 2400 if t < 1 else 0))
    assert "right" in problem and "isn't turning" in problem
    assert when < 1.5


def test_a_wheel_going_the_wrong_way_is_caught():
    problem, when = drive((2400, 2400), lambda t: (2400, -1000))
    assert "right" in problem and "wrong way" in problem
    assert when < 0.5


def test_a_wheel_going_much_too_fast_is_caught_at_once():
    problem, when = drive((2400, 2400), lambda t: (9000, 2400))
    assert "left" in problem and "too fast" in problem
    assert when < 0.2


def test_a_wheel_told_to_stay_still_is_caught_if_it_runs():
    problem, _ = drive((0, 2400), lambda t: (2000, 2400))
    assert "left" in problem and "too fast" in problem


def test_very_slow_speeds_get_longer_to_show_progress():
    stuck_then_moving = lambda t: [0 if t < 0.5 else 300] * 2
    assert drive((300, 300), stuck_then_moving)[0] is None


@pytest.mark.parametrize("new", [(-2800, -2800), (400, 400)])
def test_a_wheel_still_rolling_from_the_last_move_gets_time_to_change(new):
    def slowing(t):
        share = min(1, t / 0.25)
        return [2800 + (v - 2800) * share for v in new]
    assert drive(new, slowing, rolling=(2800, 2800))[0] is None


def test_speeds_reports_the_recent_rate_and_forgets_old_ones():
    watch = WheelWatch((2000, 2000), (0, 0), 0.0)
    watch.problem((200, 190), 0.1)
    left, right = watch.speeds(0.1)
    assert (round(left), round(right)) == (2000, 1900)
    assert watch.speeds(1.0) == (0, 0)
