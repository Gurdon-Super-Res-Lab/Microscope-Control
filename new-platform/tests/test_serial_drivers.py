"""Drivers against fakes that answer exactly as the real devices did on 12 Dec 2026.

The answers to move commands are NOT from the rig yet (no moves were made)."""
import pytest

from microscope_core.devices.interfaces import DeviceError
from microscope_core.drivers import driver_class


class FakePort:
    """Minimal serial port: ``reply(command_bytes) -> bytes``."""

    def __init__(self, reply):
        self.reply, self.buf, self.sent, self.closed = reply, b"", [], False

    @property
    def in_waiting(self):
        return len(self.buf)

    def reset_input_buffer(self):
        self.buf = b""

    def write(self, data):
        self.sent.append(data)
        self.buf += self.reply(data)

    def read(self, n=1):
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def close(self):
        self.closed = True


def make(driver, reply, **kw):
    port = FakePort(reply)
    return driver_class(driver, simulate=False)("dev", opener=lambda: port, **kw), port


class Wheel:
    pos = 4

    def __call__(self, cmd):
        c = cmd.decode().strip()
        if c.startswith("pos="):
            self.pos = int(c[4:])
            return cmd + b"> "
        ans = {"pos?": str(self.pos), "pcount?": "6"}.get(c)
        return cmd + (ans.encode() + b"\r> " if ans else b"Command error CMD_NOT_DEFINED\n\r> ")


def test_filter_wheel():
    w, port = make("thorlabs.fw102c", Wheel(), num_positions=6)
    w.connect()
    assert w.get_position() == 4
    assert w.set_position(2) == 2 and b"pos=2\r" in port.sent
    with pytest.raises(DeviceError):
        w.set_position(7)
    with pytest.raises(DeviceError, match="refused"):
        w._ask("*idn?")


def test_filter_wheel_refuses_wrong_position_count():
    w, port = make("thorlabs.fw102c", Wheel(), num_positions=12)
    with pytest.raises(DeviceError, match="6 positions"):
        w.connect()
    assert port.closed


class Slider9:
    def __init__(self, busy=0, stuck=False):
        self.raw, self.busy, self.stuck = 0, busy, stuck

    def __call__(self, cmd):
        c = cmd.decode()
        if c == "0in":
            return b"0IN091090002420180601005D00000000\r\n"
        if c == "0gs":
            self.busy = max(0, self.busy - 1)
            return b"0GS09\r\n" if self.busy else b"0GS00\r\n"
        if c.startswith("0ma"):
            if self.stuck:
                return b"0GS02\r\n"
            self.raw = int(c[3:], 16) // 32 * 31
            if self.busy:
                return b"0GS09\r\n"
        return b"0PO%08X\r\n" % self.raw


@pytest.mark.parametrize("busy", [0, 3])
def test_ell9_moves(busy):
    s, port = make("thorlabs.ell9", Slider9(busy), address="0", expected_serial="10900024")
    s.connect()
    assert s.get_position() == 1
    for p in (3, 4, 2, 1):
        assert s.set_position(p) == p
    assert b"0ma00000040" in port.sent       # position 3 = 2 x 32


def test_ell9_reports_jam_and_wrong_device():
    s, _ = make("thorlabs.ell9", Slider9(stuck=True))
    s.connect()
    with pytest.raises(DeviceError, match="mechanical time-out"):
        s.set_position(2)
    s, _ = make("thorlabs.ell9", Slider9(), expected_serial="999")
    with pytest.raises(DeviceError, match="config says 999"):
        s.connect()
    s, _ = make("thorlabs.ell6", Slider9())
    with pytest.raises(DeviceError, match="expected an ELL6"):
        s.connect()


class Box:
    def __init__(self):
        self.state = {"D": 0, "N": 0}

    def __call__(self, cmd):
        c = cmd.decode().strip()
        if c == "v":
            return b"Crest driver Ver  1.0.0\r"
        if c[0] == "r":
            return f"{c}{self.state[c[1]]}\r".encode()
        self.state[c[0]] = int(c[1:])
        return cmd


def test_ell9_homes_once_after_sensor_error():
    class Sticky(Slider9):
        def __init__(self, curable):
            super().__init__()
            self.bad, self.curable = True, curable

        def __call__(self, cmd):
            if cmd == b"0ho0":
                self.bad, self.raw = not self.curable, 0
                return b"0PO00000000\r\n"
            if cmd.startswith(b"0ma") and self.bad:
                return b"0GS0A\r\n"
            return super().__call__(cmd)
    s, port = make("thorlabs.ell9", Sticky(True))
    assert s.set_position(3) == 3 and port.sent.count(b"0ho0") == 1
    s, port = make("thorlabs.ell9", Sticky(False))
    with pytest.raises(DeviceError, match="sensor error"):
        s.set_position(3)
    assert port.sent.count(b"0ho0") == 1


def test_disk_box():
    box, _ = make("crestoptics.sdccb", Box())
    box.connect()
    disk = driver_class("crestoptics.sdccb.disk", False)("disk", controller=box)
    motor = driver_class("crestoptics.sdccb.motor", False)("motor", controller=box)
    assert disk.get_position() == 1 and motor.get_on() is False
    assert disk.set_position(3) == 3
    motor.set_on(True)
    assert motor.get_on() and box.status() == {"connected": True, "disk": 2, "motor": 1}


def test_silent_device_times_out_and_port_error_reopens():
    s, _ = make("thorlabs.ell9", lambda cmd: b"")
    s._link.open()
    with pytest.raises(DeviceError, match="no complete answer"):
        s._link.ask("0gs", lambda b: False, 0.1)

    ports = []

    class Broken(FakePort):
        def write(self, data):
            raise OSError("unplugged")

    def opener():
        ports.append(Broken(None) if not ports else FakePort(Slider9()))
        return ports[-1]
    s = driver_class("thorlabs.ell9", False)("dev", opener=opener)
    with pytest.raises(DeviceError, match="unplugged"):
        s.get_position()
    assert s.get_position() == 1 and len(ports) == 2
