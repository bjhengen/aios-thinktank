"""
Network client for Raspberry Pi.

Handles TCP connection to server, sending camera frames and receiving commands.
"""

import socket
import time
from typing import Optional, Callable

from shared.protocol import (
    FrameProtocol, MotorCommand, SensorData, COMMAND_SIZE
)
from shared.utils import give_up_on_silence, setup_logging
from pi.config import config


logger = setup_logging(__name__)


class NetworkClient:
    """
    TCP client that connects to the server.

    Sends camera frames and receives motor commands.
    """

    def __init__(self, host: str = None, port: int = None):
        """
        Initialize network client.

        Args:
            host: Server hostname/IP (default: from config)
            port: Server port (default: from config)
        """
        self.host = host or config.server_host
        self.port = port or config.server_port
        self.socket = None
        self.connected = False
        self._received = bytearray()  # bytes of a command that hasn't fully arrived

        logger.info(f"NetworkClient initialized for {self.host}:{self.port}")

    def connect(self) -> bool:
        """
        Connect to the server.

        Returns:
            True if connected successfully
        """
        try:
            logger.info(f"Connecting to server at {self.host}:{self.port}...")

            self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.socket.settimeout(config.connection_timeout)
            self.socket.connect((self.host, self.port))
            give_up_on_silence(self.socket)

            self._received.clear()
            self.connected = True
            logger.info("Connected to server successfully")
            return True

        except Exception as e:
            logger.error(f"Failed to connect: {e}")
            self.connected = False
            if self.socket:
                try:
                    self.socket.close()
                except Exception:
                    pass
                self.socket = None
            return False

    def disconnect(self) -> None:
        """Disconnect from server."""
        logger.info("Disconnecting from server")
        self.connected = False

        if self.socket:
            try:
                self.socket.close()
            except Exception:
                pass
            self.socket = None

    def send_frame(self, jpeg_data: bytes,
                   sensor_data: SensorData = None) -> bool:
        """
        Send a camera frame to the server, optionally with sensor data.

        Args:
            jpeg_data: JPEG-encoded image data
            sensor_data: Optional ultrasonic sensor readings

        Returns:
            True if sent successfully
        """
        if not self.connected or not self.socket:
            logger.error("Not connected to server")
            return False

        try:
            if sensor_data:
                frame_packet = FrameProtocol.encode_frame_with_sensors(
                    jpeg_data, sensor_data
                )
            else:
                frame_packet = FrameProtocol.encode_frame(jpeg_data)

            self.socket.settimeout(config.send_timeout)
            self.socket.sendall(frame_packet)

            logger.debug(f"Sent frame: {len(jpeg_data)} bytes"
                         f"{' +sensors' if sensor_data else ''}")
            return True

        except Exception as e:
            logger.error(f"Error sending frame: {e}")
            self.connected = False
            return False

    def receive_command(self, timeout: float = 0.1) -> Optional[MotorCommand]:
        """
        Receive a motor command from the server.

        Args:
            timeout: Timeout in seconds (None = blocking)

        Returns:
            MotorCommand if received, None otherwise
        """
        if not self.connected or not self.socket:
            return None

        try:
            self.socket.settimeout(timeout)
            while len(self._received) < COMMAND_SIZE:
                chunk = self.socket.recv(COMMAND_SIZE - len(self._received))
                if not chunk:
                    logger.warning("Server closed connection")
                    self.connected = False
                    return None
                self._received.extend(chunk)

            # Parse command
            data = bytes(self._received)
            self._received.clear()
            command = MotorCommand.from_bytes(data)
            logger.debug(f"Received command: {command}")
            return command

        except socket.timeout:
            # This is normal - no command available, or only part of one so far
            return None
        except Exception as e:
            logger.error(f"Error receiving command: {e}")
            self.connected = False
            return None

    def is_connected(self) -> bool:
        """
        Check if connected to server.

        Returns:
            True if connected
        """
        return self.connected

    def reconnect_loop(self, keep_trying: Callable[[], bool] = lambda: True) -> None:
        """
        Keep trying to connect until it works or keep_trying() returns False.

        Checks keep_trying() often, so Ctrl-C doesn't have to wait out the delay.
        """
        while not self.connected and keep_trying():
            if self.connect():
                return
            logger.info(f"Retrying in {config.reconnect_delay}s...")
            retry_at = time.monotonic() + config.reconnect_delay
            while time.monotonic() < retry_at and keep_trying():
                time.sleep(0.05)
