"""Small RoboClaw driver: packet serial over USB. Needs only a serial port object.

Formats come from the RoboClaw user manual and Basicmicro's own Python library.
A few replies grew by a byte or two in newer firmware, so reads accept either
layout and use the checksum to tell which one arrived.
"""
import struct

try:
    from termios import error as TermiosError  # raised when USB is unplugged; not an OSError
except ImportError:
    TermiosError = OSError

ESTOP_LATCHING = 0xC1  # firmware 4.3 and newer. Older manuals say 0x81, which does nothing here
JUST_STARTED = 0x20000000  # set until the first status reading after power-on
LOST_USB = (OSError, TermiosError)
FAULTS = {
    0x0001: "E-stop is on",
    0x0002: "too hot",
    0x0004: "too hot (sensor 2)",
    0x0008: "battery voltage too high",
    0x0010: "logic voltage too high",
    0x0020: "logic voltage too low",
    0x0040: "left motor driver fault",
    0x0080: "right motor driver fault",
    0x0100: "left speed error",
    0x0200: "right speed error",
    0x0400: "left position error",
    0x0800: "right position error",
}
WARNINGS = {
    # The manual calls these two errors. On this board ordinary starts and stops set them,
    # from false current readings at low power, and the motors carry on.
    0x001000: "left current error",
    0x002000: "right current error",
    0x010000: "left motor over its current limit",
    0x020000: "right motor over its current limit",
    0x040000: "battery voltage high",
    0x080000: "battery voltage low",
    0x100000: "getting hot",
    0x200000: "getting hot (sensor 2)",
    0x04000000: "left position warning",
    0x08000000: "right position warning",
    0x40000000: "left motor over its braking limit",
    0x80000000: "right motor over its braking limit",
}


class CommError(Exception):
    """The RoboClaw didn't answer, or its answer was damaged."""


def crc16(data):
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc


class RoboClaw:
    """Motor 0 is M1 (left), motor 1 is M2 (right)."""

    def __init__(self, port, address=0x80, retries=3):
        self.port, self.address, self.retries = port, address, retries

    # plumbing
    def _query(self, cmd, *layouts):
        head = bytes([self.address, cmd])
        layouts = sorted((">" + f for f in layouts), key=struct.calcsize)
        for _ in range(self.retries):
            try:
                self.port.reset_input_buffer()
                self.port.write(head)
                got = b""
                for layout in layouts:
                    want = struct.calcsize(layout) + 2
                    got += self.port.read(want - len(got))
                    if len(got) < want:
                        break
                    if crc16(head + got[:-2]) == int.from_bytes(got[-2:], "big"):
                        return struct.unpack(layout, got[:-2])
            except LOST_USB as e:
                raise CommError(f"USB connection lost: {e}") from e
        raise CommError(f"no good reply to command {cmd}")

    def _command(self, cmd, layout="", *values):
        packet = bytes([self.address, cmd]) + struct.pack(">" + layout, *values)
        packet += crc16(packet).to_bytes(2, "big")
        for _ in range(self.retries):
            try:
                self.port.reset_input_buffer()
                self.port.write(packet)
                if self.port.read(1) == b"\xff":
                    return
            except LOST_USB as e:
                raise CommError(f"USB connection lost: {e}") from e
        raise CommError(f"command {cmd} was not accepted")

    # readings
    def version(self):
        head = bytes([self.address, 21])
        for _ in range(self.retries):
            try:
                self.port.reset_input_buffer()
                self.port.write(head)
                text = b""
                while len(text) < 48 and not text.endswith(b"\0"):
                    byte = self.port.read(1)
                    if not byte:
                        break
                    text += byte
                if text and crc16(head + text) == int.from_bytes(self.port.read(2), "big"):
                    return text.decode("ascii", "replace").strip("\0\r\n ")
            except LOST_USB as e:
                raise CommError(f"USB connection lost: {e}") from e
        raise CommError("the RoboClaw isn't answering")

    def volts(self):
        return self._query(24, "H")[0] / 10

    def amps(self):
        return tuple(a / 100 for a in self._query(49, "hh"))

    def celsius(self):
        return self._query(82, "H")[0] / 10

    def status(self):
        return self._query(90, "H", "I")[0]

    def counts(self):
        return self._query(78, "II")

    # settings
    def serial_timeout(self):
        return self._query(15, "B")[0] / 10

    def set_serial_timeout(self, seconds):
        self._command(14, "B", round(seconds * 10))

    def voltage_limits(self):
        return tuple(v / 10 for v in self._query(59, "HH", "HHB")[:2])

    def set_min_voltage(self, volts):
        low, high, *offset = self._query(59, "HH", "HHB")
        self._command(57, "HH" + "B" * len(offset), round(volts * 10), high, *offset)

    def pin_modes(self):
        return self._query(75, "3B", "5B")

    def set_s3_mode(self, mode):
        modes = self.pin_modes()
        self._command(74, f"{len(modes)}B", mode, *modes[1:])

    def current_limit(self, motor):
        """(driving, braking) in amps."""
        return tuple(a / 100 for a in self._query(135 + motor, "II"))

    def set_current_limit(self, motor, amps, braking):
        """Never set braking to 0: the board then can't slow a motor, so it ignores stop."""
        if braking <= 0:
            raise ValueError("the braking limit must be above 0")
        self._command(133 + motor, "II", round(amps * 100), round(braking * 100))

    def power(self):
        """Power being applied to each motor right now, -1.0 to 1.0."""
        return tuple(p / 32767 for p in self._query(48, "hh"))

    def speed_tuning(self, motor):
        """(P, I, D, full speed in counts/s). P, I and D are the raw values, 65536 = 1.0."""
        return self._query(55 + motor, "4I")

    def set_speed_tuning(self, motor, p, i, d, full_speed):
        self._command(28 + motor, "4I", d, p, i, full_speed)

    def config(self):
        return self._query(99, "H")[0]

    def set_config(self, value):
        self._command(98, "H", value)

    def save(self):
        """Keep the current settings through a power cycle."""
        self._command(94, "I", 0xE22EAB7A)

    # motion
    def drive_power(self, left, right):
        """Open loop. -1.0 to 1.0. Ignores the encoders."""
        self._command(34, "hh", *(round(max(-1, min(1, v)) * 32767) for v in (left, right)))

    def drive_speed(self, left, right):
        """Closed loop, counts per second. Only safe once encoder direction is proven."""
        self._command(37, "ii", round(left), round(right))
