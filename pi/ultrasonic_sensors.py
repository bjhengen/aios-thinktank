"""
The seven HC-SR04 distance sensors.

One thread reads them one at a time, and everything else uses its latest
readings. The sensors facing the way the car is moving are read most often.

A sensor can say three things: a distance, "nothing in range", or nothing at
all. Only the last means it isn't working, and a reading that isn't renewed
stops counting after READING_MAX_AGE. Run the guided check before trusting
that on real sensors:

    python3 -m pi.ultrasonic_sensors --check
"""

import argparse
import random
import threading
import time
from collections import Counter
from typing import Callable, Dict, Iterable, NamedTuple, Optional

try:
    import RPi.GPIO as GPIO
except ImportError:
    GPIO = None

from pi.config import config
from shared.drive_config import STOP_DISTANCE_CM
from shared.obstacles import NAMES
from shared.protocol import NOTHING_IN_RANGE_CM, SENSOR_KEYS
from shared.utils import setup_logging


logger = setup_logging(__name__)


class Pins(NamedTuple):
    trig: int
    echo: int
    name: str


class Ping(NamedTuple):
    """One measurement. distance_cm is None unless the sensor answered."""
    kind: str  # "distance", "nothing in range", "no answer" or "still busy"
    distance_cm: Optional[float]


class Reading(NamedTuple):
    distance_cm: float
    time: float


SENSORS = {key: Pins(*config.ultrasonic_pins[key], NAMES[key]) for key in SENSOR_KEYS}

CM_PER_SECOND = 34300 / 2    # sound goes there and back
ANSWER_TIMEOUT = 0.010       # a working sensor raises its echo line in about half a millisecond
ECHO_TIMEOUT = 0.025         # 4 m and back takes 23 ms
PING_SPACING = 0.030         # long enough that one sensor's sound has died away before the next
READING_MAX_AGE = 0.6        # seconds. At 0.25 m/s the car covers 15 cm in this time


class UltrasonicSensors:
    """Reads the sensors in the background and keeps the latest distances."""

    def __init__(self, simulate: bool = False, watching: Callable[[], Iterable[str]] = lambda: (),
                 gpio=None, now: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        """
        Args:
            simulate: make up readings instead of using the pins
            watching: returns the keys of the sensors facing the current motion
            gpio, now, sleep: replacements for tests
        """
        self.simulate = simulate
        self.watching = watching
        self._gpio = gpio or GPIO
        self._now, self._sleep = now, sleep

        self._lock = threading.Lock()
        self._latest: Dict[str, Reading] = {}
        self._pinged = dict.fromkeys(SENSORS, 0.0)
        self._watched_in_a_row = 0
        self._thread: Optional[threading.Thread] = None
        self._scanning = False

        if simulate:
            logger.warning("Ultrasonic sensors in SIMULATION mode")

    # ---- starting and finishing ----

    def setup(self) -> None:
        """Set up the pins."""
        if self.simulate:
            return
        # The motors are real even if this library is missing, so never fall
        # back to made-up readings.
        if self._gpio is None:
            raise RuntimeError("RPi.GPIO isn't available, so the distance sensors can't be read")

        gpio = self._gpio
        gpio.setmode(gpio.BCM)
        gpio.setwarnings(False)
        for pins in SENSORS.values():
            gpio.setup(pins.trig, gpio.OUT)
            gpio.output(pins.trig, gpio.LOW)
            # Pulled down, so a broken echo wire reads as "no answer"
            gpio.setup(pins.echo, gpio.IN, pull_up_down=gpio.PUD_DOWN)
        self._sleep(0.1)
        logger.info("Ultrasonic sensors ready")

    def start(self) -> None:
        """Start reading in the background."""
        self._scanning = True
        self._thread = threading.Thread(target=self._scan, name="sensors", daemon=True)
        self._thread.start()

    def cleanup(self) -> None:
        """Stop reading and release the pins. Nothing else on the car uses GPIO."""
        self._scanning = False
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
        if self._gpio is not None and not self.simulate:
            self._gpio.cleanup()

    # ---- the latest readings, from any thread ----

    def distances(self, now: float = None) -> Dict[str, float]:
        """Distance in cm for every sensor that is answering. One that isn't is left out."""
        now = self._now() if now is None else now
        with self._lock:
            return {key: reading.distance_cm for key, reading in self._latest.items()
                    if now - reading.time <= READING_MAX_AGE}

    def header_values(self, now: float = None) -> Dict[str, int]:
        """Distances in mm for the picture header, with 0 for a sensor that isn't answering."""
        known = self.distances(now)
        return {key: max(1, round(known[key] * 10)) if key in known else 0 for key in SENSORS}

    # ---- reading ----

    def ping(self, key: str) -> Ping:
        """Measure with one sensor. Takes up to about 26 ms."""
        if self.simulate:
            return Ping("distance", 50.0 + random.uniform(-20, 100))

        gpio, now = self._gpio, self._now
        trig, echo, _ = SENSORS[key]

        if gpio.input(echo):
            return Ping("still busy", None)  # listening for the last ping's echo
        gpio.output(trig, gpio.HIGH)
        self._sleep(0.00001)
        gpio.output(trig, gpio.LOW)

        asked = now()
        while not gpio.input(echo):
            if now() - asked > ANSWER_TIMEOUT:
                return Ping("no answer", None)
        start = now()
        while gpio.input(echo):
            if now() - start > ECHO_TIMEOUT:
                return Ping("nothing in range", NOTHING_IN_RANGE_CM)
        return Ping("distance", min((now() - start) * CM_PER_SECOND, NOTHING_IN_RANGE_CM))

    def _next_sensor(self) -> str:
        """The sensors facing the motion take turns, with one of the others after each round."""
        watched = [key for key in self.watching() if key in SENSORS]
        others = [key for key in SENSORS if key not in watched]
        if others and self._watched_in_a_row >= len(watched):
            self._watched_in_a_row = 0
            group = others
        else:
            self._watched_in_a_row += 1
            group = watched
        return min(group, key=self._pinged.get)

    def scan_one(self) -> None:
        """Read the next sensor, then wait until it's quiet enough for another."""
        began = self._now()
        key = self._next_sensor()
        self._pinged[key] = began
        ping = self.ping(key)
        if ping.distance_cm is not None:
            with self._lock:
                self._latest[key] = Reading(ping.distance_cm, self._now())
        self._sleep(max(0, began + PING_SPACING - self._now()))

    def _scan(self) -> None:
        while self._scanning:
            try:
                self.scan_one()
            except Exception as e:
                # The readings go stale, and the car won't move on stale readings.
                logger.error(f"Error reading the distance sensors: {e!r}")
                self._sleep(0.1)


def describe(ping: Ping) -> str:
    return f"{ping.distance_cm:.1f} cm" if ping.kind == "distance" else ping.kind


def check_sensors(sensors: UltrasonicSensors, ask: Callable[[str], str] = input,
                  say: Callable[[str], None] = print) -> bool:
    """
    Guided check of what the car assumes about its sensors: a working one always
    answers, something touching it reads as close, and an unplugged one is silent.
    """
    pings = 50
    problems = []

    def measure(key):
        results = []
        for _ in range(pings):
            sensors._sleep(2 * PING_SPACING)
            ping = sensors.ping(key)
            if ping.kind == "still busy":
                sensors._sleep(0.25)
                ping = sensors.ping(key)
            results.append(ping)
        counts = Counter(p.kind for p in results)
        near = [p.distance_cm for p in results if p.kind == "distance"]
        span = f", {min(near):.1f} to {max(near):.1f} cm" if near else ""
        say("    " + ", ".join(f"{kind}: {n}" for kind, n in counts.items()) + span)
        return results

    def problem(text):
        say(f"    PROBLEM: {text}")
        problems.append(text)

    def unanswered(key, results):
        missed = sum(p.distance_cm is None for p in results)
        if missed > 1:  # the car shrugs off a single miss
            problem(f"the {SENSORS[key].name} sensor didn't answer {missed} of {pings} times")

    for key, pins in SENSORS.items():
        ask(f"Keep the space in front of the {pins.name} sensor clear, then press Enter. ")
        results = measure(key)
        unanswered(key, results)
        nearest = min((p.distance_cm for p in results if p.distance_cm is not None), default=None)
        if nearest is not None and nearest < STOP_DISTANCE_CM:
            problem(f"the {pins.name} sensor sees something {nearest:.0f} cm away. Is it seeing the car or the floor?")

        ask(f"Cover the {pins.name} sensor with your hand, touching it, then press Enter. ")
        results = measure(key)
        unanswered(key, results)
        far = sum((p.distance_cm or 0) >= STOP_DISTANCE_CM for p in results)
        if far > pings * 0.05:
            problem(f"the {pins.name} sensor missed your hand {far} of {pings} times")

    key, pins = next(iter(SENSORS.items()))
    ask(f"Unplug the echo wire of the {pins.name} sensor, then press Enter. ")
    if any(p.kind != "no answer" for p in measure(key)):
        problem(f"the {pins.name} sensor still seems to answer when unplugged")
    ask(f"Plug the {pins.name} sensor back in, then press Enter. ")
    unanswered(key, measure(key))

    if problems:
        say("Don't drive yet. Send these lines to Claude Code:")
        for text in problems:
            say(f"  - {text}")
    else:
        say("All seven sensors behave the way the car expects.")
    return not problems


def show_readings(sensors: UltrasonicSensors, rounds: int = 10) -> None:
    """Print every sensor's reading a few times."""
    for i in range(rounds):
        print(f"Reading {i + 1} of {rounds}")
        for key, pins in SENSORS.items():
            print(f"  {pins.name:13s} {describe(sensors.ping(key))}")
            time.sleep(2 * PING_SPACING)
        time.sleep(0.5)


def main() -> None:
    parser = argparse.ArgumentParser(description="Test the distance sensors")
    parser.add_argument("--check", action="store_true",
                        help="guided check of every sensor; do this before the first drive")
    args = parser.parse_args()
    sensors = UltrasonicSensors()
    sensors.setup()
    try:
        if args.check:
            check_sensors(sensors)
        else:
            show_readings(sensors)
    except KeyboardInterrupt:
        pass
    finally:
        sensors.cleanup()


if __name__ == "__main__":
    main()
