"""
Drives the two motors through the RoboClaw.

One thread does all the talking to the RoboClaw. Everything else asks it to
move or stop, and those calls return at once. That way two messages can't mix,
and a stop never has to wait for anything longer than one failed read.

If the e-stop is pressed, USB drops out, or a motor misbehaves, the car locks:
it stops and refuses every command until the program is started again.
"""

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

from shared.drive_config import MAX_MOVE_MS, speed_to_counts
from shared.protocol import Direction, MotorCommand
from shared.utils import setup_logging
from pi.roboclaw_lib import FAULTS, WARNINGS, Bench, CommError, Problem, RoboClaw, choose_port
from pi.sim_roboclaw import SimulatedPort
from pi.wheel_watch import WheelWatch


logger = setup_logging(__name__)

ESTOP_BIT = 0x0001
PORT_TIMEOUT = 0.05  # seconds. A failed exchange is three tries, so about 0.15 s

# Takes signed left and right speeds. Returns why the car may not move that way, or None.
Guard = Callable[[float, float], Optional[str]]


class MotorFault(Exception):
    """Something is wrong with the motors or the RoboClaw."""


@dataclass(eq=False)
class Move:
    """One move in progress. Speeds are counts per second, forward positive."""
    left: float
    right: float
    ends: float


def open_roboclaw_port():
    """Find the RoboClaw by its USB id and open it."""
    import serial
    from serial.tools import list_ports
    name = choose_port([(p.device, p.vid) for p in list_ports.comports()])
    logger.info(f"RoboClaw found on {name}")
    return serial.Serial(name, 115200, timeout=PORT_TIMEOUT, write_timeout=0.1, exclusive=True)


def wheel_targets(command: MotorCommand) -> Tuple[float, float]:
    """Signed counts per second for each wheel."""
    sign = {Direction.FORWARD: 1, Direction.BACKWARD: -1, Direction.STOP: 0}
    return (sign[command.left_dir] * speed_to_counts(command.left_speed),
            sign[command.right_dir] * speed_to_counts(command.right_speed))


class MotorController:
    """Controls the left and right motors. Safe to use from any thread."""

    MOVING_STEP = 0.05  # seconds between rounds while moving
    PARKED_STEP = 0.2   # and while parked, to notice the e-stop or lost USB

    def __init__(self, guard: Guard, simulate: bool = False, open_port: Callable = None,
                 now: Callable[[], float] = time.monotonic):
        """
        Args:
            guard: asked before every drive message whether the way is clear
            simulate: use a simulated RoboClaw
            open_port: returns the port to use, for tests
            now: clock to use, for tests
        """
        self.guard = guard
        self._open_port = open_port or (SimulatedPort if simulate else open_roboclaw_port)
        self._now = now
        self._port = self._rc = self._thread = None

        self._changed = threading.Condition()  # guards the fields below
        self._move: Optional[Move] = None
        self._parked = True    # a stop has been sent since the last move
        self._poked = False    # there is news for the motor thread
        self.fault: Optional[str] = None  # why the car is locked

        # A plain flag, so a signal handler can set it without taking a lock.
        self.closing = False

        # Used only by the motor thread
        self._watch: Optional[WheelWatch] = None  # kept until the car parks
        self._warnings = 0

    # ---- starting and finishing ----

    def setup(self) -> None:
        """Connect to the RoboClaw and start the motor thread. Raises if it isn't safe to drive."""
        self.connect()
        self._thread = threading.Thread(target=self._run, name="motors", daemon=True)
        self._thread.start()

    def connect(self) -> None:
        """Open the port and check the RoboClaw is ready."""
        self._port = self._open_port()
        rc = RoboClaw(self._port)
        try:
            status = rc.status()
            if status & ESTOP_BIT:
                raise Problem("The e-stop is on. Turn the car's power switch off and on, "
                              "then start this program again.")
            faults = [text for bit, text in FAULTS.items() if status & bit]
            if faults:
                raise Problem("The RoboClaw reports: " + ", ".join(faults))
            # The bench script decides what the safe settings are.
            wrong = [name for name, current, wanted, _ in Bench(rc)._wanted() if current != wanted]
            if wrong:
                raise Problem("The RoboClaw's settings aren't safe to drive with: " + ", ".join(wrong) +
                              ". Run the setup step in software/roboclaw/roboclaw_bench.py.")
            rc.drive_power(0, 0)
            logger.info(f"RoboClaw ready, battery {rc.volts():.1f}V")
        except BaseException as e:
            self._port.close()
            if isinstance(e, CommError):
                raise Problem(f"The RoboClaw isn't answering ({e}). Is the car's power switch on?") from e
            raise
        self._rc = rc

    def cleanup(self) -> None:
        """Stop the motors, end the motor thread and close the port."""
        self.closing = True
        if self._rc is None:
            return
        if self._thread:
            with self._changed:
                self._changed.notify_all()
            self._thread.join(timeout=3)
            if self._thread.is_alive():
                logger.error("The motor thread didn't finish. If the wheels are turning, press the e-stop.")
        self._port.close()
        self._rc = None

    # ---- asking for things, from any thread ----

    def move(self, command: MotorCommand) -> bool:
        """
        Start a move, replacing any current one. Returns at once.

        The move ends after its duration, or after MAX_MOVE_MS if that is sooner
        or the duration is 0. Returns False if the car is locked or shutting down.
        """
        left, right = wheel_targets(command)
        if not left and not right:
            self.stop("told to stop")
            return True
        seconds = min(command.duration_ms or MAX_MOVE_MS, MAX_MOVE_MS) / 1000
        with self._changed:
            if self.fault or self.closing or self._rc is None:
                logger.warning(f"Not moving: {self.fault or 'the motors are off'}")
                return False
            self._move = Move(left, right, self._now() + seconds)
            self._parked = False
            self._poke()
        return True

    def stop(self, reason: str) -> None:
        """End the current move. The car isn't locked, so a later move can start."""
        with self._changed:
            moving = self._move is not None
            if moving:
                self._move = None
                self._poke()
        if moving:  # logged last, because writing to a frozen terminal can hang
            logger.info(f"Stopping: {reason}")

    def heading(self) -> Tuple[float, float]:
        """The signed left and right speeds being asked for, or zeros."""
        with self._changed:
            return (self._move.left, self._move.right) if self._move else (0, 0)

    @property
    def busy(self) -> bool:
        """True from the start of a move until the RoboClaw has been told to stop."""
        with self._changed:
            return not self._parked and self.fault is None

    def _poke(self) -> None:
        """Have the motor thread act now. Call with the lock held."""
        self._poked = True
        self._changed.notify_all()

    # ---- the motor thread ----

    def _run(self) -> None:
        try:
            while not self.closing:
                wait = self.step()
                with self._changed:
                    if wait > 0 and not self._poked and not self.closing:
                        self._changed.wait(wait)
        finally:
            self._final_stop()

    def step(self) -> float:
        """
        One round with the RoboClaw: drive or stop, then check that all is well.

        Only the motor thread calls this. Returns how long to wait before the next round.
        """
        with self._changed:
            self._poked = False
            if self.fault or self.closing or (self._move and self._now() >= self._move.ends):
                self._move = None
            move = self._move
        try:
            if self.fault:
                return self._hold_locked()
            return self._drive(move) if move else self._park()
        except Exception as e:  # a vanished USB port can raise almost anything
            self._lock_car(e)
            return self.PARKED_STEP

    def _drive(self, move: Move) -> float:
        try:
            blocked = self.guard(move.left, move.right)
        except Exception as e:
            raise MotorFault(f"the sensor check failed: {e!r}") from e
        if blocked:
            with self._changed:
                if self._move is not move:
                    return 0
                self._move = None
            wait = self._park()
            logger.warning(f"Blocked: {blocked}")  # after stopping, because a frozen terminal can hang
            return wait

        if self._watch is None:
            self._watch = WheelWatch(self._rc.counts(), self._now())

        if self._move is not move or self.closing:
            return 0
        self._rc.drive_speed(move.left, move.right)
        if self._move is not move:
            return 0  # stopped while that was being sent, so go and stop

        self._check_status()
        problem = self._watch.problem((move.left, move.right), self._rc.counts(), self._now())
        if problem:
            hint = self._warning_text(self._warnings)
            raise MotorFault(problem + (f" (the RoboClaw also says: {hint})" if hint else ""))
        return max(0, min(self.MOVING_STEP, move.ends - self._now()))

    def _park(self) -> float:
        self._rc.drive_power(0, 0)  # doesn't depend on the encoders
        self._watch = None
        with self._changed:
            if self._move is None:
                self._parked = True
                self._changed.notify_all()
        self._check_status()
        return self.PARKED_STEP

    def _check_status(self) -> None:
        status = self._rc.status()
        if status & ESTOP_BIT:
            raise MotorFault("the e-stop was pressed")
        faults = [text for bit, text in FAULTS.items() if status & bit]
        if faults:
            raise MotorFault("the RoboClaw reports " + ", ".join(faults))
        if self._warning_text(status) and status != self._warnings:
            logger.warning("RoboClaw: " + self._warning_text(status))
        self._warnings = status

    @staticmethod
    def _warning_text(status: int) -> str:
        return ", ".join(text for bit, text in WARNINGS.items() if status & bit)

    def _lock_car(self, error: Exception) -> None:
        """Stop for good. Only starting the program again clears this."""
        with self._changed:
            self._move = None
            self.fault = str(error) if isinstance(error, MotorFault) else "lost contact with the RoboClaw"
            self._changed.notify_all()
        self._send_stop()
        if not isinstance(error, MotorFault):
            try:  # a board with the e-stop on may refuse drive commands
                if self._rc.status() & ESTOP_BIT:
                    self.fault = "the e-stop was pressed"
            except Exception:
                pass
        logger.error(f"CAR LOCKED: {self.fault} ({error})")

    def _hold_locked(self) -> float:
        self._send_stop()
        return self.PARKED_STEP

    def _send_stop(self) -> bool:
        try:
            self._rc.drive_power(0, 0)
            return True
        except Exception:
            return False

    def _final_stop(self) -> None:
        if not any(self._send_stop() for _ in range(5)):
            logger.error("COULD NOT CONFIRM THE MOTORS STOPPED. If the wheels are turning, press the e-stop.")
        with self._changed:
            self._move = None
            self._parked = True
            self._changed.notify_all()
