#!/usr/bin/env python3
"""
Main server control loop for AI Car Control System.

This is the main entry point for the server side. It:
1. Loads the vision model
2. Starts the network server
3. Receives camera frames
4. Generates motor commands using AI
5. Sends commands back to the car
"""

import sys
import time
import signal
from typing import Optional
import argparse

from server.vision_model import VisionModel
from server.network_server import NetworkServer
from server.command_generator import CommandGenerator, SimpleCommandParser, is_valid_location_name
from server.map_manager import MapManager
from server.training_logger import TrainingLogger
from server.config import config
from shared.drive_config import MAX_MOVE_MS
from shared.protocol import NOT_AN_ANSWER, MotorCommand, Direction
from shared.utils import setup_logging


logger = setup_logging(__name__)

GOTO_OFF = "Go to is turned off for now. It replays recorded moves without looking where it's going."


class ServerController:
    """
    Main server controller that orchestrates all components.
    """

    def __init__(self, manual_mode: bool = False, boredom_enabled: bool = False,
                 model_name: Optional[str] = None, no_history: bool = False):
        """
        Initialize server controller.

        Args:
            manual_mode: If True, accept keyboard commands instead of AI
            boredom_enabled: If True, run the boredom detector in AI mode
        """
        self.manual_mode = manual_mode
        self.boredom_enabled = boredom_enabled
        self.no_history = no_history
        self.last_frame_had_override = False
        self.vision_model = None if manual_mode else VisionModel(model_name=model_name)
        self.network_server = NetworkServer(config.host, config.port)
        self.command_generator = CommandGenerator()
        self.running = False

        self.map_manager = None
        if not manual_mode and config.enable_mapping:
            self.map_manager = MapManager(config.map_file)

        self.training_logger = None if manual_mode else TrainingLogger()

        logger.info(f"ServerController initialized "
                    f"(manual_mode={manual_mode}, boredom_enabled={boredom_enabled})")

    def start(self) -> None:
        """Start the server and all components."""
        logger.info("Starting server...")

        # Load vision model if not in manual mode
        if not self.manual_mode:
            logger.info("Loading vision model (this may take a minute)...")
            self.vision_model.load()

        if self.map_manager:
            self.map_manager.load()
            logger.info(f"Map loaded: {len(self.map_manager.nodes)} nodes, "
                        f"{len(self.map_manager.edges)} edges")

        # Start network server
        self.network_server.start()

        self.running = True
        logger.info("Server started successfully")

    def stop(self) -> None:
        """Stop the server and cleanup."""
        logger.info("Stopping server...")
        self.running = False

        if self.map_manager:
            self.map_manager.save()
            logger.info("Map saved")

        if self.training_logger:
            self.training_logger.close()

        # Stop network server
        self.network_server.stop()

        # Unload model
        if self.vision_model:
            self.vision_model.unload()

        logger.info("Server stopped")

    def run_ai_control(self, goal: str) -> None:
        """
        Run AI-controlled mode.

        Args:
            goal: High-level goal for the AI (e.g., "explore forward")
        """
        if self.manual_mode:
            logger.error("Cannot run AI control in manual mode")
            return

        logger.info(f"Starting AI control with goal: '{goal}'")
        self.command_generator.set_goal(goal)

        frame_count = 0
        start_time = time.time()
        current_location = ""
        pending_breadcrumb = []
        discovering_room = False

        try:
            while self.running:
                # Get active connection
                conn = self.network_server.get_active_connection()
                if not conn:
                    logger.debug("Waiting for car connection...")
                    time.sleep(1.0)
                    continue

                # Get frame from car (now returns tuple with sensor data)
                result = conn.get_frame(timeout=0.5)
                if not result:
                    continue

                sensor_data, frame_data = result
                answered = False  # the car waits for exactly one answer to each picture
                frame_count += 1
                logger.info(f"Processing frame {frame_count} ({len(frame_data)} bytes)")

                # Log sensor readings if present
                distances = sensor_data.to_dict()
                if any(v is not None for v in distances.values()):
                    logger.debug(f"Sensors: {distances}")

                # Build prompt with sensor data and known locations
                known_locs = self.map_manager.get_known_locations() if self.map_manager else None
                prompt = self.command_generator.build_prompt(
                    goal, sensor_data=sensor_data,
                    known_locations=known_locs
                )

                # Process frame with AI
                try:
                    infer_start = time.time()
                    if self.no_history:
                        # Single-frame perception — no prior exchanges in context
                        response = self.vision_model.process_frame(frame_data, prompt)
                    else:
                        response = self.vision_model.process_with_history(
                            frame_data,
                            prompt,
                            max_history=3  # Keep last 3 exchanges for context
                        )
                    latency_ms = int((time.time() - infer_start) * 1000)
                    logger.info(f"AI Response: {response[:300]}...")  # Log first 300 chars

                    # Parse response to get structured output
                    parsed = self.command_generator.parse_response(response)

                    if parsed.command is None:
                        logger.warning("Failed to parse command, using fallback")
                        parsed.command = self.command_generator.get_safe_fallback_command()
                        parsed.reasoning = "Parse failed - emergency stop"

                    # Snapshot the raw model command for training-data provenance
                    command_before_overrides = parsed.command
                    overrides_applied = []

                    # ---- New override chain ----

                    # 0. Boredom always runs first so its rolling buffer updates
                    # even when emergency_stop is firing repeatedly. (Emergency
                    # stops are the most common kind of rut; the detector needs
                    # to observe them to break out.) Boredom may emit a commit
                    # command, which can still be vetoed by emergency below.
                    if self.boredom_enabled:
                        self.command_generator.boredom_state.last_executed_commit_phase = None
                        parsed = self.command_generator.check_and_override_if_bored(
                            parsed, sensor_data, self.last_frame_had_override
                        )
                        phase = self.command_generator.boredom_state.last_executed_commit_phase
                        if phase is not None:
                            # 'rotate' or 'forward' — set by _execute_commit_step
                            overrides_applied.append(f"boredom_commit_{phase}")

                    # 1. Emergency-stop watchdog — vetoes FORWARD motion only.
                    # Backward and rotate pass through so the car can back away
                    # or turn out of a tight spot.
                    d = sensor_data.to_dict() if sensor_data else {}
                    fc = d.get('fc') if d.get('fc') is not None else 999
                    fl = d.get('fl') if d.get('fl') is not None else 999
                    fr = d.get('fr') if d.get('fr') is not None else 999
                    front_close = min(fc, fl, fr) < CommandGenerator.EMERGENCY_STOP_CM
                    cmd_is_forward = (
                        parsed.command is not None
                        and parsed.command.left_dir == Direction.FORWARD
                        and parsed.command.right_dir == Direction.FORWARD
                    )
                    if front_close and cmd_is_forward:
                        parsed.command = MotorCommand.stop()
                        parsed.reasoning = (
                            f"EMERGENCY: front <{CommandGenerator.EMERGENCY_STOP_CM}cm "
                            f"blocks forward (fc={fc} fl={fl} fr={fr})"
                        )
                        overrides_applied.append("emergency_stop")
                        # Abort any in-progress commit so we don't immediately
                        # try forward again next frame
                        bs = self.command_generator.boredom_state
                        if bs.commit_state is not None:
                            logger.warning(
                                f"BOREDOM ABORTED: emergency stop fc={fc}cm fl={fl}cm fr={fr}cm"
                            )
                            bs.commit_state = None
                            bs.commit_direction = None
                            bs.cooldown_frames = CommandGenerator.BOREDOM_COOLDOWN_FRAMES

                    # 2 & 3. Blind / stuck reflexes — unless boredom already
                    # overrode. They also see emergency stops. The car comes to
                    # rest inside the emergency distance, so a model that keeps
                    # driving at a wall would otherwise sit there forever.
                    boredom_fired = any(t.startswith("boredom_commit_")
                                         for t in overrides_applied)
                    if not boredom_fired:
                        before_blind = parsed.command
                        parsed = self.command_generator.check_and_override_if_blind(parsed, sensor_data)
                        if parsed.command is not before_blind:
                            overrides_applied.append("blind_reflex")

                        before_stuck = parsed.command
                        parsed = self.command_generator.check_and_override_if_stuck(parsed, sensor_data)
                        if parsed.command is not before_stuck:
                            overrides_applied.append("stuck_escape")

                    # 4. Sanitize (caps speed/duration).
                    # Now the canonical sanitize point — removed from
                    # parse_response in Step 3 to avoid double application.
                    if parsed.command:
                        before_sanitize = parsed.command
                        parsed.command = self.command_generator._sanitize_command(parsed.command)
                        if parsed.command != before_sanitize:
                            overrides_applied.append("sanitize")

                    # Track for next frame's boredom calculation. Sanitize is
                    # mechanical limit enforcement, not a behavioral override —
                    # if we counted it, every speed-cap event would inflate
                    # override_rate and the detector would self-trigger.
                    # Boredom commits also don't count (they ARE the response,
                    # not a signal of one).
                    self.last_frame_had_override = any(
                        t in ("blind_reflex", "stuck_escape")
                        for t in overrides_applied
                    )

                    # Persist training record (fire-and-forget, never blocks control loop)
                    if self.training_logger:
                        try:
                            self.training_logger.log_frame(
                                frame_bytes=frame_data,
                                sensor_data=sensor_data,
                                prompt=prompt,
                                raw_response=response,
                                model_name=self.vision_model.model_name,
                                latency_ms=latency_ms,
                                parsed_command_before_overrides=command_before_overrides,
                                final_command=parsed.command,
                                observation=parsed.observation,
                                assessment=parsed.assessment,
                                reasoning=parsed.reasoning,
                                location=parsed.location,
                                overrides_applied=overrides_applied,
                                goal=goal,
                                steps_taken=self.command_generator.state.steps_taken,
                            )
                        except Exception as e:
                            logger.warning(f"Training log failed (non-fatal): {e}")

                    # Log the structured response
                    if parsed.observation:
                        logger.info(f"Observation: {parsed.observation[:100]}")
                    if parsed.assessment:
                        logger.info(f"Assessment: {parsed.assessment[:100]}")
                    logger.info(f"Command: {parsed.command}")
                    logger.info(f"Reasoning: {parsed.reasoning}")

                    # Map integration
                    if self.map_manager and parsed.location:
                        # Reject malformed names — fall back to 'unknown'
                        if (parsed.location != "unknown"
                                and not is_valid_location_name(parsed.location)):
                            logger.warning(
                                f"Invalid location name '{parsed.location}' "
                                f"— treating as unknown"
                            )
                            parsed.location = "unknown"

                        if parsed.location == "unknown" and not discovering_room:
                            discovering_room = True
                            logger.info("Unknown location — will ask for room details")
                        elif parsed.location != "unknown":
                            discovering_room = False
                            if parsed.location != current_location:
                                # Transition detected
                                if current_location and pending_breadcrumb:
                                    self.map_manager.add_edge(
                                        current_location, parsed.location,
                                        pending_breadcrumb)
                                    logger.info(f"Map edge: {current_location} → {parsed.location}")
                                # Detect floor type from observation
                                obs_lower = (parsed.observation or "").lower()
                                if any(kw in obs_lower for kw in ["carpet", "rug"]):
                                    floor = "carpet"
                                elif any(kw in obs_lower for kw in ["tile", "laminate", "wood"]):
                                    floor = "tile"
                                else:
                                    floor = "unknown"
                                self.map_manager.add_node(
                                    parsed.location,
                                    parsed.location.replace("_", " ").title(),
                                    floor_type=floor)
                                current_location = parsed.location
                                pending_breadcrumb = []
                                logger.info(f"Location: {current_location}")

                    # Send command to car
                    answered = conn.send_command(parsed.command, sensor_data.frame_id)
                    if answered:
                        self.command_generator.update_state(parsed)
                        # Record breadcrumb for map traversal
                        if self.map_manager and parsed.command:
                            pending_breadcrumb.append({
                                "left_speed": parsed.command.left_speed,
                                "right_speed": parsed.command.right_speed,
                                "left_dir": parsed.command.left_dir.value,
                                "right_dir": parsed.command.right_dir.value,
                                "duration_ms": parsed.command.duration_ms,
                            })
                    else:
                        logger.error("Failed to send command")

                except Exception as e:
                    logger.error(f"Error processing frame: {e}")
                    # Send stop command on error
                    if config.emergency_stop_on_error and not answered:
                        conn.send_command(MotorCommand.stop(), sensor_data.frame_id)

                # Rate limiting
                elapsed = time.time() - start_time
                expected_frames = elapsed * config.target_fps
                if frame_count > expected_frames:
                    sleep_time = (frame_count - expected_frames) / config.target_fps
                    time.sleep(sleep_time)

        except KeyboardInterrupt:
            logger.info("AI control interrupted by user")
        finally:
            # Send final stop command
            conn = self.network_server.get_active_connection()
            if conn:
                conn.send_command(MotorCommand.stop(), NOT_AN_ANSWER)
                logger.info("Sent final stop command")

    def run_manual_control(self) -> None:
        """
        Run manual keyboard control mode.

        Accepts commands from stdin and sends them to the car.
        """
        logger.info("Starting manual control mode")
        logger.info("Commands: forward [speed] [ms], backward ..., left ..., right ..., stop")
        logger.info("Or use numeric format: left_speed,right_speed,left_dir,right_dir,ms")
        logger.info(f"A new command replaces the current move. Every move ends after {MAX_MOVE_MS} ms at most")
        logger.info("Commands typed while no car is connected are ignored. Press Ctrl+C to exit")

        try:
            while self.running:
                # Always read what is typed, even with no car. A line left waiting
                # in the terminal would drive the car as soon as it connects.
                try:
                    print("\n> ", end='', flush=True)
                    command_str = input()

                    # Parse command
                    command = SimpleCommandParser.parse(command_str)
                    if command is None:
                        print("Invalid command. Try: forward 200, stop, left 150, etc.")
                        continue

                    conn = self.network_server.get_active_connection()
                    if not conn or not conn.ready:
                        print("No car is connected, so that was ignored")
                        continue

                    # Send command
                    if conn.send_command(command, NOT_AN_ANSWER):
                        print(f"Sent: {command}")
                    else:
                        print("Failed to send command")

                except EOFError:
                    break

        except KeyboardInterrupt:
            logger.info("Manual control interrupted by user")
        finally:
            # Send final stop command
            conn = self.network_server.get_active_connection()
            if conn:
                conn.send_command(MotorCommand.stop(), NOT_AN_ANSWER)
                logger.info("Sent final stop command")

    def run_goto(self, target: str) -> None:
        """Navigate to a named location using the map."""
        if not config.enable_goto:
            raise RuntimeError(GOTO_OFF)
        if not self.map_manager:
            logger.error("Mapping not enabled")
            return

        logger.info(f"Navigating to: {target}")

        # First, need to know where we are — run one AI frame
        # to get current location, then plan path
        path = None
        current = None
        conn = None

        try:
            while self.running:
                conn = self.network_server.get_active_connection()
                if not conn:
                    time.sleep(1.0)
                    continue

                result = conn.get_frame(timeout=0.5)
                if not result:
                    continue

                sensor_data, frame_data = result
                known_locs = self.map_manager.get_known_locations()
                prompt = self.command_generator.build_prompt(
                    f"Identify your current location",
                    sensor_data=sensor_data,
                    known_locations=known_locs)

                response = self.vision_model.process_frame(frame_data, prompt)
                # Only parsed.location is consumed below; parsed.command is
                # discarded (sanitize lives in run_ai_control's override chain).
                parsed = self.command_generator.parse_response(response)

                if not parsed.location or parsed.location == "unknown":
                    logger.warning("Cannot determine current location, retrying...")
                    continue

                current = parsed.location
                logger.info(f"Current location: {current}")

                path = self.map_manager.get_path(current, target)
                if path is None:
                    logger.error(f"No route from {current} to {target}")
                    return

                logger.info(f"Route: {' → '.join(e.from_id for e in path)} → {target}")
                break

            # Execute breadcrumb trail for each edge
            if path is not None:
                for edge in path:
                    logger.info(f"Traversing: {edge.from_id} → {edge.to_id}")
                    for cmd_dict in edge.breadcrumb:
                        command = MotorCommand(
                            left_speed=cmd_dict["left_speed"],
                            right_speed=cmd_dict["right_speed"],
                            left_dir=Direction(cmd_dict["left_dir"]),
                            right_dir=Direction(cmd_dict["right_dir"]),
                            duration_ms=cmd_dict["duration_ms"],
                        )
                        conn = self.network_server.get_active_connection()
                        if conn:
                            conn.send_command(command, NOT_AN_ANSWER)
                        if command.duration_ms > 0:
                            time.sleep(command.duration_ms / 1000.0 + 0.2)

                    logger.info(f"Arrived at: {edge.to_id}")

                logger.info(f"Navigation complete — arrived at {target}")

        except KeyboardInterrupt:
            logger.info("Navigation interrupted")
        finally:
            conn = self.network_server.get_active_connection()
            if conn:
                conn.send_command(MotorCommand.stop(), NOT_AN_ANSWER)


    def run_review_map(self) -> None:
        """Interactive map curation: rename, delete, or keep each node.

        No network, no AI, no Pi connection. Operates purely on the
        local map_data.json file.

        Note: only nodes that exist in map_data.json appear here. Seed
        names from config.SEED_LOCATIONS that the car never identified
        won't show up (they only enter the map when the AI promotes
        them via a LOCATION: response).
        """
        if not self.map_manager:
            logger.error("Mapping not enabled")
            return

        self.map_manager.load()
        if not self.map_manager.nodes:
            print("Map is empty — nothing to review.")
            return

        print(f"\n{len(self.map_manager.nodes)} node(s), "
              f"{len(self.map_manager.edges)} edge(s)\n")

        for node_id in list(self.map_manager.nodes.keys()):
            node = self.map_manager.nodes[node_id]
            print(f"--- {node_id} ---")
            print(f"  label:        {node.label}")
            print(f"  visit_count:  {node.visit_count}")
            print(f"  floor_type:   {node.floor_type}")
            print(f"  last_visited: {node.last_visited}")
            print(f"  landmarks:    {node.landmarks}")
            neighbors = self.map_manager.get_neighbors(node_id)
            print(f"  neighbors:    {neighbors}")

            while True:
                choice = input("(k)eep / (r)ename / (d)elete: ").strip().lower()
                if choice in ("k", "keep", ""):
                    break
                if choice in ("r", "rename"):
                    new_id = input("  new name: ").strip().lower()
                    if not is_valid_location_name(new_id):
                        print(f"  '{new_id}' is not a valid name. Try again.")
                        continue
                    if new_id in self.map_manager.nodes:
                        print(f"  '{new_id}' already exists. Try again.")
                        continue
                    self.map_manager.rename_node(node_id, new_id)
                    print(f"  renamed → {new_id}")
                    break
                if choice in ("d", "delete"):
                    confirm = input(f"  delete '{node_id}'? (y/N): ").strip().lower()
                    if confirm == "y":
                        self.map_manager.delete_node(node_id)
                        print(f"  deleted {node_id}")
                    break
                print("  Choose k, r, or d.")
            print()

        self.map_manager.save()
        print(f"Saved: {len(self.map_manager.nodes)} node(s), "
              f"{len(self.map_manager.edges)} edge(s)")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="AI Car Control Server",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )

    parser.add_argument(
        '--manual',
        action='store_true',
        help='Run in manual control mode (keyboard input)'
    )

    parser.add_argument(
        '--goal',
        type=str,
        default='Explore the environment and avoid obstacles',
        help='Goal for AI control mode (default: explore)'
    )

    parser.add_argument(
        '--port',
        type=int,
        default=config.port,
        help=f'Server port (default: {config.port})'
    )

    parser.add_argument(
        '--host',
        type=str,
        default=config.host,
        help=f'Server host (default: {config.host})'
    )

    parser.add_argument(
        '--goto',
        type=str,
        default=None,
        help='Navigate to a named location on the map (turned off for now)'
    )

    parser.add_argument(
        '--home',
        action='store_true',
        help='Navigate back to starting location (turned off for now)'
    )

    parser.add_argument(
        '--review-map',
        action='store_true',
        help='Interactive map review: rename, delete, or keep each node'
    )

    parser.add_argument(
        '--boredom-detector',
        action='store_true',
        help='Enable boredom-detector reflex (off by default; use for explore drives)'
    )

    parser.add_argument(
        '--model',
        type=str,
        default=config.model_name,
        help=f'Vision model to drive with, by llama-swap name (default: {config.model_name})'
    )

    parser.add_argument(
        '--no-history',
        action='store_true',
        help='Send each frame with no conversation history (single-frame perception)'
    )

    args = parser.parse_args()
    if (args.goto or args.home) and not config.enable_goto:
        parser.error(GOTO_OFF)

    # Update config
    config.port = args.port
    config.host = args.host

    # Create controller (skip model load for --review-map)
    if args.review_map:
        controller = ServerController(manual_mode=True)
        # Force-enable map_manager even though manual_mode is True
        controller.map_manager = MapManager(config.map_file)
    else:
        controller = ServerController(
            manual_mode=args.manual,
            boredom_enabled=args.boredom_detector,
            model_name=args.model,
            no_history=args.no_history,
        )

    # Ctrl-C and SIGTERM end the control loop, which sends the car a final stop
    def signal_handler(sig, frame):
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, signal.SIG_IGN)  # once is enough; let the final stop go out
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        # --review-map is a pure file op — skip network/model startup
        if args.review_map:
            controller.run_review_map()
            return

        # Start server
        controller.start()

        # Run appropriate mode
        if args.goto:
            controller.run_goto(args.goto)
        elif args.home:
            controller.run_goto("office")
        elif args.manual:
            controller.run_manual_control()
        else:
            controller.run_ai_control(args.goal)

    except KeyboardInterrupt:
        pass
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        sys.exit(1)
    finally:
        controller.stop()


if __name__ == "__main__":
    main()
