#!/usr/bin/env python3
"""
Main Raspberry Pi hardware control script.

The car stops and looks. It sends the server one picture, waits for the answer
to that picture, makes the move, stops, and sends the next one.

In manual mode the server sends commands without waiting for pictures. Those
act at once, and a newer one replaces the move in progress.

If the motor controller locks the car, this program stays running but won't
move or talk to the server until it is stopped and started again.
"""

import sys
import time
import signal
import argparse
from typing import Callable, Optional

from pi.camera_streamer import CameraStreamer
from pi.motor_controller import MotorController
from pi.ultrasonic_sensors import UltrasonicSensors, show_readings
from pi.network_client import NetworkClient
from pi.config import config
from shared.obstacles import NAMES, watched
from shared.protocol import NOT_AN_ANSWER, MotorCommand, SensorData
from shared.utils import setup_logging


logger = setup_logging(__name__)


class CarHardware:
    """
    Main hardware controller for the robot car.

    Orchestrates camera, motors, sensors, and network communication.
    """

    def __init__(self, simulate: bool = False):
        self.simulate = simulate
        self.running = True
        self.camera = CameraStreamer(simulate=simulate)
        self.motors = MotorController(guard=self.why_blocked, simulate=simulate)
        self.sensors = UltrasonicSensors(simulate=simulate,
                                         watching=lambda: watched(*self.motors.heading()))
        self.network = NetworkClient()
        self._frame_id = 0
        self._clean = False

        logger.info(f"CarHardware initialized (simulate={simulate})")

    # ---- starting and finishing ----

    def setup(self) -> None:
        """Set up all hardware. The motors come last, so nothing can move if another part fails."""
        logger.info("Setting up hardware...")
        self.sensors.setup()
        self.sensors.start()
        self.camera.setup()
        self.motors.setup()
        logger.info("Hardware setup complete")

    def shut_down(self) -> None:
        """
        Ask the car to stop and the program to finish.

        Safe to call from a signal handler, because it only sets flags. The
        motor thread sees its flag and stops the motors.
        """
        self.running = False
        self.motors.closing = True

    def cleanup(self) -> None:
        """Clean up all hardware resources, motors first."""
        if self._clean:
            return
        self._clean = True
        for name, clean in (("motors", self.motors.cleanup), ("sensors", self.sensors.cleanup),
                            ("camera", self.camera.cleanup), ("network", self.network.disconnect)):
            try:
                clean()
            except Exception as e:
                logger.error(f"Error cleaning up {name}: {e!r}")
            if name == "motors":
                logger.info("Motors stopped")
        logger.info("Cleanup complete")

    # ---- obstacles ----

    def why_blocked(self, left: float, right: float) -> Optional[str]:
        """
        Why the car may not move this way right now, or None.

        The motor thread asks before every drive message. Only sensors facing
        the motion count, so something touching the front doesn't stop the car
        from backing away.
        """
        distances = self.sensors.distances()
        for key, closest in watched(left, right).items():
            if key not in distances:
                return f"the {NAMES[key]} sensor isn't answering"
            if distances[key] < closest:
                return f"{NAMES[key]} sees something at {distances[key]:.1f} cm (limit {closest:.0f})"
        return None

    # ---- stop and look ----

    def _ready(self) -> bool:
        """True while it makes sense to carry on with the current step."""
        return self.running and not self.motors.fault and self.network.is_connected()

    def run(self) -> None:
        """Send a picture, wait for the answer, move, repeat."""
        try:
            while self.running:
                if self.motors.fault:
                    self._stay_locked()
                elif not self.network.is_connected():
                    self.network.reconnect_loop(lambda: self.running and not self.motors.fault)
                else:
                    self._look_and_move()
        finally:
            self.motors.stop("the main loop ended")

    def _look_and_move(self) -> None:
        frame_id = self._send_picture()
        if frame_id is None:
            time.sleep(0.1)
            return
        command = self._wait_for_command(frame_id)
        if command:
            self._make_move(command)

    def _send_picture(self) -> Optional[int]:
        """Send a picture with the latest distances. Returns its number, or None if it didn't go."""
        picture = self.camera.capture_frame()
        if picture is None:
            return None
        self._frame_id = self._frame_id % 65535 + 1  # 1 to 65535, never NOT_AN_ANSWER
        distances = SensorData(**self.sensors.header_values(), frame_id=self._frame_id)
        logger.info(f"Picture {self._frame_id}, distances {distances.to_dict()}")
        return self._frame_id if self.network.send_frame(picture, sensor_data=distances) else None

    def _wait_for_command(self, frame_id: int) -> Optional[MotorCommand]:
        """Wait for the answer to this picture, or for a manual command."""
        give_up = time.monotonic() + config.answer_timeout
        while self._ready() and time.monotonic() < give_up:
            command = self.network.receive_command(timeout=0.1)
            if command is None:
                continue
            if command.frame_id in (NOT_AN_ANSWER, frame_id):
                return command
            logger.info(f"Ignoring an answer to picture {command.frame_id}")
        return None

    def _make_move(self, command: MotorCommand) -> None:
        """Run one move to its end, letting manual commands and stops through."""
        logger.info(f"Command: {command}")
        self.motors.move(command)
        while self.motors.busy and self._ready():
            newer = self.network.receive_command(timeout=0.02)
            if newer is None:
                continue
            if newer.is_stop or newer.frame_id == NOT_AN_ANSWER:
                logger.info(f"Command: {newer}")
                self.motors.move(newer)
            else:
                logger.info(f"Ignoring an extra answer to picture {newer.frame_id}")
        self.motors.stop("lost the server" if self.running else "shutting down")
        if self._ready():
            time.sleep(config.settle_time)

    def _stay_locked(self) -> None:
        """Leave the server and wait for a person to restart the program."""
        self.network.disconnect()
        while self.running:
            logger.error(f"CAR LOCKED: {self.motors.fault}. Check the car, then stop this program "
                         f"(Ctrl-C) and start it again.")
            remind_at = time.monotonic() + 10
            while self.running and time.monotonic() < remind_at:
                time.sleep(0.1)

    # ---- tests ----

    def test_motors(self, ask: Callable[[str], str] = input, seconds: float = 1.0) -> bool:
        """Run each direction briefly. The sensors are ignored, so the wheels must be off the floor."""
        if ask("Both wheels off the floor, e-stop in reach? Type 'up' to go: ").strip().lower() != "up":
            logger.info("Not started")
            return False
        self.motors.guard = lambda left, right: None
        try:
            for name, make in (("Forward", MotorCommand.forward), ("Backward", MotorCommand.backward),
                               ("Rotate left", MotorCommand.rotate_left), ("Rotate right", MotorCommand.rotate_right)):
                logger.info(f"Testing: {name}")
                if not self.motors.move(make(150, round(seconds * 1000))):
                    return False
                while self.motors.busy:
                    time.sleep(0.02)
                if self.motors.fault or self.motors.failed_start:
                    logger.error(f"{name} didn't pass: {self.motors.fault or self.motors.failed_start}")
                    return False
                time.sleep(0.5)
        finally:
            self.motors.guard = self.why_blocked
        logger.info("Motor test complete")
        return True


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="AI Car Hardware Control (Raspberry Pi)"
    )

    parser.add_argument(
        '--simulate',
        action='store_true',
        help='Run with simulated motors, sensors and camera'
    )

    parser.add_argument(
        '--server',
        type=str,
        default=config.server_host,
        help=f'Server host (default: {config.server_host})'
    )

    parser.add_argument(
        '--port',
        type=int,
        default=config.server_port,
        help=f'Server port (default: {config.server_port})'
    )

    parser.add_argument(
        '--test-motors',
        action='store_true',
        help='Run each motor direction with the wheels off the floor, and exit'
    )

    parser.add_argument(
        '--test-camera',
        action='store_true',
        help='Test camera capture and exit'
    )

    parser.add_argument(
        '--test-sensors',
        action='store_true',
        help='Show the distance sensors and exit. For the guided check: python3 -m pi.ultrasonic_sensors --check'
    )

    args = parser.parse_args()

    config.server_host = args.server
    config.server_port = args.port

    car = CarHardware(simulate=args.simulate)
    if not (args.test_camera or args.test_sensors):  # those don't use the motors
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):  # SIGHUP: the SSH session dropped
            signal.signal(sig, lambda *_: car.shut_down())

    try:
        if args.test_motors:
            car.motors.setup()
            sys.exit(0 if car.test_motors() else 1)

        if args.test_camera:
            car.camera.setup()
            for i in range(10):
                frame = car.camera.capture_frame()
                logger.info(f"Picture {i + 1}: {f'{len(frame)} bytes' if frame else 'FAILED'}")
                time.sleep(0.5)
            return

        if args.test_sensors:
            car.sensors.setup()
            show_readings(car.sensors)
            return

        car.setup()
        car.run()

    except KeyboardInterrupt:
        pass
    except Exception as e:
        logger.error(f"Fatal error: {e}")
        logger.debug("Details", exc_info=True)
        sys.exit(1)
    finally:
        car.cleanup()


if __name__ == "__main__":
    main()
