"""
The seven distance sensors, against pretend GPIO pins on a pretend clock.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import time

import pytest

from pi import ultrasonic_sensors
from pi.config import PiConfig, config
from pi.ultrasonic_sensors import READING_MAX_AGE, SENSORS, UltrasonicSensors, check_sensors
from shared.drive_config import STOP_DISTANCE_CM, TOP_SPEED_MPS

OPEN, DEAD = "open", "dead"


class FakeGPIO:
    """Seven HC-SR04s. Each has a distance in cm, or OPEN (nothing in range), or DEAD (no reply)."""
    BCM, IN, OUT, LOW, HIGH, PUD_DOWN = "BCM", "IN", "OUT", 0, 1, "down"

    def __init__(self):
        self.t = 0.0
        self.world = {key: 100.0 for key in SENSORS}
        self.echo = {}        # echo pin -> (goes high at, goes low at)
        self.pinged = []      # (time, key)
        self.modes, self.cleaned, self.raised = {}, False, set()
        self.open_echo = 0.038  # how long a real one holds the line when it hears nothing

    def setmode(self, mode): pass
    def setwarnings(self, on): pass
    def setup(self, pin, mode, pull_up_down=None): self.modes[pin] = (mode, pull_up_down)
    def cleanup(self): self.cleaned = True

    def now(self):
        self.t += 2e-6  # each look at the clock takes a moment
        return self.t

    def sleep(self, seconds):
        self.t += max(0, seconds)

    def output(self, pin, level):
        if level == self.HIGH:
            self.raised.add(pin)
            return
        pulsed = pin in self.raised
        self.raised.discard(pin)
        for key, pins in SENSORS.items():
            if pins.trig == pin and pulsed:
                self.pinged.append((self.t, key))
                sees = self.world[key]
                if sees == DEAD or self.input(pins.echo):
                    return
                start = self.t + 0.00045
                length = self.open_echo if sees == OPEN else sees / 17150
                self.echo[pins.echo] = (start, start + length)

    def input(self, pin):
        start, end = self.echo.get(pin, (0, 0))
        return int(start <= self.t < end)


@pytest.fixture
def rig():
    gpio = FakeGPIO()
    gpio.t = 1.0
    sensors = UltrasonicSensors(gpio=gpio, now=gpio.now, sleep=gpio.sleep)
    sensors.setup()
    return gpio, sensors


# pins

def test_pins_match_the_hand_off():
    assert {key: tuple(pins[:2]) for key, pins in SENSORS.items()} == {
        'fc': (4, 24), 'fl': (7, 25), 'fr': (8, 20), 'rl': (9, 17),
        'rr': (10, 27), 'sl': (22, 23), 'sr': (5, 6)}


def test_no_pin_is_shared_or_reserved():
    used = [pin for pins in SENSORS.values() for pin in pins[:2]]
    assert len(set(used)) == 14
    assert not set(used) & {2, 3, 12, 13, 18, 19}  # IMU and arm servos


def test_the_old_motor_settings_are_gone():
    names = set(vars(PiConfig()))
    assert not [n for n in names if n.startswith(("comp_", "fl_", "fr_", "rl_", "rr_", "pwm"))]


def test_echo_pins_are_pulled_down_so_a_broken_wire_looks_dead(rig):
    gpio, _ = rig
    for pins in SENSORS.values():
        assert gpio.modes[pins.echo] == (gpio.IN, gpio.PUD_DOWN)
        assert gpio.modes[pins.trig][0] == gpio.OUT


def test_cleanup_releases_the_pins(rig):
    gpio, sensors = rig
    sensors.cleanup()
    assert gpio.cleaned


def test_missing_gpio_is_an_error_not_a_quiet_switch_to_pretend_readings(monkeypatch):
    monkeypatch.setattr(ultrasonic_sensors, "GPIO", None)
    with pytest.raises(RuntimeError):
        UltrasonicSensors(simulate=False).setup()


# one ping

@pytest.mark.parametrize("cm", [1.0, 5.0, 20.0, 150.0, 390.0])
def test_a_ping_measures_distance(rig, cm):
    gpio, sensors = rig
    gpio.world['fc'] = cm
    assert sensors.ping('fc').distance_cm == pytest.approx(cm, abs=0.5)


def test_nothing_in_range_is_an_answer(rig):
    gpio, sensors = rig
    gpio.world['fc'] = OPEN
    ping = sensors.ping('fc')
    assert ping.kind == "nothing in range" and ping.distance_cm == 400


def test_a_dead_sensor_gives_no_answer(rig):
    gpio, sensors = rig
    gpio.world['fc'] = DEAD
    ping = sensors.ping('fc')
    assert ping.kind == "no answer" and ping.distance_cm is None


def test_an_echo_line_still_high_from_the_last_ping_is_not_a_reading(rig):
    gpio, sensors = rig
    gpio.world['fc'], gpio.open_echo = OPEN, 0.2
    assert sensors.ping('fc').kind == "nothing in range"
    gpio.world['fc'] = 50.0
    ping = sensors.ping('fc')
    assert ping.kind == "still busy" and ping.distance_cm is None


# scanning

def scan(gpio, sensors, seconds):
    end = gpio.t + seconds
    while gpio.t < end:
        sensors.scan_one()


def test_scanning_while_parked_covers_all_seven(rig):
    gpio, sensors = rig
    scan(gpio, sensors, 0.25)
    assert set(sensors.distances(gpio.t)) == set(SENSORS)


def test_pings_are_far_enough_apart_not_to_hear_each_other(rig):
    gpio, sensors = rig
    scan(gpio, sensors, 1)
    times = [t for t, _ in gpio.pinged]
    # Sound from 4 m away takes 23 ms to come back.
    assert min(b - a for a, b in zip(times, times[1:])) > 0.0233


def test_sensors_facing_the_motion_are_read_most_often(rig):
    gpio, sensors = rig
    sensors.watching = lambda: ('fc', 'fl', 'fr')
    scan(gpio, sensors, 1)
    gpio.pinged.clear()
    scan(gpio, sensors, 2)
    def longest_gap(key):
        times = [t for t, k in gpio.pinged if k == key]
        return max(b - a for a, b in zip(times, times[1:]))
    for key in ('fc', 'fl', 'fr'):
        assert longest_gap(key) < 0.15
    for key in ('rl', 'rr', 'sl', 'sr'):
        assert longest_gap(key) < READING_MAX_AGE


def test_a_reading_older_than_the_limit_no_longer_counts(rig):
    gpio, sensors = rig
    scan(gpio, sensors, 0.25)
    assert sensors.distances(gpio.t + READING_MAX_AGE + 0.3) == {}


def test_a_sensor_that_dies_drops_out_and_the_rest_carry_on(rig):
    gpio, sensors = rig
    scan(gpio, sensors, 0.3)
    gpio.world['fl'] = DEAD
    scan(gpio, sensors, READING_MAX_AGE + 0.3)
    assert set(sensors.distances(gpio.t)) == set(SENSORS) - {'fl'}


def test_one_missed_answer_does_not_make_a_sensor_dead(rig):
    gpio, sensors = rig
    sensors.watching = lambda: ('fc', 'fl', 'fr')
    scan(gpio, sensors, 0.5)
    gpio.world['fc'] = DEAD
    scan(gpio, sensors, 0.13)
    gpio.world['fc'] = 60.0
    assert 'fc' in sensors.distances(gpio.t)


def test_a_dying_sensor_is_noticed_before_the_car_reaches_what_it_missed():
    assert READING_MAX_AGE * TOP_SPEED_MPS * 100 < STOP_DISTANCE_CM


def test_header_values(rig):
    gpio, sensors = rig
    gpio.world.update(fc=0.05, fl=OPEN, fr=DEAD, rl=25.0)
    scan(gpio, sensors, 0.5)
    mm = sensors.header_values(gpio.t)
    assert mm['fc'] >= 1      # touching must not look like "no reading"
    assert mm['fl'] == 4000
    assert mm['fr'] == 0
    assert mm['rl'] == pytest.approx(250, abs=5)


def test_the_scan_thread_survives_an_error_and_its_readings_go_stale():
    sensors = UltrasonicSensors(simulate=True)
    sensors.setup()
    sensors.start()
    time.sleep(0.3)
    assert len(sensors.distances()) == 7
    sensors.ping = lambda key: 1 / 0
    time.sleep(READING_MAX_AGE + 0.3)
    assert sensors.distances() == {}
    sensors.cleanup()


# the guided check on the real sensors

def run_check(gpio, sensors, touching, unplugged=DEAD):
    """Run the check with someone who does as asked. Returns (passed, what it said)."""
    said = []

    def ask(prompt):
        said.append(prompt)
        key = next((k for k, p in SENSORS.items() if p.name in prompt.lower()), None)
        if "cover" in prompt.lower():
            gpio.world[key] = touching
        elif "unplug" in prompt.lower():
            gpio.world[key] = unplugged
        elif key:
            gpio.world[key] = OPEN
        return ""

    return check_sensors(sensors, ask=ask, say=said.append), "\n".join(said)


def test_the_check_passes_with_sensors_that_behave(rig):
    passed, text = run_check(*rig, touching=2.5)
    assert passed, text


def test_the_check_fails_if_touching_looks_like_open_space(rig):
    passed, text = run_check(*rig, touching=OPEN)
    assert not passed and "don't drive" in text.lower()


def test_the_check_fails_if_a_working_sensor_does_not_always_answer(rig):
    gpio, sensors = rig
    real, calls = sensors.ping, []
    def flaky(key):
        calls.append(key)
        return ultrasonic_sensors.Ping("no answer", None) if len(calls) % 10 == 0 else real(key)
    sensors.ping = flaky
    passed, text = run_check(gpio, sensors, touching=2.5)
    assert not passed and "didn't answer" in text


def test_the_check_fails_if_an_unplugged_sensor_still_seems_to_answer(rig):
    passed, text = run_check(*rig, touching=2.5, unplugged=OPEN)
    assert not passed and "unplugged" in text
