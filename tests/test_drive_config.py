"""The numbers that describe the car and limit how it moves."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import pytest

from shared import drive_config as dc


def test_full_speed_is_a_quarter_metre_per_second():
    wheel_turns_per_second = dc.speed_to_counts(255) / 3200
    assert wheel_turns_per_second * 3.14159 * 0.090 == pytest.approx(0.25, abs=0.001)


def test_no_speed_value_can_ask_for_more_than_the_limit():
    assert dc.speed_to_counts(100_000) == dc.speed_to_counts(255)
    assert dc.speed_to_counts(-5) == 0


def test_counts_per_degree_matches_the_build_log():
    assert dc.COUNTS_PER_DEGREE == pytest.approx(19.3, abs=0.1)


def test_a_quarter_turn_at_220_takes_about_710_ms():
    assert dc.turn_ms(90, 220) == pytest.approx(710, abs=5)


def test_turn_time_follows_speed_and_angle():
    assert dc.turn_ms(45, 220) == pytest.approx(dc.turn_ms(90, 220) / 2, abs=1)
    assert dc.turn_ms(90, 110) == pytest.approx(dc.turn_ms(90, 220) * 2, abs=1)
