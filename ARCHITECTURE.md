# System Architecture

This document provides a detailed overview of how the AI Car Control System works.

## Design Philosophy

The core idea is to test whether AI can control hardware directly with minimal overhead. The key principles are:

1. **AI does all the thinking** - Server handles all intelligence and decision-making
2. **Pi is a "dumb" proxy** - Minimal code, just hardware interfacing
3. **Vision first** - The AI drives by camera. Seven distance sensors keep the car from hitting what it misses
4. **Low-latency communication** - Target <200ms end-to-end
5. **Natural language goals** - Human gives high-level instructions

## System Components

### Server Side (AI Brain)

#### 1. Vision Model ([server/vision_model.py](server/vision_model.py))

**Purpose:** Wrapper for Qwen2-VL-7B vision-language model.

**Key Features:**
- Loads model with optimizations (bfloat16, flash attention)
- Processes camera frames + text prompts
- Maintains conversation history for context
- Returns text responses with reasoning

**Flow:**
```
JPEG bytes → PIL Image → Model input → Generate → Parse response
```

**Performance:**
- Model: ~7B parameters (quantized)
- VRAM: ~8-12GB
- Inference: 100-200ms per frame
- Context: 128k tokens (can remember long history)

#### 2. Command Generator ([server/command_generator.py](server/command_generator.py))

**Purpose:** Converts AI responses to motor commands.

**Responsibilities:**
1. **Prompt Engineering** - Constructs prompts with:
   - Current goal
   - Camera image
   - Previous actions and reasoning
   - Output format specification
   - Example commands

2. **Response Parsing** - Extracts:
   - Motor command (4 numbers and a duration)
   - Reasoning text
   - Falls back to safe stop on parse failure

3. **State Tracking** - Maintains:
   - Current goal
   - Command history
   - Step counter
   - Previous reasoning

**Example Interaction:**
```
Prompt: "Goal: Move forward. [Camera image]. What should the car do?"
AI Response: "COMMAND: 200,200,1,1,1000\nREASONING: Path ahead is clear, moving forward"
Parsed: MotorCommand(left=200, right=200, left_dir=FORWARD, right_dir=FORWARD, duration_ms=1000)
```

#### 3. Network Server ([server/network_server.py](server/network_server.py))

**Purpose:** TCP server that accepts connections from cars.

**Architecture:**
```
NetworkServer
  ├── Accept thread (handles new connections)
  └── CarConnection (per car)
        ├── Receive thread (frames from car)
        ├── Frame queue (buffered)
        └── Send method (commands to car)
```

**Features:**
- Always hands over the newest picture
- Turns away a car running another version of the program
- Automatic reconnection handling
- Thread-safe command sending
- Connection health monitoring

#### 4. Server Control ([server/server_control.py](server/server_control.py))

**Purpose:** Main orchestration loop.

**Two Modes:**

**Manual Mode:**
```
Keyboard input → Parse → Send to car
```

**AI Mode:**
```
Wait for frame → Process with AI → Parse response → Send command → Repeat
```

**Control Flow (AI Mode):**
```python
while running:
    1. Wait for car connection
    2. Get frame from car
    3. Build prompt with goal + frame
    4. Process with vision model
    5. Parse AI response → MotorCommand
    6. Send command to car, with the number of the picture it answers
    7. Update state
```

### Raspberry Pi Side (Hardware Proxy)

#### 1. Camera Streamer ([pi/camera_streamer.py](pi/camera_streamer.py))

**Purpose:** Capture and encode camera frames.

**Hardware:** Pi Camera Module 3 (12MP, 120° FOV)

**Process:**
```
Camera → RGB array → PIL Image → JPEG encode → bytes
```

**Settings:**
- Resolution: 640x480 (configurable)
- Quality: 80% JPEG compression
- FPS: 10 (configurable)

**Simulation Mode:** Generates test patterns when camera unavailable.

#### 2. Motor Controller ([pi/motor_controller.py](pi/motor_controller.py))

**Purpose:** Drives the two motors through a RoboClaw over USB.

- One thread does all the talking to the RoboClaw. Other code asks it to move or stop, and those calls return at once.
- It repeats the drive message 20 times a second, and asks the sensor rules before each one.
- It compares the encoder counts with what was asked, and checks the RoboClaw's status.
- Every move ends within 2 seconds.
- An e-stop, lost USB or a motor fault locks the car until the program is restarted.

**Simulation Mode:** Uses the simulated RoboClaw in `software/roboclaw/`, running in real time.

#### 3. Network Client ([pi/network_client.py](pi/network_client.py))

**Purpose:** TCP client connecting to server.

**Responsibilities:**
1. Connect to server (with retry logic)
2. Send frames with protocol encoding
3. Receive commands with timeout
4. Handle disconnections gracefully

**Protocol Implementation:**
See [Communication Protocol](#communication-protocol).

#### 4. Car Hardware ([pi/car_hardware.py](pi/car_hardware.py))

**Purpose:** Main orchestration on Pi side.

**Control Loop:**
```python
setup() → sensors, camera, then motors
while running:
    1. Check connection (reconnect if needed)
    2. Send a numbered picture with the seven distances
    3. Wait for the answer to that picture, or for a manual command
    4. Make the move, stop, and let the car settle
```

If a motor fault locks the car, it leaves the server and waits to be restarted.

**Test Modes:**
- `--test-camera`: Verify camera capture
- `--test-motors`: Run each direction, wheels off the floor
- `--test-sensors`: Show every distance sensor once
- `--simulate`: Run without hardware

### Shared Components

#### Protocol ([shared/protocol.py](shared/protocol.py))

**MotorCommand:**
```python
@dataclass
class MotorCommand:
    left_speed: int      # 0-255
    right_speed: int     # 0-255
    left_dir: Direction  # FORWARD/BACKWARD/STOP
    right_dir: Direction # FORWARD/BACKWARD/STOP
    duration_ms: int     # the car ends every move at 2000
    frame_id: int        # the picture this answers, or 0 for a manual command
```

Speed 255 is 0.25 m/s. See `shared/drive_config.py`.

**Helper Methods:**
- `forward(speed)` - Both motors forward
- `backward(speed)` - Both motors backward
- `rotate_left(speed)` - Left back, right forward
- `rotate_right(speed)` - Left forward, right back
- `stop()` - All motors stop

**Binary Format:**
```
Bytes 0-1: 'C', version 2
Byte 2:    left_speed (0-255)
Byte 3:    right_speed (0-255)
Byte 4:    left_dir (0/1/2)
Byte 5:    right_dir (0/1/2)
Bytes 6-7: duration_ms (big-endian)
Bytes 8-9: frame_id (big-endian)
```

## Data Flow

### Forward Path (Vision → Command)

```
1. Pi captures frame
   ↓ (JPEG encode)
2. Pi sends frame over TCP
   ↓ (network)
3. Server receives frame
   ↓ (queue)
4. Server builds prompt
   ↓ (text + image)
5. AI processes with Qwen2-VL
   ↓ (inference ~150ms)
6. AI generates text response
   ↓ (parse)
7. Extract MotorCommand
   ↓ (10 bytes)
8. Send command over TCP
   ↓ (network)
9. Pi receives command
   ↓ (USB)
10. Motors execute
```

**Total Latency:** ~200-300ms
- Capture: 10ms
- Network (up): 20ms
- AI inference: 150ms
- Network (down): 10ms
- RoboClaw: a few ms

### Backward Path (Error/Status)

Currently minimal - connection status is implicit through TCP. Future could add:
- Battery level
- Error codes

## Communication Protocol

### Frame Protocol

`FrameProtocol` in `shared/protocol.py` does the packing.

| Bytes | Content |
|---|---|
| 4 | Size of everything after this, big-endian |
| 2 | `S`, version 2 |
| 14 | Seven distances in mm, in the order fc, fl, fr, rl, rr, sl, sr. 0 means the sensor isn't answering, 4000 means nothing in range |
| 2 | Picture number, 1 to 65535 |
| 2 | Spare |
| rest | JPEG |

### Command Protocol

Ten bytes, listed under [Protocol](#protocol-sharedprotocolpy). Both messages start with a version, so a car and a
server from different versions refuse each other instead of misreading a command.

## AI Prompt Engineering

### Prompt Structure

```
You are controlling a small robot car via camera vision. It has two driven wheels and turns in place.

CURRENT GOAL: {goal}

You can see through the camera. Analyze the image and decide what motor action to take next.

MOTOR CONTROL:
[Explanation of motor values]

OUTPUT FORMAT (REQUIRED):
COMMAND: <left_speed>,<right_speed>,<left_dir>,<right_dir>,<duration_ms>
REASONING: <brief explanation>

EXAMPLES:
[Example commands with descriptions]

PREVIOUS COMMAND: {last_command}
PREVIOUS REASONING: {last_reasoning}
STEPS TAKEN: {steps}

Analyze the image and provide your decision in the required format.
```

### Design Rationale

1. **Structured Output** - Forces consistent format for parsing
2. **Examples** - Helps AI understand motor patterns
3. **Context** - Previous actions help with continuity
4. **Reasoning** - Provides debugging insight
5. **Distance sensors** - Show what the camera misses

### Future Improvements

- Add obstacle detection hints
- Include spatial memory
- Multi-step planning
- Failure recovery strategies

## Safety Mechanisms

### Server Side
- Emergency stop on parse failure
- Timeout on AI inference
- Connection monitoring
- Graceful shutdown (SIGINT/SIGTERM)

### Pi Side
- Every move ends within 2 seconds, and the RoboClaw stops by itself after 1 second of silence
- Connection loss detection (stops motors)
- Emergency stop button, wired to the RoboClaw
- Won't move toward something close, or toward a sensor that isn't answering
- Stays locked after an e-stop, lost USB or a motor fault until the program is restarted
- Speed limit of 0.25 m/s
- Graceful GPIO cleanup

### Protocol Level
- Max frame size limit (10MB)
- Connection timeouts
- Automatic reconnection
- Frame queue bounds

## Performance Optimization

### Current Optimizations

**AI Model:**
- bfloat16 precision (faster than fp32)
- Flash attention 2 (memory efficient)
- Auto device mapping (multi-GPU if available)

**Network:**
- JPEG compression (quality=80)
- Frame queue (drop old frames)
- Non-blocking receives
- TCP keep-alive

**Pi:**
- Dedicated threads for the motors and the distance sensors
- Low-resolution frames (640x480)

### Future Optimizations

- Model quantization (INT8)
- Predictive control (anticipate delays)
- Frame downsampling (320x240)
- H.264 video stream (vs JPEG)
- Edge inference on Pi (local emergency stop decisions)

## Testing Strategy

### Unit Tests
- Protocol encoding/decoding
- Command parsing
- Configuration validation

### Integration Tests
- Simulated car client
- Manual control mode
- Component isolation

### Hardware Tests
- Camera capture
- Motor movement
- GPIO functionality
- End-to-end latency

## Extension Points

### Easy Additions
1. Multiple goals in sequence
2. Goal completion detection
3. Battery monitoring
4. LED status indicators
5. Save debug frames

### Medium Complexity
1. Obstacle avoidance logic
2. Memory across sessions
3. Multi-car coordination
4. Custom motor patterns
5. Replay system

### Advanced
1. SLAM (mapping)
2. Reinforcement learning
3. Sim-to-real training
4. Bare-metal Pi OS
5. Custom hardware acceleration

## Configuration Files

### Server Config ([server/config.py](server/config.py))
- Network settings (host, port)
- Model settings (name, device)
- Vision settings (FPS, resolution)
- Control settings (timeouts, safety)
- Logging options

### Pi Config ([pi/config.py](pi/config.py))
- Server connection (host, port)
- Camera settings (resolution, quality)
- GPIO pin mapping
- PWM frequency
- Safety timeouts

Both configs use dataclasses for type safety and easy modification.

## Development Workflow

### Local Development (No Hardware)
```
1. Run protocol tests
2. Start server in manual mode
3. Run simulated car
4. Test keyboard control
5. Iterate on prompts/parsing
```

### Pi Development
```
1. Test camera in isolation
2. Test motors in isolation
3. Test network connection
4. Integrate components
5. Full system test
```

### AI Development
```
1. Test model loading
2. Test inference with sample images
3. Refine prompts
4. Test parsing robustness
5. Optimize latency
```

## Troubleshooting

See [GETTING_STARTED.md](docs/GETTING_STARTED.md) for detailed troubleshooting steps.

## Future Architecture Changes

Potential evolution:

1. **Phase 1 (Current):** Server AI + Pi proxy
2. **Phase 2:** Add local safety AI on Pi
3. **Phase 3:** Hybrid inference (split model)
4. **Phase 4:** Custom hardware accelerator
5. **Phase 5:** Bare-metal "AI OS"

The goal is to progressively remove traditional OS abstractions while maintaining safety and functionality.
