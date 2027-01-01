"""Checking the encoder counts against what the wheels were told to do."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import pytest

from pi.wheel_watch import WheelWatch


def drive(targets, speed_at, seconds=2.0, step=0.05):
    """
    Feed a watch with wheels that follow speed_at(t). Returns (problem, when).

    targets is a (left, right) pair, or a function of time that gives one.
    """
    targets_at = targets if callable(targets) else lambda t: targets
    counts, t = [1000.0, 4294967000.0], 0.0
    watch = WheelWatch(tuple(map(int, counts)), t)
    while t < seconds:
        for _ in range(10):
            t += step / 10
            counts = [(c + v * step / 10) % 2 ** 32 for c, v in zip(counts, speed_at(t))]
        problem = watch.problem(targets_at(t), tuple(map(int, counts)), t)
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


@pytest.mark.parametrize("new", [(-2800, -2800), (400, 400), (0, 2000)])
def test_a_wheel_still_rolling_from_the_last_move_gets_time_to_change(new):
    """The first move runs for a second, then a new one replaces it."""
    def wheels(t):
        share = min(1, max(0, t - 1) / 0.25)
        return [2800 + (v - 2800) * share for v in new]
    assert drive(lambda t: (2800, 2800) if t < 1 else new, wheels, seconds=3)[0] is None


# a wheel that never gets going is a failed start; one that stops later is a fault

def watch_wheels(targets, speed_at, seconds=2.0, step=0.05):
    """Like drive(), but returns the watch as well, so its verdict can be read."""
    targets_at = targets if callable(targets) else lambda t: targets
    counts, t = [0.0, 0.0], 0.0
    watch = WheelWatch((0, 0), t)
    while t < seconds:
        t += step
        counts = [(c + v * step) % 2 ** 32 for c, v in zip(counts, speed_at(t))]
        problem = watch.problem(targets_at(t), tuple(map(int, counts)), t)
        if problem:
            return problem, watch
    return None, watch


@pytest.mark.parametrize("speed", [300, 1600, 2829, -2829])
def test_a_wheel_that_never_turns_is_a_failed_start(speed):
    problem, watch = watch_wheels((speed, speed), lambda t: (speed, 0), seconds=3)
    assert "right" in problem and watch.failed_start


def test_a_wheel_that_turns_for_a_moment_and_cuts_out_is_a_failed_start():
    problem, watch = watch_wheels((2200, 2200), lambda t: (2200, 2200 if t < 0.25 else 0))
    assert "right" in problem and watch.failed_start


@pytest.mark.parametrize("stops_at", [0.7, 1.0, 1.5])
def test_a_wheel_that_got_going_and_then_stopped_is_not_a_failed_start(stops_at):
    problem, watch = watch_wheels((2200, 2200), lambda t: (2200, 2200 if t < stops_at else 0), seconds=3)
    assert "right" in problem and not watch.failed_start


def test_going_too_fast_or_the_wrong_way_is_never_a_failed_start():
    for right in (9000, -1000):
        problem, watch = watch_wheels((2200, 2200), lambda t: (2200, right))
        assert "right" in problem and not watch.failed_start


def test_a_wheel_that_had_been_told_to_stay_still_can_have_a_failed_start():
    """A pivot on the left wheel, replaced by a move for both."""
    problem, watch = watch_wheels(lambda t: (0, 2200) if t < 1 else (2200, 2200), lambda t: (0, 2200))
    assert "left" in problem and watch.failed_start


def test_a_good_start_is_known_once_every_wheel_has_covered_ground():
    assert watch_wheels((2200, 2200), lambda t: (2200, 2200), seconds=0.1)[1].good_start is False
    assert watch_wheels((2200, 2200), lambda t: (2200, 2200), seconds=0.25)[1].good_start
    assert watch_wheels((0, 2200), lambda t: (0, 2200), seconds=0.25)[1].good_start
    assert watch_wheels((2200, 2200), lambda t: (2200, 0), seconds=0.25)[1].good_start is False


def test_under_way_means_going_long_enough_that_stopping_would_be_a_fault():
    assert watch_wheels((2200, 2200), lambda t: (2200, 2200), seconds=0.4)[1].under_way is False
    assert watch_wheels((2200, 2200), lambda t: (2200, 2200), seconds=0.8)[1].under_way


def changing_every(seconds, *targets):
    return lambda t: targets[int(t / seconds) % len(targets)]


@pytest.mark.parametrize("targets", [
    [(2400, 2400), (2300, 2300)],
    [(2400, 2400), (-2400, -2400)],
    [(2400, 2400), (0, 2400)],
])
def test_a_stream_of_new_moves_does_not_hide_a_wheel_with_no_counts(targets):
    follow = changing_every(0.15, *targets)
    problem, when = drive(follow, lambda t: (follow(t)[0], 0))
    assert problem and "right" in problem
    assert when < 0.6


def test_a_runaway_cannot_raise_its_own_limit_through_new_moves():
    problem, when = drive(changing_every(0.15, (2400, 2400), (2300, 2300)),
                          lambda t: (2400, 2400 + 6000 * t))
    assert problem and "right" in problem and "too fast" in problem
    assert when < 0.6


def lagging_car(targets_at, lag, seconds=3.0, step=0.05):
    """Wheels that close in on each new speed gradually. Returns what the watch says."""
    counts, speeds, t = [0.0, 0.0], [0.0, 0.0], 0.0
    watch = WheelWatch((0, 0), t)
    while t < seconds:
        targets = targets_at(t)
        problem = watch.problem(targets, tuple(int(c) % 2 ** 32 for c in counts), t)
        if problem:
            return problem
        for _ in range(50):
            speeds = [v + (target - v) * step / 50 / lag for v, target in zip(speeds, targets)]
            counts = [c + v * step / 50 for c, v in zip(counts, speeds)]
        t += step
    return None


@pytest.mark.parametrize("lag", [0.08, 0.12, 0.2])
@pytest.mark.parametrize("change_at", [0.35, 0.5, 0.52, 0.7, 1.0])
def test_a_wheel_that_was_told_to_stay_still_gets_time_to_start(lag, change_at):
    """A pivot on one wheel, replaced by a fast move for both."""
    assert lagging_car(lambda t: (0, 2200) if t < change_at else (2829, 2829), lag) is None


def test_a_dead_wheel_that_is_asked_to_turn_on_and_off_is_still_caught():
    problem, when = drive(changing_every(0.15, (2400, 2400), (0, 2400)), lambda t: (0, 2400), seconds=3)
    assert problem and "left" in problem
    assert when < 1.2
