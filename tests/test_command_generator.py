"""
Tests for CommandGenerator — LOCATION parsing and map-aware prompt building.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from server.command_generator import CommandGenerator


def test_parse_location_from_response():
    cg = CommandGenerator()
    response = """OBSERVATION: White cabinets, island, tile floor
ASSESSMENT: Clear path
LOCATION: kitchen
COMMAND: 190,190,1,1,2000
REASONING: Moving forward"""
    parsed = cg.parse_response(response)
    assert parsed.location == "kitchen"
    assert parsed.command is not None


def test_parse_location_unknown():
    cg = CommandGenerator()
    response = """OBSERVATION: Unfamiliar room
ASSESSMENT: New area
LOCATION: unknown
COMMAND: 0,0,2,2,0
REASONING: Stopping to identify"""
    parsed = cg.parse_response(response)
    assert parsed.location == "unknown"


def test_parse_no_location():
    cg = CommandGenerator()
    response = """OBSERVATION: Floor ahead
ASSESSMENT: Clear
COMMAND: 190,190,1,1,2000
REASONING: Forward"""
    parsed = cg.parse_response(response)
    assert parsed.location == ""


def test_prompt_includes_known_locations():
    cg = CommandGenerator()
    known = ["office", "hallway", "kitchen"]
    prompt = cg.build_prompt("Explore", known_locations=known)
    assert "KNOWN LOCATIONS:" in prompt
    assert "office" in prompt
    assert "hallway" in prompt
    assert "kitchen" in prompt


def test_prompt_allows_proposing_new_location_name():
    cg = CommandGenerator()
    prompt = cg.build_prompt("Explore", known_locations=["office"])
    # Prompt should explicitly invite proposing a new name when in a new area
    assert "propose" in prompt.lower()
    # And should keep 'unknown' as a fallback for genuine uncertainty
    assert "unknown" in prompt.lower()


def test_prompt_without_known_locations_omits_section():
    cg = CommandGenerator()
    prompt = cg.build_prompt("Explore")
    assert "KNOWN LOCATIONS:" not in prompt


def test_validate_location_accepts_simple_names():
    from server.command_generator import is_valid_location_name
    for name in ["office", "kitchen", "bedroom2", "guest_room", "a"]:
        assert is_valid_location_name(name), f"should accept {name!r}"


def test_validate_location_rejects_garbage():
    from server.command_generator import is_valid_location_name
    bad = [
        "",
        "Office",                # uppercase
        "1room",                 # starts with digit
        "room with spaces",
        "a-b",                   # hyphen
        "room!",                 # punctuation
        "x" * 20,                # too long (>16 chars)
    ]
    for name in bad:
        assert not is_valid_location_name(name), f"should reject {name!r}"


# ---------------------------------------------------------------------------
# The two-wheel car: speeds, turn times and seven sensors
# ---------------------------------------------------------------------------

import pytest

from server.command_generator import ParsedResponse, SimpleCommandParser
from shared.drive_config import STOP_DISTANCE_CM, turn_ms
from shared.protocol import Direction, MotorCommand, SensorData

OPEN = dict(fc=1000, fl=1000, fr=1000, rl=1000, rr=1000, sl=1000, sr=1000)


def sensors(**mm):
    return SensorData(**{**OPEN, **mm})


def test_slow_commands_stay_slow():
    cg = CommandGenerator()
    assert cg._sanitize_command(MotorCommand.forward(60, 500)).left_speed == 60
    assert cg._sanitize_command(MotorCommand.rotate_left(60, 500)).right_speed == 60


def test_carpet_does_not_change_the_speed():
    cg = CommandGenerator()
    cg.state.last_observation = "thick carpet ahead"
    assert cg._sanitize_command(MotorCommand.forward(150, 500)).left_speed == 150


def test_speed_and_duration_are_still_capped():
    cg = CommandGenerator()
    command = cg._sanitize_command(MotorCommand.forward(255, 9000))
    assert command.left_speed == cg.MAX_FORWARD_SPEED
    assert command.duration_ms == 2000
    assert cg._sanitize_command(MotorCommand.rotate_left(255, 500)).left_speed == cg.MAX_ROTATION_SPEED


@pytest.mark.parametrize("direction", ["left", "right"])
def test_reflex_turns_are_a_calculated_quarter_turn_either_way(direction):
    cg = CommandGenerator()
    command = cg._rotate_toward(direction, sensors())
    assert cg._rotation_dir(command) == direction
    assert command.duration_ms == turn_ms(90, command.left_speed)


@pytest.mark.parametrize("close", ["fc", "fl", "fr", "sl", "sr", "rl"])
def test_reflexes_back_up_when_the_car_would_refuse_to_turn(close):
    cg = CommandGenerator()
    readings = sensors(**{close: 60})
    command = cg._rotate_toward("left", readings)
    if close == "rl":
        assert cg._rotation_dir(command) == "left"  # can't back up either, so leave it to the car
    else:
        assert command.left_dir == command.right_dir == Direction.BACKWARD


def test_a_car_stuck_against_something_gets_backed_out():
    cg = CommandGenerator()
    readings = sensors(fc=50)
    for _ in range(cg.STUCK_TRIGGER):
        parsed = cg.check_and_override_if_stuck(ParsedResponse(command=MotorCommand.stop()), readings)
    assert parsed.command.left_dir == parsed.command.right_dir == Direction.BACKWARD


def test_front_center_counts_as_blocked():
    cg = CommandGenerator()
    assert cg._front_blocked(sensors(fc=200))
    assert not cg._front_blocked(sensors())


def test_escape_direction_looks_at_the_sides_too():
    cg = CommandGenerator()
    assert cg._more_open_front_dir(sensors(sl=150)) == "right"
    assert cg._more_open_front_dir(sensors(sr=150)) == "left"
    assert cg._more_open_front_dir(sensors()) is None


def test_the_emergency_distance_matches_the_car():
    assert CommandGenerator.EMERGENCY_STOP_CM == STOP_DISTANCE_CM


def test_prompt_describes_this_car():
    prompt = CommandGenerator().build_prompt("Explore", sensor_data=sensors(fc=150, sl=0))
    quarter = turn_ms(90, CommandGenerator.MAX_ROTATION_SPEED)
    assert f"0,1,{quarter}" in prompt and f"1,0,{quarter}" in prompt
    for old in ("mecanum", "1050", "1800", "carpet needs", "Forward (carpet)"):
        assert old.lower() not in prompt.lower()
    for name in ("Front-Center: 15.0 cm  *** STOP", "Left-Side: no reading", "Right-Side: 100.0 cm", "Rear-Left"):
        assert name in prompt


def test_a_wall_alongside_is_not_reported_as_an_imminent_crash():
    prompt = CommandGenerator().build_prompt("Explore", sensor_data=sensors(sl=180, sr=100))
    assert "Left-Side: 18.0 cm\n" in prompt
    assert "Right-Side: 10.0 cm  ** too close to turn **" in prompt


@pytest.mark.parametrize("typed", ["stop", "stop now", "STOP!", "s", "stop 1 2 3"])
def test_anything_that_starts_with_stop_stops(typed):
    assert SimpleCommandParser.parse(typed).is_stop


@pytest.mark.parametrize("typed", ["forward 2oo", "forward 999", "forward -5", "left 200 long", "", "200,200,7,1", "hello"])
def test_a_command_that_makes_no_sense_is_refused(typed):
    assert SimpleCommandParser.parse(typed) is None


if __name__ == "__main__":
    test_parse_location_from_response()
    test_parse_location_unknown()
    test_parse_no_location()
    test_prompt_includes_known_locations()
    test_prompt_allows_proposing_new_location_name()
    test_prompt_without_known_locations_omits_section()
    test_validate_location_accepts_simple_names()
    test_validate_location_rejects_garbage()
    print("All command generator tests passed!")
