"""A simulated RoboClaw with two motors, for testing without hardware.

Stands in for a serial port. Models the parts that matter for safety: wiring
mistakes, the serial timeout, a latching e-stop, and runaway in speed mode when
an encoder counts the wrong way.
"""
import struct


def crc16(data):
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc


class Clock:
    def __init__(self):
        self.now, self.listeners = 0.0, []

    def time(self):
        return self.now

    def sleep(self, seconds):
        end = self.now + seconds
        while self.now < end - 1e-9:
            step = min(0.01, end - self.now)
            self.now += step
            for listener in self.listeners:
                listener(step)


class FakePort:
    def __init__(self, clock, new_firmware=True):
        self.clock, self.new = clock, new_firmware
        clock.listeners.append(self._tick)
        self.rx = b""
        # wiring, per motor: +1 correct, -1 swapped, 0 not connected
        self.motor_wires, self.encoder_wires = [1, 1], [1, 1]
        self.encoders_crossed = False
        self.top_speed = [10700.0, 10500.0]
        self.speed_error = 0.0
        # state
        self.count, self.mode, self.target = [100.0, 4294967200.0], ["duty", "duty"], [0.0, 0.0]
        self.last_rx = 0.0
        self.estop_latched, self.estop_press_at = False, None
        self.volts, self.amps, self.temp, self.extra_status = 124, [20, 25], 251, 0
        self.fastest = 0.0
        self.saved = None
        self.corrupt_next, self.dead = 0, False
        self.unplugged = False
        self.latched_flags = 0        # shown by one status reading, then gone
        self.flags_when_moving = 0
        self.false_overcurrent = [False, False]  # the board cuts the power on a bad reading, so no movement
        self.refuses_commands_when_latched = False
        # settings
        self.stop_ignored_above = None  # counts/s; above this a sudden stop trips the braking limit
        self.limit_rounding = 0      # real boards can read a current limit back 0.01A low
        self.s = dict(timeout=0, vmin=60, vmax=340, offset=0, pins=[0, 0, 0, 0, 0], pwm_mode=[0, 0],
                      imax=[1500, 1500], iregen=[1499, 1499], config=0x8000,
                      pid=[[65536, 32768, 16384, 44000], [65536, 32768, 16384, 44000]])

    # physics
    def wheel_speed(self, m):
        """Real wheel speed in counts/s. Positive rolls the car forward."""
        if self.estop_latched or self.false_overcurrent[m]:
            return 0.0
        if self.mode[m] == "duty":
            return self.target[m] / 32767 * self.top_speed[m] * self.motor_wires[m]
        if self.target[m] == 0:
            return 0.0
        loop = self.motor_wires[m] * self.encoder_wires[m]
        if loop > 0:
            return self.target[m] * (1 - self.speed_error) * self.encoder_wires[m]
        sign = 1 if self.target[m] > 0 else -1
        return sign * self.top_speed[m] * (self.motor_wires[m] or 0)

    def _tick(self, dt):
        if self.estop_press_at is not None and self.clock.now >= self.estop_press_at:
            if self.s["pins"][0] in (0xC1, 0):  # firmware 4.3 and newer; 0x81 does nothing
                self.estop_latched = True
        t = self.s["timeout"] / 10
        if t and self.clock.now - self.last_rx > t:
            self.target = [0.0, 0.0]
        for m in (0, 1):
            v = self.wheel_speed(m)
            self.fastest = max(self.fastest, abs(v))
            e = 1 - m if self.encoders_crossed else m
            self.count[e] = (self.count[e] + v * self.encoder_wires[m] * dt) % 2 ** 32

    def turn_by_hand(self, m, counts):
        e = 1 - m if self.encoders_crossed else m
        self.count[e] = (self.count[e] + counts * self.encoder_wires[m]) % 2 ** 32

    # serial port interface
    def reset_input_buffer(self):
        if self.unplugged:
            import termios
            raise termios.error(6, "Device not configured")  # what the Mac really does
        self.rx = b""

    def read(self, n):
        out, self.rx = self.rx[:n], self.rx[n:]
        return out

    def close(self):
        pass

    def write(self, packet):
        if self.dead:
            return
        self.last_rx = self.clock.now
        cmd, body = packet[1], packet[2:]
        reply = self._read_reply(cmd)
        if reply is not None and not body:
            reply = reply + struct.pack(">H", crc16(packet + reply))
            if self.corrupt_next:
                self.corrupt_next -= 1
                reply = bytes([reply[0] ^ 1]) + reply[1:]
            self.rx = reply
            return
        if crc16(packet[:-2]) != struct.unpack(">H", packet[-2:])[0]:
            return
        if self.estop_latched and self.refuses_commands_when_latched and cmd in (34, 37):
            return
        if self._apply(cmd, body[:-2]):
            self.rx = b"\xff"

    def _read_reply(self, cmd):
        s, p = self.s, struct.pack
        if cmd == 21:
            return b"USB Roboclaw 2x7a v4.3.6\n\0"
        if cmd == 24:
            return p(">H", self.volts)
        if cmd == 15:
            return p(">B", s["timeout"])
        if cmd == 149:
            return bytes(s["pwm_mode"])
        if cmd == 48:
            return p(">hh", *(int(t) if m == "duty" else 0 for t, m in zip(self.target, self.mode)))
        if cmd == 49:
            return p(">hh", *self.amps)
        if cmd in (55, 56):
            return p(">4I", *s["pid"][cmd - 55])
        if cmd == 59:
            return p(">HHB", s["vmin"], s["vmax"], s["offset"]) if self.new else p(">HH", s["vmin"], s["vmax"])
        if cmd == 75:
            return bytes(s["pins"] if self.new else s["pins"][:3])
        if cmd == 78:
            return p(">II", *(int(c) % 2 ** 32 for c in self.count))
        if cmd == 82:
            return p(">H", self.temp)
        if cmd == 90:
            status = self.extra_status | self.latched_flags | (1 if self.estop_latched else 0)
            self.latched_flags = 0
            if any(self.target):
                status |= self.flags_when_moving
            for m in (0, 1):
                if self.false_overcurrent[m] and self.target[m]:
                    status |= 0x10000 << m
            return p(">I", status) if self.new else p(">H", status & 0xFFFF)
        if cmd == 99:
            return p(">H", s["config"])
        if cmd in (135, 136):
            return p(">II", s["imax"][cmd - 135], s["iregen"][cmd - 135])
        return None

    def _apply(self, cmd, d):
        s, u = self.s, struct.unpack
        if cmd == 14:
            s["timeout"] = d[0]
        elif cmd in (28, 29):
            D, P, I, q = u(">4I", d)
            s["pid"][cmd - 28] = [P, I, D, q]
        elif cmd in (32, 33):
            self.mode[cmd - 32], self.target[cmd - 32] = "duty", u(">h", d)[0]
        elif cmd == 34:
            self.mode = ["duty"] * 2
            for m, new in enumerate(u(">hh", d)):
                # Real board, January 1, 2027: with the braking limit at 0 it accepts
                # a stop but keeps the power on.
                big_drop = abs(self.target[m]) - abs(new) > 0.2 * 32767
                tripped = self.stop_ignored_above and big_drop and abs(self.wheel_speed(m)) > self.stop_ignored_above
                if not tripped and (s["iregen"][m] or abs(new) >= abs(self.target[m])):
                    self.target[m] = new
        elif cmd == 37:
            self.mode, self.target = ["speed"] * 2, list(u(">ii", d))
        elif cmd == 57:
            if len(d) != (5 if self.new else 4):
                return False
            s["vmin"], s["vmax"] = u(">HH", d[:4])
        elif cmd == 74:
            if len(d) != (5 if self.new else 3):
                return False
            s["pins"][:len(d)] = list(d)
        elif cmd == 94:
            if d != b"\xe2\x2e\xab\x7a":
                return False
            import copy
            self.saved = copy.deepcopy(s)
        elif cmd == 98:
            s["config"] = u(">H", d)[0]
        elif cmd in (133, 134):
            limit, regen = u(">II", d)
            s["imax"][cmd - 133] = limit - self.limit_rounding
            s["iregen"][cmd - 133] = regen and regen - self.limit_rounding
        else:
            return False
        return True
