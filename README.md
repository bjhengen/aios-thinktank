# AI-Native Hardware Control - Robot Car

An experimental project testing whether AI can directly control hardware with minimal OS overhead. A vision-language model (Qwen3-VL-8B) running on a server directly controls a robot car via WiFi, with the Raspberry Pi acting as a minimal hardware proxy.

## Architecture

```
┌─────────────────────────────────────┐
│  Server (RTX 5090 + Ryzen 9 7900)  │
│  • Qwen3-VL-8B (128k context)      │
│  • Vision processing                │
│  • Decision making                  │
│  • Motor command generation         │
└──────────────┬──────────────────────┘
               │ WiFi
┌──────────────▼──────────────────────┐
│   Raspberry Pi 4 2GB (Car)         │
│   • Minimal Python runtime          │
│   • Camera streaming                │
│   • Command execution               │
│   • RoboClaw over USB               │
└──────────────┬──────────────────────┘
               │
       ┌───────┴───────┐
       │               │
   Camera        2 motors, 7 distance sensors
```

## Quick Start

### Server Setup (Linux with GPU)

1. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Configure server:**
   Edit [server/config.py](server/config.py) to set your model and network settings.

3. **Run in manual mode (keyboard control) for testing:**
   ```bash
   python -m server.server_control --manual
   ```

4. **Run in AI mode:**
   ```bash
   python -m server.server_control --goal "Explore forward and avoid obstacles"
   ```

### Raspberry Pi Setup

1. **Install Raspberry Pi OS Lite (64-bit)**

2. **Install dependencies:**
   ```bash
   sudo apt-get update
   sudo apt-get install -y python3-picamera2 python3-rpi.gpio python3-opencv python3-pip
   pip3 install -r requirements-pi.txt
   ```

3. **Configure Pi:**
   Edit [pi/config.py](pi/config.py) to set your server's IP address:
   ```python
   server_host: str = "192.168.1.100"  # Your server's IP
   ```

4. **Test hardware:**
   ```bash
   # Test motors (wheels off the floor!)
   python3 -m pi.car_hardware --test-motors

   # Guided check of the distance sensors
   python3 -m pi.ultrasonic_sensors --check

   # Test camera
   python3 -m pi.car_hardware --test-camera
   ```

5. **Run car client:**
   ```bash
   python3 -m pi.car_hardware
   ```

### Testing Without Hardware

Simulate a car client on your development machine:

```bash
# In terminal 1: Start server in manual mode
python -m server.server_control --manual

# In terminal 2: Run the car program with simulated motors, sensors and camera
python -m pi.car_hardware --simulate --server localhost
```

## Project Structure

```
robotcar/
├── server/              # Server-side (AI brain)
│   ├── server_control.py      # Main server entry point
│   ├── vision_model.py         # Qwen3-VL-8B wrapper
│   ├── command_generator.py    # AI → motor commands
│   ├── network_server.py       # TCP server
│   └── config.py               # Server configuration
│
├── pi/                  # Raspberry Pi (hardware proxy)
│   ├── car_hardware.py         # Main Pi entry point
│   ├── camera_streamer.py      # Camera capture
│   ├── motor_controller.py     # Motor control through the RoboClaw
│   ├── ultrasonic_sensors.py   # Seven distance sensors
│   ├── network_client.py       # TCP client
│   └── config.py               # Pi configuration
│
├── shared/              # Shared code
│   ├── protocol.py             # Communication protocol
│   ├── drive_config.py         # Speed limit, stop distances, wheel sizes
│   ├── obstacles.py            # Which sensors matter for which motion
│   └── utils.py                # Utilities
│
├── software/roboclaw/   # RoboClaw driver, bench tests and simulator
│
└── tests/               # Run with: python -m pytest
```

## Hardware

### Components

- **Server:** Linux PC with NVIDIA RTX 5090, Ryzen 9 7900
- **Controller:** Raspberry Pi 4 Model B (2GB RAM)
- **Camera:** Raspberry Pi Camera Module 3 Wide (12MP, 120° FOV)
- **Motors:** 2x CQRobot 50:1 gearmotors with encoders, 90 mm wheels, a ball caster at each end
- **Motor Controller:** Pololu RoboClaw 2x7A over USB
- **Distance Sensors:** 7x HC-SR04
- **Power:** USB-C power bank (Pi), 3S 18650 pack (motors)

The first version of the car had four mecanum wheels and L298N drivers. Its code is tagged `old-car`.

### GPIO Pin Mapping

See the [wiring guide](docs/WIRING.md). Before driving, go through the [first-drive checklist](docs/FIRST_DRIVE.md).

## Communication Protocol

### Camera Frames (Pi → Server)

```
[4 bytes: frame_size (uint32, big-endian)]
[20 bytes: version, seven distances in mm (uint16), picture number (uint16), 2 spare]
[JPEG data]
```

frame_size covers everything after it. A distance of 0 means the sensor isn't answering, and 4000 means nothing in range.

### Motor Commands (Server → Pi)

```
[2 bytes: version]
[1 byte: left_speed (0-255, where 255 is 0.25 m/s)]
[1 byte: right_speed (0-255)]
[1 byte: left_direction (0=backward, 1=forward, 2=stop)]
[1 byte: right_direction (0=backward, 1=forward, 2=stop)]
[2 bytes: duration in ms (the car ends every move at 2000)]
[2 bytes: the picture this answers, or 0 for a manual command]
```

## AI Control

The AI receives camera frames and natural language goals, then generates motor commands based on visual understanding:

**Prompt Structure:**
```
Goal: [Natural language goal]
Camera Image: [Vision input]
Previous Action: [Last command + reasoning]

→ Output: COMMAND: left_speed,right_speed,left_dir,right_dir
         REASONING: [Brief explanation]
```

**Example Goals:**
- "Explore forward and avoid obstacles"
- "Find the kitchen"
- "Navigate to the charging station"

## Development Workflow

### Phase 1: Basic Testing (Current)

1. **Test protocol:** `python tests/test_protocol.py`
2. **Simulate car:** `python -m pi.car_hardware --simulate --server localhost`
3. **Manual control:** Test server → simulated car with keyboard

### Phase 2: Hardware Integration

1. Wire up motors and camera on Raspberry Pi
2. Test motors: `python3 -m pi.car_hardware --test-motors`
3. Test camera: `python3 -m pi.car_hardware --test-camera`
4. Connect Pi to server

### Phase 3: AI Control

1. Load vision model on server
2. Test simple goals: "move forward", "turn left"
3. Test complex goals: "explore and avoid obstacles"

### Phase 4: Optimization

1. Reduce latency (<200ms target)
2. Improve prompt engineering
3. Add obstacle detection

## Configuration

### Server Configuration

Edit [server/config.py](server/config.py):

```python
# Network
host = "0.0.0.0"
port = 5555

# Model
model_name = "Qwen/Qwen2-VL-7B-Instruct"
max_context_length = 128000

# Vision
target_fps = 10
frame_width = 640
frame_height = 480
```

### Pi Configuration

Edit [pi/config.py](pi/config.py):

```python
# Server connection
server_host = "192.168.1.100"  # Your server's IP
server_port = 5555

# Camera
camera_width = 640
camera_height = 480
camera_fps = 10
jpeg_quality = 80

# GPIO pins (see file for full mapping)
```

## Troubleshooting

### Server Issues

**Model won't load:**
- Check CUDA/GPU availability: `python -c "import torch; print(torch.cuda.is_available())"`
- Verify model name in config.py
- Check available VRAM

**Connection refused:**
- Check firewall settings
- Verify port is not in use: `netstat -an | grep 5555`

### Pi Issues

**Camera not working:**
- Enable camera: `sudo raspi-config` → Interface Options → Camera
- Check connection: `libcamera-hello`

**Motors not responding:**
- Read the last `CAR LOCKED` or `Blocked` line. The [first-drive checklist](docs/FIRST_DRIVE.md) says what each means
- Check the car's power switch. The RoboClaw takes no power from USB
- Run the [bench script](software/roboclaw/README.md)

**Can't connect to server:**
- Verify server IP in [pi/config.py](pi/config.py)
- Check network connectivity: `ping <server-ip>`
- Ensure server is running and listening

## Safety Notes

⚠️ **Important Safety Reminders:**

- Always have an emergency stop button/method ready
- Test motors at low speeds initially
- Ensure adequate space for car movement
- The motors stop if the connection is lost, and the RoboClaw stops them itself after a second of silence
- After an e-stop, lost USB or a motor fault, the car stays locked until you restart its program
- Keep the e-stop button in reach. `Ctrl+C` on the server or the Pi also stops the car

## License

This is an experimental project. Use at your own risk.

## Next Steps

- [ ] Test basic hardware connectivity
- [ ] Optimize AI inference latency
- [ ] Implement obstacle detection
- [ ] Add memory/learning across sessions
