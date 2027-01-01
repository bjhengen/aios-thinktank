import pytest
from fake_roboclaw import Clock, FakePort
from roboclaw import RoboClaw
from roboclaw_bench import Problem
from roboclaw_trace import trace

def rig():
    c = Clock(); p = FakePort(c); return c, p, RoboClaw(p), []

def test_trace_changes_no_settings_stays_slow_and_ends_stopped():
    c, p, rc, out = rig(); before = repr(p.s)
    trace(rc, out.append, c.time, c.sleep)
    assert repr(p.s) == before and p.target == [0, 0] and 0 < p.fastest < 1700
    assert any(l.startswith("RIGHT") for l in out)

def test_trace_stops_on_sustained_high_current():
    c, p, rc, out = rig(); p.amps = [280, 0]
    with pytest.raises(Problem): trace(rc, out.append, c.time, c.sleep)
    assert p.target == [0, 0]

def test_trace_stops_motors_when_interrupted():
    c, p, rc, out = rig()
    def say(t):
        if t.startswith("RIGHT"): raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt): trace(rc, say, c.time, c.sleep)
    assert p.target == [0, 0]

def test_trace_will_not_move_with_a_zero_braking_limit():
    c, p, rc, out = rig(); p.s["iregen"] = [0, 0]
    with pytest.raises(Problem, match="setup first"): trace(rc, out.append, c.time, c.sleep)
    assert p.fastest == 0

def test_trace_gives_up_if_nothing_turns():
    c, p, rc, out = rig(); p.motor_wires = [0, 1]
    with pytest.raises(Problem, match="no wheel turned"): trace(rc, out.append, c.time, c.sleep)
    assert p.target == [0, 0] and not any(l.startswith("RIGHT") for l in out)

def test_a_stuck_current_reading_with_the_power_at_zero_does_not_end_the_test():
    # Seen January 1, 2027: -6.56A three times over, wheel stopped, power 0
    c, p, rc, out = rig(); real = p._read_reply
    def reply(cmd):
        p.amps = [-656, 0] if p.target == [0, 0] else [4, 0]
        return real(cmd)
    p._read_reply = reply
    trace(rc, out.append, c.time, c.sleep)
    assert any(l.startswith("RIGHT") for l in out)
