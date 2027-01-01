import pytest
from test_roboclaw import configured
from roboclaw_bench import Problem
from roboclaw_starts import TRIES, starts
from roboclaw_stops import stops


def test_every_start_works_and_settings_are_untouched():
    r = configured(); before = repr(r.port.s)
    assert starts(r.bench) is True
    assert repr(r.port.s) == before and r.stopped
    assert f"LEFT alone: {TRIES} of {TRIES}" in r.text and f"RIGHT alone: {TRIES} of {TRIES}" in r.text
    assert r.port.fastest < 0.35 * 10700

def test_a_motor_that_does_not_start_is_counted_not_hidden():
    r = configured(); r.port.false_overcurrent = [False, False]
    real, n = r.port._apply, [0]
    def apply(cmd, d):                       # the right motor fails from the third start on
        if cmd in (34, 37):
            going = any(d)
            if going and r.port.target == [0, 0]: n[0] += 1
            r.port.false_overcurrent[1] = n[0] > 4
        return real(cmd, d)
    r.port._apply = apply
    assert starts(r.bench) is False
    assert f"LEFT alone: {TRIES} of {TRIES}" in r.text
    assert "DID NOT TURN" in r.text and "right motor over its current limit" in r.text
    assert r.stopped

def test_stops_does_not_pass_when_a_wheel_never_turned():
    # January 1, 2027: four of five right-wheel stops were from a wheel that read 0
    r = configured()
    real = r.port._apply
    def apply(cmd, d):
        r.port.false_overcurrent[1] = "20% LEFT" in r.text
        return real(cmd, d)
    r.port._apply = apply
    assert stops(r.bench) is False
    assert "DID NOT TURN" in r.text

def test_it_still_runs_when_the_board_does_not_answer_the_extra_questions():
    # January 1, 2027: no good reply to command 149
    r = configured(); real = r.port._read_reply
    r.port._read_reply = lambda cmd: None if cmd in (118, 149) else real(cmd)
    assert starts(r.bench) is True
    assert "no reply" in r.text
