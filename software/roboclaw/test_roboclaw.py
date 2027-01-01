import pytest

from fake_roboclaw import Clock, FakePort
from roboclaw import CommError, RoboClaw
from roboclaw_bench import Bench, Problem, count_change, diagnose


class Rig:
    def __init__(self, answers=(), **kw):
        self.clock = Clock()
        self.port = FakePort(self.clock, **kw)
        self.rc = RoboClaw(self.port)
        self.lines, self.answers = [], list(answers)
        self.bench = Bench(self.rc, clock=self.clock, ask=self._ask, say=self.lines.append)

    def _ask(self, prompt):
        self.lines.append(prompt)
        a = self.answers.pop(0)
        return (a() or "") if callable(a) else a

    @property
    def text(self):
        return "\n".join(self.lines)

    @property
    def stopped(self):
        return self.port.target == [0, 0]


# driver

def test_crc_matches_the_published_xmodem_check_value():
    from roboclaw import crc16
    assert crc16(b"123456789") == 0x31C3

@pytest.mark.parametrize("new", [True, False])
def test_reads_work_with_both_firmware_reply_layouts(new):
    rc = Rig(new_firmware=new).rc
    assert rc.voltage_limits() == (6.0, 34.0)
    assert rc.pin_modes()[:3] == (0, 0, 0)
    assert rc.status() == 0

def test_a_corrupted_reply_is_retried():
    r = Rig(); r.port.corrupt_next = 1
    assert r.rc.volts() == 12.4

def test_no_reply_raises_instead_of_returning_a_number():
    r = Rig(); r.port.dead = True
    with pytest.raises(CommError):
        r.rc.volts()

def test_count_change_survives_counter_rollover():
    assert count_change(4294967200, 104) == 200
    assert count_change(104, 4294967200) == -200


# setup

@pytest.mark.parametrize("new", [True, False])
def test_setup_writes_and_saves_every_setting(new):
    r = Rig(["y"], new_firmware=new)
    r.bench.setup()
    for s in (r.port.s, r.port.saved):
        assert s["timeout"] == 10
        assert (s["vmin"], s["vmax"]) == (96, 340)
        assert s["pins"][0] == 0xC1
        assert s["imax"] == [1500, 1500]
        assert [p[3] for p in s["pid"]] == [10700, 10700]
        assert s["config"] == 0x8003
    assert s["pid"][0][:3] == [65536, 32768, 16384]

def test_setup_changes_nothing_if_you_say_no():
    r = Rig(["n"]); before = repr(r.port.s)
    r.bench.setup()
    assert repr(r.port.s) == before and r.port.saved is None

def test_setup_run_twice_has_nothing_to_change():
    r = Rig(["y"]); r.bench.setup(); r.bench.setup()
    assert "already" in r.text

def test_setup_accepts_a_current_limit_that_reads_back_a_hair_low():
    # Seen on the real board, January 1, 2027: 15A reads back as 14.99A
    r = Rig(["y"]); r.port.s["imax"] = [498, 498]; r.port.limit_rounding = 1
    r.bench.setup()
    assert r.port.saved and r.bench.check()

def test_setup_still_refuses_a_current_limit_that_is_really_wrong():
    r = Rig(["y"]); r.port.s["imax"] = [498, 498]; r.port.limit_rounding = -50
    with pytest.raises(Problem, match="current limit"):
        r.bench.setup()
    assert not r.port.saved

def test_setup_leaves_room_for_braking():
    # A braking limit of 0 stopped the real board from obeying "stop"
    r = Rig(["y"]); r.bench.setup()
    assert min(r.port.s["iregen"] + r.port.s["imax"]) >= 1499

def test_setup_raises_a_5_amp_limit_to_the_factory_value():
    # January 1, 2027: false readings above 5A kept a motor from starting
    r = Rig(["y", "y"]); r.bench.setup(); r.port.s["imax"] = [498, 498]; r.port.saved = None
    r.bench.setup()
    assert r.port.saved["imax"] == [1500, 1500]

def test_setup_repairs_a_braking_limit_of_zero():
    r = Rig(["y", "y"]); r.bench.setup(); r.port.s["iregen"] = [0, 0]; r.port.saved = None
    assert "braking" in " ".join(n for n, now, goal, _ in r.bench._wanted() if now != goal)
    r.bench.setup()
    assert r.port.saved and r.port.s["iregen"] == [1500, 1500]

def test_stop_raises_the_alarm_if_the_board_keeps_the_power_on():
    r = Rig(); r.port.s["iregen"] = [0, 0]
    r.rc.drive_power(0.15, 0)
    with pytest.raises(Problem, match="(?i)switch the power off"):
        r.bench.stop()

def test_losing_usb_is_reported_plainly():
    r = Rig(); r.port.unplugged = True
    with pytest.raises(CommError, match="USB"):
        r.rc.volts()
    with pytest.raises(CommError, match="USB"):
        r.rc.drive_power(0, 0)

def test_stop_is_satisfied_when_a_latched_board_refuses_commands_but_has_no_power_on():
    r = configured(); r.port.refuses_commands_when_latched = True
    r.port.estop_latched = True; r.port.target = [0, 0]
    r.bench.stop()

def test_setup_keeps_a_measured_top_speed():
    r = Rig(["y"])
    for p in r.port.s["pid"]: p[3] = 11200
    r.bench.setup()
    assert r.port.s["pid"][0][3] == 11200

def test_setup_fills_in_speed_tuning_when_it_is_blank():
    r = Rig(["y"])
    r.port.s["pid"] = [[0, 0, 0, 0], [0, 0, 0, 0]]
    r.bench.setup()
    assert r.port.s["pid"][1] == [65536, 32768, 16384, 10700]


# check

def test_check_is_read_only_and_reports_problems():
    r = Rig(); before = repr(r.port.s)
    assert r.bench.check() is False
    assert repr(r.port.s) == before
    assert "12.4" in r.text and "2x7a" in r.text

def test_check_passes_after_setup():
    r = Rig(["y"]); r.bench.setup()
    assert r.bench.check() is True

def test_check_reports_a_latched_estop():
    r = Rig(["y"]); r.bench.setup(); r.port.estop_latched = True
    assert r.bench.check() is False
    assert "E-stop" in r.text


# turning wheels by hand

def hand_rig(**wiring):
    r = Rig()
    for k, v in wiring.items(): setattr(r.port, k, v)
    r.answers = [lambda: r.port.turn_by_hand(0, 3200), lambda: r.port.turn_by_hand(1, 3200)]
    return r

def test_hand_passes_when_each_wheel_moves_its_own_counter():
    assert hand_rig().bench.hand() is True

def test_hand_finds_a_reversed_encoder():
    r = hand_rig(encoder_wires=[1, -1])
    assert r.bench.hand() is False
    assert "RIGHT" in r.text and "yellow and white" in r.text

def test_hand_finds_crossed_encoder_plugs():
    r = hand_rig(encoders_crossed=True)
    assert r.bench.hand() is False
    assert "other" in r.text

def test_hand_finds_a_dead_encoder():
    r = hand_rig(encoder_wires=[0, 1])
    assert r.bench.hand() is False
    assert "didn't change" in r.text


# first powered spin

READY = "up"

def configured(answers=(), **wiring):
    r = Rig(["y"]); r.bench.setup(); r.lines.clear()
    r.answers = [READY, *answers]
    for k, v in wiring.items(): setattr(r.port, k, v)
    r.port.fastest = 0
    return r

def test_spin_passes_with_correct_wiring_and_stays_slow():
    r = configured(["y", "y"])
    assert r.bench.spin() is True
    assert r.stopped and r.port.fastest < 0.2 * 10700

@pytest.mark.parametrize("wires,enc,forward,fix", [
    (1, -1, "y", "yellow and white"),
    (-1, 1, "n", "red and black"),
    (-1, -1, "n", "both"),
])
def test_spin_names_the_right_wires_to_swap(wires, enc, forward, fix):
    r = configured([forward, "y"], motor_wires=[wires, 1], encoder_wires=[enc, 1])
    assert r.bench.spin() is False
    assert "LEFT" in r.text and fix in r.text and r.stopped

def test_the_suggested_swap_really_fixes_each_case():
    for wires in (1, -1):
        for enc in (1, -1):
            fix = diagnose(count_up=wires * enc > 0, rolled_forward=wires > 0)
            if fix and ("red and black" in fix or "both" in fix): wires_after = -wires
            else: wires_after = wires
            if fix and ("yellow and white" in fix or "both" in fix): enc_after = -enc
            else: enc_after = enc
            assert (wires_after, enc_after) == (1, 1)

def test_nothing_moves_unless_wheels_are_confirmed_off_the_ground():
    r = configured(); r.answers = [""]
    with pytest.raises(Problem):
        r.bench.spin()
    assert r.port.fastest == 0

def test_nothing_moves_until_safety_settings_are_in_place():
    r = Rig([READY, "y", "y"])
    with pytest.raises(Problem, match="setup"):
        r.bench.spin()
    assert r.port.fastest == 0

@pytest.mark.parametrize("volts", [98, 135])
def test_nothing_moves_at_a_bad_battery_voltage(volts):
    r = configured(["y", "y"]); r.port.volts = volts
    with pytest.raises(Problem):
        r.bench.spin()
    assert r.port.fastest == 0

def test_nothing_moves_with_a_fault_showing():
    r = configured(["y", "y"]); r.port.extra_status = 0x40
    with pytest.raises(Problem, match="driver"):
        r.bench.spin()
    assert r.port.fastest == 0

def test_motors_stop_if_you_press_ctrl_c_mid_run():
    r = configured(["y", "y"])
    def interrupt(dt):
        if r.port.target != [0, 0] and r.port.fastest: raise KeyboardInterrupt
    r.clock.listeners.append(interrupt)
    with pytest.raises(KeyboardInterrupt):
        r.bench.spin()
    assert r.stopped


# e-stop

def test_estop_passes_when_it_latches():
    r = configured([""]); r.port.estop_press_at = r.clock.now + 3
    assert r.bench.estop() is True
    assert r.stopped

def test_estop_fails_if_the_button_never_registers():
    r = configured([""])
    assert r.bench.estop() is False
    assert r.stopped

def test_estop_fails_if_motion_resumes_after_release():
    r = configured()
    r.port.estop_press_at = r.clock.now + 3
    def release():
        r.port.estop_press_at, r.port.estop_latched = None, False
    r.answers = [READY, release]
    assert r.bench.estop() is False
    assert r.stopped


def test_estop_passes_even_if_the_stopped_board_refuses_commands():
    r = configured([""]); r.port.estop_press_at = r.clock.now + 3
    real = r.port._apply
    r.port._apply = lambda cmd, d: False if r.port.estop_latched and 32 <= cmd <= 37 else real(cmd, d)
    assert r.bench.estop() is True
    assert "COULD NOT" not in r.text

def test_you_are_warned_if_the_usb_link_dies_while_moving():
    r = configured(["y", "y"])
    def pull(dt):
        if r.port.target != [0, 0]: r.port.dead = True
    r.clock.listeners.append(pull)
    with pytest.raises(Problem, match="SWITCH THE POWER OFF"):
        r.bench.spin()


# losing the computer

def test_silence_passes_when_the_controller_stops_itself():
    r = configured()
    assert r.bench.silence() is True

def test_silence_fails_and_stops_if_the_wheels_keep_going():
    r = configured()
    tick = r.port._tick
    r.clock.listeners[0] = lambda dt: (setattr(r.port, "last_rx", r.clock.now), tick(dt))
    assert r.bench.silence() is False
    assert r.stopped


# top speed

def test_top_measures_and_saves_each_side():
    r = configured(["y"])
    assert r.bench.top() is True
    q = [p[3] for p in r.port.saved["pid"]]
    assert q[0] == pytest.approx(10700, rel=.02) and q[1] == pytest.approx(10500, rel=.02)
    assert r.stopped

def test_top_refuses_full_power_if_the_count_runs_backward():
    r = configured(["y"], encoder_wires=[1, -1])
    with pytest.raises(Problem):
        r.bench.top()
    assert r.port.fastest < 0.2 * 10700 and r.stopped


# flags

def test_startup_noise_does_not_block_a_step():
    # Every power-on of the real board, January 1, 2027
    r = configured(["y", "y"]); r.port.latched_flags = 0x23073000
    assert r.bench.spin() is True
    assert "startup" in r.text

def test_a_leftover_current_error_does_not_block_a_step():
    # January 1, 2027: set by ordinary stops and starts, with nothing wrong
    r = configured(["y", "y"]); r.port.latched_flags = 0x00003000
    assert r.bench.spin() is True

def test_a_real_fault_still_blocks_and_shows_the_raw_code():
    r = configured(); r.port.extra_status = 0x00000080
    with pytest.raises(Problem, match="right motor driver fault.*0x00000080"):
        r.bench.spin()
    assert r.port.fastest == 0

def test_startup_noise_cannot_hide_a_fault_that_is_still_there():
    r = configured(); r.port.latched_flags = 0x23073000; r.port.extra_status = 0x0040
    with pytest.raises(Problem, match="left motor driver fault"):
        r.bench.spin()

def test_flags_seen_while_moving_are_reported():
    r = configured(["y"]); r.port.flags_when_moving = 0x00001000
    r.bench.top()
    assert "left current error" in r.text and "0x00001000" in r.text


# speed control

def test_speed_passes_when_held():
    r = configured()
    assert r.bench.speed() is True
    assert r.stopped

def test_speed_never_starts_when_an_encoder_is_backward():
    r = configured(encoder_wires=[-1, 1])
    with pytest.raises(Problem):
        r.bench.speed()
    assert r.port.fastest < 0.2 * 10700 and r.stopped

def test_speed_reports_poor_tracking():
    r = configured(); r.port.speed_error = 0.12
    assert r.bench.speed() is False

def test_speed_cuts_out_quickly_on_a_runaway():
    r = configured()
    real = r.port._apply
    def flips(cmd, d):
        if cmd == 37 and r.port.encoder_wires[0] == 1 and any(d): r.port.encoder_wires[0] = -1
        return real(cmd, d)
    r.port._apply = flips
    start = r.clock.now
    with pytest.raises(Problem, match="runaway|wrong way"):
        r.bench.speed()
    assert r.stopped and r.clock.now - start < 4


# finding the port

def test_port_is_found_by_usb_maker_id():
    from roboclaw_bench import choose_port
    assert choose_port([("/dev/cu.usbmodem1", 0x2E8A), ("/dev/cu.usbmodem2", 0x03EB)]) == "/dev/cu.usbmodem2"

def test_port_falls_back_to_the_only_usb_modem():
    from roboclaw_bench import choose_port
    assert choose_port([("/dev/cu.Bluetooth", None), ("/dev/ttyACM0", 1)]) == "/dev/ttyACM0"

def test_port_asks_rather_than_guessing_between_two():
    from roboclaw_bench import choose_port
    with pytest.raises(Problem, match="--port"):
        choose_port([("/dev/ttyACM0", 1), ("/dev/ttyACM1", 1)])
