import pytest
from test_roboclaw import configured
from roboclaw_bench import Problem
from roboclaw_stops import LEVELS, stops


def test_each_level_is_tried_on_each_wheel_and_ends_stopped():
    r = configured()
    assert stops(r.bench) is True
    assert r.stopped and r.text.count("stopped in") == 2 * len(LEVELS)
    assert r.port.fastest < 0.85 * 10700

def test_it_ends_at_the_first_stop_the_board_ignores():
    r = configured(); r.port.stop_ignored_above = 3500   # about a third of full speed
    with pytest.raises(Problem, match="SWITCH THE POWER OFF"):
        stops(r.bench)
    assert "40% LEFT: PROBLEM" in r.text
    assert r.port.fastest < 0.45 * 10700                 # never went on to 60%
    assert "30%" in r.text

def test_it_needs_setup_and_the_wheels_up():
    r = configured(); r.port.s["iregen"] = [0, 0]
    with pytest.raises(Problem, match="setup"):
        stops(r.bench)
    assert r.port.fastest == 0

def test_top_slows_down_gently_so_the_braking_limit_is_not_tripped():
    r = configured(["y"]); r.port.stop_ignored_above = 3500
    assert r.bench.top() is True
    assert r.stopped

def test_speed_slows_down_gently_too():
    r = configured(); r.port.stop_ignored_above = 3500
    assert r.bench.speed() is True
    assert r.stopped
