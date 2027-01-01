"""
Command generator - converts AI vision responses to motor commands.

This module handles:
1. Prompt engineering for the vision model
2. Parsing AI responses to extract motor commands
3. Validating and sanitizing commands
"""

import re
from typing import List, Optional, Tuple
from dataclasses import dataclass, field
from collections import deque

from shared.drive_config import (
    MAX_MOVE_MS, STOP_DISTANCE_CM, TURN_STOP_DISTANCE_CM, speed_to_counts, turn_ms, COUNTS_PER_METER
)
from shared.obstacles import watched
from shared.protocol import MotorCommand, Direction, SensorData
from shared.utils import setup_logging


logger = setup_logging(__name__)


_LOCATION_NAME_RE = re.compile(r'^[a-z][a-z0-9_]{0,15}$')


def is_valid_location_name(name: str) -> bool:
    """True iff `name` is a safe location identifier for the map.

    Rules: lowercase, starts with a letter, only [a-z0-9_], 1-16 chars total.
    Used to reject hallucinated multi-word or punctuated names before they
    pollute the map.
    """
    return bool(name) and bool(_LOCATION_NAME_RE.match(name))


@dataclass
class ControlState:
    """Current control state and context."""
    current_goal: str = ""
    last_command: Optional[MotorCommand] = None
    last_observation: str = ""
    last_assessment: str = ""
    last_reasoning: str = ""
    steps_taken: int = 0
    obstacles_detected: int = 0
    blind_frames: int = 0  # Consecutive frames with poor visibility
    just_backed_up: bool = False  # True if last command was a reflex backup
    backup_count: int = 0  # How many times we've backed up in this stuck situation
    stuck_streak: int = 0  # Consecutive BWD/STOP commands while front sensors still blocked
    last_escape_rotate_dir: Optional[str] = None  # 'left'|'right' — alternate to break loops
    rotate_streak: int = 0  # Consecutive same-direction rotations while front still blocked
    last_rotate_dir: Optional[str] = None  # 'left'|'right' — track what the AI last rotated


@dataclass
class BoredomState:
    """Rolling-window state for the boredom detector + commit state machine."""
    recent_overrides: deque = field(default_factory=lambda: deque(maxlen=20))
    recent_front_distances: deque = field(default_factory=lambda: deque(maxlen=20))
    commit_state: Optional[str] = None       # None | 'rotate' | 'forward'
    commit_direction: Optional[str] = None   # 'left' | 'right'
    cooldown_frames: int = 0
    last_executed_commit_phase: Optional[str] = None  # 'rotate' | 'forward' | None
                                                       # set by _execute_commit_step
                                                       # so the caller can tag training data


# Keywords indicating the camera can't see properly
BLIND_KEYWORDS = [
    "very dark", "too dark", "completely dark", "blurry", "blur",
    "cannot see", "can't see", "difficult to discern",
    "impossible to assess", "too close", "blocked",
    "uniform gray", "no discernible", "close-up"
]


@dataclass
class ParsedResponse:
    """Parsed response from the vision model."""
    command: Optional[MotorCommand]
    observation: str = ""
    assessment: str = ""
    reasoning: str = ""
    location: str = ""


class CommandGenerator:
    """
    Generates motor commands from vision model responses.

    Handles prompt construction and response parsing.
    """

    # How many consecutive blind frames before we back up
    BLIND_THRESHOLD = 2
    # How long to back up (ms)
    BACKUP_DURATION_MS = 1500
    # Backup speed
    BACKUP_SPEED = 150
    # Stuck-escape thresholds: front sensor clearance that counts as "still blocked",
    # and number of consecutive no-progress cycles before forcing a rotate.
    STUCK_FRONT_CM = 30
    STUCK_TRIGGER = 2
    # Rotation-loop detection: after this many same-direction rotates while front
    # stays blocked, force the opposite rotation to break the circle.
    ROTATE_LOOP_TRIGGER = 2
    # Minimum front-sensor clearance difference (cm) to treat one side as clearly
    # "more open" than the other. Within this margin the sides count as
    # indistinguishable and the escape reflex falls back to alternating direction.
    FRONT_DIR_MARGIN_CM = 10

    def __init__(self):
        """Initialize command generator."""
        self.state = ControlState()
        self.boredom_state = BoredomState(
            recent_overrides=deque(maxlen=self.BOREDOM_WINDOW),
            recent_front_distances=deque(maxlen=self.BOREDOM_WINDOW),
        )
        logger.info("CommandGenerator initialized")

    # Safety limits enforced in code (not prompt-dependent)
    # What these speeds mean in meters per second is set in shared/drive_config.py.
    # The motor controller holds its speed on carpet and at low speeds, so there
    # is no carpet boost and no minimum.
    MAX_ROTATION_SPEED = 220
    MAX_FORWARD_SPEED = 235
    MAX_DURATION_MS = MAX_MOVE_MS  # the car ends every move here anyway

    # Boredom detector
    BOREDOM_WINDOW = 20                # ~1 min at ~3s/frame
    OVERRIDE_RATE_THRESHOLD = 0.5      # >=50% of window had any reflex override
    SENSOR_DELTA_THRESHOLD = 30        # total |FL+FR avg| change in cm over window
    BOREDOM_COOLDOWN_FRAMES = 10       # suppression after a commit completes
    BOREDOM_COMMIT_FORWARD_MS = 2000
    EMERGENCY_STOP_CM = STOP_DISTANCE_CM  # the car itself won't go forward closer than this

    def _is_rotation(self, command: MotorCommand) -> bool:
        """Check if a command is a rotation (opposite directions)."""
        return (command.left_dir != command.right_dir and
                command.left_dir != Direction.STOP and
                command.right_dir != Direction.STOP)

    def _sanitize_command(self, command: MotorCommand) -> MotorCommand:
        """Enforce speed and duration limits on AI-generated commands."""
        is_rotation = self._is_rotation(command)
        speed_cap = self.MAX_ROTATION_SPEED if is_rotation else self.MAX_FORWARD_SPEED
        left_speed = min(command.left_speed, speed_cap)
        right_speed = min(command.right_speed, speed_cap)
        duration_ms = min(command.duration_ms, self.MAX_DURATION_MS)

        if left_speed != command.left_speed or right_speed != command.right_speed:
            logger.debug(f"Speed adjusted: {command.left_speed},{command.right_speed} → {left_speed},{right_speed}")

        return MotorCommand(
            left_speed=left_speed,
            right_speed=right_speed,
            left_dir=command.left_dir,
            right_dir=command.right_dir,
            duration_ms=duration_ms,
        )

    def _is_blind_observation(self, observation: str) -> bool:
        """Check if observation indicates poor visibility."""
        obs_lower = observation.lower()
        return any(keyword in obs_lower for keyword in BLIND_KEYWORDS)

    def _get_backup_command(self) -> MotorCommand:
        """Get a command to back up when blind."""
        logger.warning(f"Blind for {self.state.blind_frames} frames - backing up!")
        return MotorCommand.backward(self.BACKUP_SPEED, self.BACKUP_DURATION_MS)

    def _car_would_refuse(self, left: int, right: int,
                          sensor_data: Optional[SensorData]) -> bool:
        """True if something is too close for the car to move this way (signed wheel directions)."""
        d = sensor_data.to_dict() if sensor_data else {}
        return any(d.get(key) is not None and d[key] < closest
                   for key, closest in watched(left, right).items())

    def _rotate_toward(self, direction: str,
                       sensor_data: Optional[SensorData] = None) -> MotorCommand:
        """Build an in-place ~90-degree rotation in the given direction. If something
        is too close for the car to turn, back up instead, so an escape can't get
        stuck asking for a turn the car keeps refusing."""
        if self._car_would_refuse(-1, 1, sensor_data) and not self._car_would_refuse(-1, -1, sensor_data):
            logger.warning("Too close to turn, so backing up first")
            return MotorCommand.backward(self.BACKUP_SPEED, self.BACKUP_DURATION_MS)
        quarter_turn = turn_ms(90, self.MAX_ROTATION_SPEED)
        if direction == 'left':
            return MotorCommand.rotate_left(self.MAX_ROTATION_SPEED, quarter_turn)
        return MotorCommand.rotate_right(self.MAX_ROTATION_SPEED, quarter_turn)

    def _get_turn_command(self, sensor_data: Optional[SensorData] = None) -> MotorCommand:
        """Turn after backing up, steering toward the more open FRONT side so we
        rotate AWAY from the wall/obstacle instead of into it. Falls back to
        alternating direction only when the front sensors can't tell the sides
        apart (e.g. both blind)."""
        direction = self._more_open_front_dir(sensor_data)
        if direction is None:
            # Sides indistinguishable — alternate so we don't keep turning into the same wall.
            direction = 'right' if self.state.last_escape_rotate_dir == 'left' else 'left'
        self.state.last_escape_rotate_dir = direction
        d = sensor_data.to_dict() if sensor_data else {}
        logger.warning(f"Turning to find new path: rotate {direction} "
                       f"(FL={d.get('fl')}cm FR={d.get('fr')}cm)")
        return self._rotate_toward(direction, sensor_data)

    def check_and_override_if_blind(self, parsed: ParsedResponse,
                                     sensor_data: Optional[SensorData] = None) -> ParsedResponse:
        """
        Check if we should override the command due to poor visibility.

        Reflex behavior:
        1. If blind for BLIND_THRESHOLD frames -> back up
        2. After backing up, if still blind -> turn to try new direction
        3. Reset counters when vision is restored
        """
        if self._is_blind_observation(parsed.observation):
            self.state.blind_frames += 1
            logger.info(f"Blind frame detected ({self.state.blind_frames} consecutive)")

            if self.state.just_backed_up:
                # We backed up but still blind - turn toward the open side to try a new direction
                parsed.command = self._get_turn_command(sensor_data)
                parsed.reasoning = f"REFLEX: Still blind after backup, turning to find new path"
                self.state.just_backed_up = False
                self.state.backup_count += 1
            elif self.state.blind_frames >= self.BLIND_THRESHOLD:
                # First response to blindness - back up
                parsed.command = self._get_backup_command()
                parsed.reasoning = f"REFLEX: Blind for {self.state.blind_frames} frames, backing up"
                self.state.just_backed_up = True
        else:
            # Vision restored - reset all reflex state
            if self.state.blind_frames > 0:
                logger.info("Vision restored, resetting reflex state")
            self.state.blind_frames = 0
            self.state.just_backed_up = False
            self.state.backup_count = 0

        return parsed

    def _front_blocked(self, sensor_data: SensorData) -> bool:
        """True if any front sensor reads below STUCK_FRONT_CM."""
        if sensor_data is None:
            return False
        d = sensor_data.to_dict()
        return any(v is not None and v < self.STUCK_FRONT_CM
                   for v in (d.get('fc'), d.get('fl'), d.get('fr')))

    def _more_open_front_dir(self, sensor_data: Optional[SensorData]) -> Optional[str]:
        """Direction to rotate toward the more open FRONT side (away from the
        obstacle). Each side counts the nearer of its front corner and side
        sensors. Returns 'left' if the left has clearly more clearance,
        'right' if the right does, or None when the two sides are within
        FRONT_DIR_MARGIN_CM of each other (or both unread) — in which case the
        caller should fall back to another heuristic."""
        d = sensor_data.to_dict() if sensor_data else {}
        fl = min((d[k] for k in ('fl', 'sl') if d.get(k) is not None), default=None)
        fr = min((d[k] for k in ('fr', 'sr') if d.get(k) is not None), default=None)
        if fl is None and fr is None:
            return None
        fl_v = fl if fl is not None else 999.0
        fr_v = fr if fr is not None else 999.0
        if abs(fl_v - fr_v) < self.FRONT_DIR_MARGIN_CM:
            return None
        return 'left' if fl_v > fr_v else 'right'

    def _pick_escape_dir(self, sensor_data: SensorData) -> str:
        """Pick the forced-rotate direction. Prefer turning toward the more open
        FRONT side (away from the obstacle we're wedged against); only when the
        front sides are indistinguishable fall back to rotating away from the
        closer REAR sensor so the rear doesn't swing into furniture."""
        front = self._more_open_front_dir(sensor_data)
        if front is not None:
            return front
        d = sensor_data.to_dict() if sensor_data else {}
        rl = d.get('rl') or 999
        rr = d.get('rr') or 999
        return 'right' if rl < rr else 'left'

    def _rotation_dir(self, cmd: MotorCommand) -> Optional[str]:
        """Return 'left'|'right' if cmd is a rotation, else None."""
        if cmd.left_dir == Direction.BACKWARD and cmd.right_dir == Direction.FORWARD:
            return 'left'
        if cmd.left_dir == Direction.FORWARD and cmd.right_dir == Direction.BACKWARD:
            return 'right'
        return None

    def check_and_override_if_stuck(self, parsed: ParsedResponse,
                                     sensor_data: SensorData) -> ParsedResponse:
        """
        Two-part escape reflex, both gated on front sensors still being blocked:

        1. **BWD/STOP fixation** — model keeps backing up or stopping while wedged.
           Force a rotate (alternating direction each trigger).
        2. **Rotation-loop** — model keeps rotating the same way without breaking free.
           Force the opposite rotation.

        Complements check_and_override_if_blind (which handles camera-can't-see cases).
        """
        if parsed.command is None or sensor_data is None:
            return parsed

        cmd = parsed.command
        is_bwd = (cmd.left_dir == Direction.BACKWARD
                  and cmd.right_dir == Direction.BACKWARD)
        is_stop = (cmd.left_dir == Direction.STOP
                   and cmd.right_dir == Direction.STOP)
        rot_dir = self._rotation_dir(cmd)
        front_blocked = self._front_blocked(sensor_data)
        d = sensor_data.to_dict()

        # Part 1: BWD/STOP fixation
        if (is_bwd or is_stop) and front_blocked:
            self.state.stuck_streak += 1
        else:
            self.state.stuck_streak = 0

        if self.state.stuck_streak >= self.STUCK_TRIGGER:
            # Steer toward the more open FRONT side so we rotate away from the wall.
            # Only when the sides are indistinguishable fall back to alternating
            # (to break a loop) or, on the first escape, to rear clearance.
            direction = self._more_open_front_dir(sensor_data)
            if direction is None:
                prev = self.state.last_escape_rotate_dir
                if prev is not None:
                    direction = 'left' if prev == 'right' else 'right'
                else:
                    direction = self._pick_escape_dir(sensor_data)
            parsed.command = self._rotate_toward(direction, sensor_data)
            parsed.reasoning = (f"REFLEX: stuck_streak={self.state.stuck_streak}, "
                                f"forcing rotate-{direction}")
            logger.warning(
                f"STUCK ESCAPE: rotate {direction} "
                f"(front FL={d.get('fl')}cm FR={d.get('fr')}cm, "
                f"rear RL={d.get('rl')}cm RR={d.get('rr')}cm)"
            )
            self.state.last_escape_rotate_dir = direction
            self.state.stuck_streak = 0
            self.state.rotate_streak = 0  # forced rotate also resets rotation streak
            self.state.last_rotate_dir = direction
            return parsed

        # Part 2: rotation-loop (same rotation repeated while still blocked)
        if rot_dir is not None and front_blocked:
            if rot_dir == self.state.last_rotate_dir:
                self.state.rotate_streak += 1
            else:
                self.state.rotate_streak = 0
            self.state.last_rotate_dir = rot_dir
        elif rot_dir is None:
            # Non-rotation command — reset rotation tracking
            self.state.rotate_streak = 0
            self.state.last_rotate_dir = None

        if self.state.rotate_streak >= self.ROTATE_LOOP_TRIGGER:
            # Break the circle by rotating the other way
            opposite = 'left' if rot_dir == 'right' else 'right'
            parsed.command = self._rotate_toward(opposite, sensor_data)
            parsed.reasoning = (f"REFLEX: rotate_streak={self.state.rotate_streak} "
                                f"same-direction, reversing to rotate-{opposite}")
            logger.warning(
                f"ROTATION-LOOP BREAK: {rot_dir}→{opposite} "
                f"(front FL={d.get('fl')}cm FR={d.get('fr')}cm, "
                f"rear RL={d.get('rl')}cm RR={d.get('rr')}cm)"
            )
            self.state.rotate_streak = 0
            self.state.last_rotate_dir = opposite
            self.state.last_escape_rotate_dir = opposite

        return parsed

    def _least_blocked_rear_dir(self, sensor_data: SensorData) -> str:
        """Pick rotation direction so the rear swings toward the more open side.

        Identical heuristic to _pick_escape_dir but stays robust if that
        method is later removed.
        """
        d = sensor_data.to_dict() if sensor_data else {}
        rl = d.get('rl') or 999
        rr = d.get('rr') or 999
        return 'right' if rl < rr else 'left'

    def _front_avg(self, sensor_data: SensorData) -> float:
        """Average of the three front sensors, treating None as 999 (no reading)."""
        if sensor_data is None:
            return 999.0
        d = sensor_data.to_dict()
        return sum(d[k] if d.get(k) is not None else 999 for k in ('fc', 'fl', 'fr')) / 3.0

    def check_and_override_if_bored(self, parsed: ParsedResponse,
                                     sensor_data: SensorData,
                                     override_applied_this_frame: bool) -> ParsedResponse:
        """Detect rut-running over a rolling window; force a 2-frame commit.

        Composite signal:
          - override_rate >= OVERRIDE_RATE_THRESHOLD (reflexes thrashing), OR
          - sensor_delta_sum < SENSOR_DELTA_THRESHOLD (car not moving).

        When in mid-commit (commit_state != None), advance the state machine
        and return the forced command for the current phase.
        """
        bs = self.boredom_state

        # Capture pre-append length: we only evaluate when a new frame is
        # added to an *already-full* window (sliding window semantics).
        window_was_full = (len(bs.recent_overrides) >= self.BOREDOM_WINDOW)

        # Update rolling buffers with the PREVIOUS frame's outcome.
        bs.recent_overrides.append(bool(override_applied_this_frame))
        bs.recent_front_distances.append(self._front_avg(sensor_data))

        # If we're mid-commit, advance the state machine and return forced cmd.
        if bs.commit_state is not None:
            return self._execute_commit_step(parsed, sensor_data)

        # Cooldown blocks re-trigger.
        if bs.cooldown_frames > 0:
            bs.cooldown_frames -= 1
            return parsed

        # Need a full window before evaluating signals.
        if not window_was_full:
            return parsed

        # Compute signals.
        override_rate = sum(bs.recent_overrides) / float(self.BOREDOM_WINDOW)
        d = list(bs.recent_front_distances)
        sensor_delta_sum = sum(abs(d[i] - d[i - 1]) for i in range(1, len(d)))

        bored = (override_rate >= self.OVERRIDE_RATE_THRESHOLD
                 or sensor_delta_sum < self.SENSOR_DELTA_THRESHOLD)

        if not bored:
            return parsed

        # Trigger: start the commit sequence.
        bs.commit_state = 'rotate'
        bs.commit_direction = self._least_blocked_rear_dir(sensor_data)
        bs.recent_overrides.clear()
        bs.recent_front_distances.clear()
        logger.warning(
            f"BOREDOM TRIGGERED: override_rate={override_rate:.2f} "
            f"sensor_delta={sensor_delta_sum:.0f}cm window={self.BOREDOM_WINDOW} "
            f"→ commit rotate-{bs.commit_direction}"
        )
        return self._execute_commit_step(parsed, sensor_data)

    def _execute_commit_step(self, parsed: ParsedResponse,
                              sensor_data: SensorData) -> ParsedResponse:
        """Advance the commit state machine and emit the forced command.

        rotate (frame N) → forward (frame N+1) → None + cooldown engaged

        Records which phase actually executed in
        `bs.last_executed_commit_phase` so server_control.py can tag the
        training-data record correctly. (Reading `commit_state` after the
        call is unreliable — it's already advanced.)
        """
        bs = self.boredom_state

        if bs.commit_state == 'rotate':
            direction = bs.commit_direction or 'left'
            parsed.command = self._rotate_toward(direction, sensor_data)
            parsed.reasoning = f"BOREDOM COMMIT 1/2: rotate-{direction} {self.MAX_ROTATION_SPEED}"
            logger.warning(parsed.reasoning)
            bs.commit_state = 'forward'
            bs.last_executed_commit_phase = 'rotate'
            return parsed

        if bs.commit_state == 'forward':
            parsed.command = MotorCommand.forward(self.MAX_FORWARD_SPEED,
                                                   self.BOREDOM_COMMIT_FORWARD_MS)
            parsed.reasoning = (f"BOREDOM COMMIT 2/2: forward {self.MAX_FORWARD_SPEED} "
                                f"{self.BOREDOM_COMMIT_FORWARD_MS}ms")
            logger.warning(parsed.reasoning)
            bs.commit_state = None
            bs.commit_direction = None
            bs.cooldown_frames = self.BOREDOM_COOLDOWN_FRAMES
            bs.last_executed_commit_phase = 'forward'
            return parsed

        # Unexpected state — clear and yield back to AI
        bs.commit_state = None
        bs.commit_direction = None
        bs.last_executed_commit_phase = None
        return parsed

    def _format_sensor_section(self, sensor_data: SensorData) -> str:
        """Format sensor data as a prompt section with proximity warnings."""
        distances = sensor_data.to_dict()
        has_any = any(v is not None for v in distances.values())
        if not has_any:
            return ""

        labels = {
            'fc': 'Front-Center',
            'fl': 'Front-Left',
            'fr': 'Front-Right',
            'rl': 'Rear-Left',
            'rr': 'Rear-Right',
            'sl': 'Left-Side',
            'sr': 'Right-Side',
        }

        lines = ["\nSENSOR DATA (ultrasonic distances):"]
        for key, label in labels.items():
            cm = distances.get(key)
            if cm is None:
                lines.append(f"  {label}: no reading")
            elif key in ('sl', 'sr'):  # a wall alongside is normal
                close = "  ** too close to turn **" if cm < TURN_STOP_DISTANCE_CM else ""
                lines.append(f"  {label}: {cm} cm{close}")
            elif cm < STOP_DISTANCE_CM:
                lines.append(f"  {label}: {cm} cm  *** STOP — OBSTACLE IMMINENT ***")
            elif cm < 35:
                lines.append(f"  {label}: {cm} cm  ** SLOW DOWN — obstacle close **")
            elif cm < 60:
                lines.append(f"  {label}: {cm} cm  (caution)")
            else:
                lines.append(f"  {label}: {cm} cm")
        lines.append("NOTE: Sensors detect obstacles the camera may miss (e.g. table legs, low furniture). "
                     "TURN or BACK UP when a front sensor reads under 25cm.")
        lines.append(f"The car refuses to drive toward anything closer than {STOP_DISTANCE_CM:.0f} cm, to turn "
                     f"with anything closer than {TURN_STOP_DISTANCE_CM:.0f} cm, or to move toward a sensor "
                     f"with no reading.")
        return '\n'.join(lines)

    def build_prompt(self, goal: str, include_examples: bool = True,
                     sensor_data: SensorData = None,
                     known_locations: List[str] = None) -> str:
        """
        Build a prompt for the vision model.

        Args:
            goal: High-level goal (e.g., "find the kitchen")
            include_examples: Whether to include example commands
            sensor_data: Optional ultrasonic sensor readings

        Returns:
            Formatted prompt string
        """
        prompt = f"""You are controlling a small robot car via camera vision. It has two driven wheels and turns in place.

CURRENT GOAL: {goal}

You must LOOK before you ACT. Follow the output format exactly.

OUTPUT FORMAT (REQUIRED - follow this order):
OBSERVATION: <describe what you see: floor type, obstacles, walls, openings, landmarks>
ASSESSMENT: <evaluate: is path clear? which direction leads toward goal? any hazards?>
LOCATION: <which room/area are you in from the KNOWN LOCATIONS list, or "unknown" if new>
COMMAND: <left_speed>,<right_speed>,<left_dir>,<right_dir>,<duration_ms>
REASONING: <brief explanation connecting your observation to your command choice>

MOTOR CONTROL:
- left_speed, right_speed: 0-255 (0=stop, 255=max)
- left_dir, right_dir: 0=backward, 1=forward, 2=stop
- duration_ms: milliseconds to run (at most {self.MAX_DURATION_MS}). The car then stops and sends you a new picture
"""

        if include_examples:
            quarter_turn = turn_ms(90, self.MAX_ROTATION_SPEED)
            cm_per_second = speed_to_counts(190) / COUNTS_PER_METER * 100
            prompt += f"""
EXAMPLE OUTPUT:
OBSERVATION: Hardwood floor ahead, clear path for about 2 meters, doorway visible on the left, wall on the right
ASSESSMENT: Path is clear straight ahead, doorway on left might lead to kitchen, no immediate obstacles
COMMAND: 190,190,1,1,2000
REASONING: Moving forward on hard floor to approach the doorway for a better view

COMMAND REFERENCE:
- Forward: 190,190,1,1,<duration>
- Backward: 190,190,0,0,<duration>
- Rotate left 90°: {self.MAX_ROTATION_SPEED},{self.MAX_ROTATION_SPEED},0,1,{quarter_turn}
- Rotate right 90°: {self.MAX_ROTATION_SPEED},{self.MAX_ROTATION_SPEED},1,0,{quarter_turn}
- Stop to look: 0,0,2,2,0
- Curve left: 150,200,1,1,<duration>
- Curve right: 200,150,1,1,<duration>

CALIBRATION:
- Left and right turns take the same time. Halve the duration to turn 45°
- Speed 190 covers about {cm_per_second:.0f} cm per second, on carpet and on tile
- Use 1000-2000ms duration for most moves
"""

        # Add sensor data if available
        if sensor_data:
            prompt += self._format_sensor_section(sensor_data)

        # Add map locations if available
        if known_locations:
            locs = ", ".join(known_locations)
            prompt += f"\nKNOWN LOCATIONS: {locs}"
            prompt += (
                "\nPick the best match from this list. If you're confident "
                "you're in a different area, propose a short one-word name "
                "(e.g. closet, garage). Say 'unknown' only if you genuinely "
                "cannot tell."
            )

        if self.state.last_command:
            prompt += f"\nPREVIOUS COMMAND: {self._command_to_string(self.state.last_command)}"
            if self.state.last_observation:
                prompt += f"\nPREVIOUS OBSERVATION: {self.state.last_observation}"
            if self.state.last_assessment:
                prompt += f"\nPREVIOUS ASSESSMENT: {self.state.last_assessment}"

        prompt += f"\n\nSTEPS TAKEN: {self.state.steps_taken}"

        prompt += "\n\nAnalyze the image. Describe what you see, assess the situation, then command."

        return prompt

    def parse_response(self, response: str) -> ParsedResponse:
        """
        Parse AI response to extract observation, assessment, command, and reasoning.

        Args:
            response: Raw text response from vision model

        Returns:
            ParsedResponse with all extracted fields
        """
        command = None
        observation = ""
        assessment = ""
        reasoning = ""

        # Extract observation
        obs_match = re.search(r'OBSERVATION:\s*(.+?)(?=\n(?:ASSESSMENT|COMMAND|REASONING):|$)', response, re.IGNORECASE | re.DOTALL)
        if obs_match:
            observation = obs_match.group(1).strip()

        # Extract assessment
        assess_match = re.search(r'ASSESSMENT:\s*(.+?)(?=\n(?:LOCATION|COMMAND|REASONING):|$)', response, re.IGNORECASE | re.DOTALL)
        if assess_match:
            assessment = assess_match.group(1).strip()

        # Extract location (take first word, ignore parenthetical notes)
        location = ""
        loc_match = re.search(r'LOCATION:\s*(\w+)', response, re.IGNORECASE)
        if loc_match:
            location = loc_match.group(1).strip().lower()

        # Extract command line - expects 5 values with duration_ms
        command_match = re.search(r'COMMAND:\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)', response)
        if command_match:
            try:
                left_speed = int(command_match.group(1))
                right_speed = int(command_match.group(2))
                left_dir = int(command_match.group(3))
                right_dir = int(command_match.group(4))
                duration_ms = int(command_match.group(5))

                # Clamp values to valid ranges
                left_speed = max(0, min(255, left_speed))
                right_speed = max(0, min(255, right_speed))
                left_dir = max(0, min(2, left_dir))
                right_dir = max(0, min(2, right_dir))
                duration_ms = max(0, min(65535, duration_ms))

                command = MotorCommand(
                    left_speed=left_speed,
                    right_speed=right_speed,
                    left_dir=Direction(left_dir),
                    right_dir=Direction(right_dir),
                    duration_ms=duration_ms
                )
                logger.debug(f"Parsed command: {command}")

            except Exception as e:
                logger.error(f"Error parsing command: {e}")

        # Extract reasoning
        reasoning_match = re.search(r'REASONING:\s*(.+?)(?:\n|$)', response, re.IGNORECASE)
        if reasoning_match:
            reasoning = reasoning_match.group(1).strip()

        # If no structured command found, try to extract any numbers as fallback
        if command is None:
            logger.warning("No COMMAND: format found, attempting fallback parsing")
            numbers = re.findall(r'\b(\d+)\b', response)
            if len(numbers) >= 5:
                try:
                    command = MotorCommand(
                        left_speed=max(0, min(255, int(numbers[0]))),
                        right_speed=max(0, min(255, int(numbers[1]))),
                        left_dir=Direction(max(0, min(2, int(numbers[2])))),
                        right_dir=Direction(max(0, min(2, int(numbers[3])))),
                        duration_ms=max(0, min(65535, int(numbers[4])))
                    )
                    logger.info(f"Fallback parsing succeeded: {command}")
                except Exception as e:
                    logger.error(f"Fallback parsing failed: {e}")

        return ParsedResponse(
            command=command,
            observation=observation,
            assessment=assessment,
            reasoning=reasoning,
            location=location
        )

    def update_state(self, parsed: ParsedResponse) -> None:
        """
        Update control state with latest parsed response.

        Args:
            parsed: ParsedResponse containing command and context
        """
        self.state.last_command = parsed.command
        self.state.last_observation = parsed.observation
        self.state.last_assessment = parsed.assessment
        self.state.last_reasoning = parsed.reasoning
        self.state.steps_taken += 1

    def set_goal(self, goal: str) -> None:
        """
        Set a new goal and reset state.

        Args:
            goal: New goal description
        """
        logger.info(f"New goal set: {goal}")
        self.state.current_goal = goal
        self.state.last_command = None
        self.state.last_observation = ""
        self.state.last_assessment = ""
        self.state.last_reasoning = ""
        self.state.steps_taken = 0
        self.state.obstacles_detected = 0
        self.state.blind_frames = 0
        self.state.just_backed_up = False
        self.state.backup_count = 0

    def get_safe_fallback_command(self) -> MotorCommand:
        """
        Get a safe fallback command when parsing fails.

        Returns:
            Safe stop command
        """
        logger.warning("Using safe fallback command (STOP)")
        return MotorCommand.stop()

    def _command_to_string(self, command: MotorCommand) -> str:
        """
        Convert MotorCommand to readable string.

        Args:
            command: MotorCommand to convert

        Returns:
            Human-readable string
        """
        return f"{command.left_speed},{command.right_speed},{command.left_dir.value},{command.right_dir.value},{command.duration_ms}"


class SimpleCommandParser:
    """
    Simple command parser for manual control and testing.

    Allows human-readable commands like "forward 200 2000", "rotate left 150 1250", etc.
    """

    @staticmethod
    def parse(command_str: str) -> Optional[MotorCommand]:
        """
        Parse a simple text command.

        Args:
            command_str: Command string (e.g., "forward 200 2000", "stop")
                        Format: <command> [speed] [duration_ms]

        Returns:
            MotorCommand or None if parsing fails
        """
        command_str = command_str.lower().strip()
        if re.match(r"(stop|s)\b", command_str):  # whatever follows it
            return MotorCommand.stop()
        try:
            command = SimpleCommandParser._parse_move(command_str)
            if command:
                command.validate()
            return command
        except ValueError:  # not a number, or out of range
            return None

    @staticmethod
    def _parse_move(command_str: str) -> Optional[MotorCommand]:
        # Handle direct numeric format: "200,200,1,1,2000"
        if ',' in command_str:
            parts = command_str.split(',')
            if len(parts) == 5:
                try:
                    return MotorCommand(
                        left_speed=int(parts[0].strip()),
                        right_speed=int(parts[1].strip()),
                        left_dir=Direction(int(parts[2].strip())),
                        right_dir=Direction(int(parts[3].strip())),
                        duration_ms=int(parts[4].strip())
                    )
                except Exception:
                    pass
            # Also support old 4-value format for backwards compatibility
            elif len(parts) == 4:
                try:
                    return MotorCommand(
                        left_speed=int(parts[0].strip()),
                        right_speed=int(parts[1].strip()),
                        left_dir=Direction(int(parts[2].strip())),
                        right_dir=Direction(int(parts[3].strip())),
                        duration_ms=0
                    )
                except Exception:
                    pass

        # Handle named commands
        parts = command_str.split()
        cmd = parts[0] if parts else ""
        speed = int(parts[1]) if len(parts) > 1 else 200
        duration_ms = int(parts[2]) if len(parts) > 2 else 0

        if cmd in ["forward", "f", "fwd"]:
            return MotorCommand.forward(speed, duration_ms)
        elif cmd in ["backward", "b", "back"]:
            return MotorCommand.backward(speed, duration_ms)
        elif cmd in ["left", "l", "rotate_left"]:
            return MotorCommand.rotate_left(speed, duration_ms)
        elif cmd in ["right", "r", "rotate_right"]:
            return MotorCommand.rotate_right(speed, duration_ms)

        return None
