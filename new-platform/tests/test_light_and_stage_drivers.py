"""Laser, AOTF and stage drivers against fakes. Query answers are copied from the rig
(12 Dec 2026); answers to commands that change something are assumed, not yet seen."""
import re

import pytest

from microscope_core.devices.interfaces import DeviceError
from microscope_core.drivers import driver_class
from test_serial_drivers import make


class ObisFake:
    def __init__(self, **state):
        self.s = {"WAV": "405", "SNUM": "M1", "AMPL": "0.050000", "SOUR": "ANALOG",
                  "STAT": "ON", "LOCK": "ON", **state}
        self.lit = []          # set point each time a command leaves the laser emitting

    def __call__(self, cmd):
        head, _, val = cmd.decode().strip().partition(" ")
        key = head.rstrip("?").split(":")[-1]
        if head.endswith("?"):
            ans = "0.110" if key == "HIGH" else "0.0" if key == "LEV" else self.s[key]
            return f"{ans}\r\nOK\r\n".encode()
        if key == "INT":
            self.s["SOUR"] = val
        elif key in self.s:
            self.s[key] = val
        else:
            return b"ERR-100\r\n"
        if self.s["STAT"] == "ON" and self.s["SOUR"] == "CWP":
            self.lit.append(float(self.s["AMPL"]))
        return b"OK\r\n"


OBIS = dict(wavelength_nm=405, min_power_mw=1, max_power_mw=100, expected_serial="M1")


def test_obis_goes_dark_before_changing_mode():
    fake = ObisFake()
    laser, _ = make("coherent.obis", fake, **OBIS)
    laser.connect()
    assert fake.s["STAT"] == "OFF" and fake.s["SOUR"] == "CWP" and fake.lit == []
    assert laser.set_power_mw(10) == pytest.approx(10)
    laser.set_emission(True)
    assert laser.get_emission() and fake.lit == [0.01]
    with pytest.raises(DeviceError):
        laser.set_power_mw(101)
    laser.safe_state()
    assert not laser.get_emission()
    fake.s.update(SOUR="ANALOG", STAT="ON")      # power-cycled behind our back
    laser.set_emission(True)
    assert fake.s["SOUR"] == "CWP"


def test_obis_refuses_wrong_laser_key_and_errors():
    for bad, why in (({"WAV": "488"}, "488"), ({"SNUM": "M2"}, "M2")):
        laser, port = make("coherent.obis", ObisFake(**bad), **OBIS)
        with pytest.raises(DeviceError, match=why):
            laser.connect()
        assert port.closed and all(b"?" in c for c in port.sent)     # nothing but queries
    laser, _ = make("coherent.obis", ObisFake(LOCK="OFF"), **OBIS)
    laser.connect()
    with pytest.raises(DeviceError, match="key"):
        laser.set_emission(True)
    with pytest.raises(DeviceError, match="ERR-100"):
        laser._ask("NO:SUCH 1")


class MpbFake:
    def __init__(self, key_locked=0):
        self.on, self.power, self.key, self.out = 1, 200.0, key_locked, "0 0 0 1"

    def __call__(self, cmd):
        c = cmd.decode().strip()
        if c.startswith("SETLDENABLE"):
            self.on = int(c[-1])
            return b"\rD >"
        if c.startswith("SETPOWER 0"):
            self.power = float(c.split()[2])
            return b"\rD >"
        ans = {"GETMODEL": "2RU-VFL-P-2000-560-B1R", "GETSN": "S1", "GETPOWERSETPTLIM 0": "199.9 2100",
               "GETLDENABLE": self.on, "GETPOWER 0": f"{self.power:g}", "GETPOWERENABLE": 1,
               "GETINPUT 2": self.key, "GETOUT": self.out, "POWER 0": 0}.get(c)
        return b"RS232.C 1 UNKNOWN_COMMAND\rF >" if ans is None else f"{ans}\rD >".encode()


MPB = dict(wavelength_nm=560, min_power_mw=199.9, max_power_mw=1000, expected_serial="S1")


def test_mpb():
    fake = MpbFake()
    laser, _ = make("mpb.vfl", fake, **MPB)
    laser.connect()
    assert fake.on == 0
    assert laser.set_power_mw(500) == 500
    laser.set_emission(True)
    assert laser.get_emission() and laser.laser_status()["key_on"]
    for bad in (100, 1001):
        with pytest.raises(DeviceError):
            laser.set_power_mw(bad)
    with pytest.raises(DeviceError, match="UNKNOWN"):
        laser._ask("GETFAULTS")
    fake.out = "1 0 0 1"
    with pytest.raises(DeviceError, match="fault"):
        laser.status()


def test_mpb_refuses_key_off_and_wrong_wavelength():
    laser, _ = make("mpb.vfl", MpbFake(key_locked=1), **MPB)
    laser.connect()
    with pytest.raises(DeviceError, match="key"):
        laser.set_emission(True)
    laser, _ = make("mpb.vfl", MpbFake(), **{**MPB, "wavelength_nm": 546})
    with pytest.raises(DeviceError, match="546"):
        laser.connect()


class AotfFake:
    def __init__(self):
        self.amp, self.freq, self.buf, self.dead = [9999] * 8, {}, b"", False

    def write(self, data):
        if self.dead:
            raise OSError("unplugged")
        c = data.decode().strip()
        if m := re.fullmatch(r"dds a (\d) (\d+)", c):
            self.amp[int(m[1])] = int(m[2])
        elif m := re.fullmatch(r"dds f (\d) ([\d.]+)", c):
            self.freq[int(m[1])] = float(m[2])
        self.buf = f"* {c}\r\nSerial Number: ABC\r\n* ".encode()

    def read(self):
        out, self.buf = self.buf, b""
        return out

    def close(self):
        pass


def test_aotf_channels_and_replug():
    boxes = []

    def opener():
        boxes.append(AotfFake())
        return boxes[-1]
    box = driver_class("gh.octal_aotf", False)("aotf", opener=opener, expected_serial="ABC")
    mk = driver_class("gh.octal_aotf.channel", False)
    a = mk("a", controller=box, channel=0, wavelength_nm=642, frequency_mhz=86.1305, max_power=4000)
    b = mk("b", controller=box, channel=2, wavelength_nm=546, frequency_mhz=105.6473, max_power=4751)
    box.connect()
    assert boxes[0].amp == [0] * 8 and boxes[0].freq == {0: 86.1305, 2: 105.6473}
    a.set_power_percent(50)
    assert boxes[0].amp[0] == 0                # setting power does not switch the line on
    a.set_on(True)
    assert boxes[0].amp[0] == 2000 and a.get_on() and not b.get_on()
    a.set_power_percent(25)
    assert boxes[0].amp[0] == 1000
    with pytest.raises(DeviceError):
        a.set_power_percent(101)
    boxes[0].dead = True
    with pytest.raises(DeviceError, match="unplugged"):
        a.set_power_percent(30)
    box.status()                               # heartbeat reopens it, dark
    assert len(boxes) == 2 and boxes[1].amp == [0] * 8 and boxes[1].freq == boxes[0].freq
    assert not a.get_on()
    a.safe_state()


class TangoFake:
    def __init__(self):
        self.pos, self.moving, self.status = [0.0, 0.0], 0, "JJJ-.-"

    def __call__(self, cmd):
        c = cmd.decode().strip()
        if c.startswith("!moa"):
            self.pos, self.moving = [float(v) for v in c.split()[1:]], 3
        if c.startswith("!"):
            return b""
        if c == "?statusaxis" and self.moving:
            self.moving -= 1
            return b"MMJ-.-\r"
        return {"?version": "TANGO-DTe, Version 1.65", "?readsn": "151713236", "?dim": "2 2 2",
                "?err": "0", "?statusaxis": self.status,
                "?pos": f"{self.pos[0]:.4f} {self.pos[1]:.4f} 0.0000 "}[c].encode() + b"\r"


def test_tango():
    fake = TangoFake()
    xy, port = make("marzhauser.tango", fake, expected_serial="151713236",
                    limits_um=[[-1000, 1000], [-500, 500]])
    xy.connect()
    assert xy.get_position_um() == (0, 0)
    assert xy.move_to_um(123.4, -50) == pytest.approx((123.4, -50))
    assert b"!moa 0.1234 -0.0500\r" in port.sent
    n = len(port.sent)
    with pytest.raises(DeviceError, match="outside"):
        xy.move_to_um(0, 501)
    assert len(port.sent) == n
    fake.status = "SJJ-.-"
    with pytest.raises(DeviceError, match="limit switch"):
        xy.is_moving()
    xy.halt()
    assert port.sent[-1] == b"!a\r"


def test_tango_repeats_an_unanswered_query():
    fake, seen = TangoFake(), []

    def sleepy(cmd):
        seen.append(cmd)
        return b"" if len(seen) == 1 else fake(cmd)
    xy, _ = make("marzhauser.tango", sleepy)
    xy.check_identity()
    assert seen[:2] == [b"?version\r", b"?version\r"]


class MclFake:
    def __init__(self):
        self.z, self.opened, self.fail = 10.0, 0, False

    def MCL_InitHandle(self):
        self.opened += 1
        return self.opened

    def MCL_ReleaseHandle(self, h):
        pass

    def MCL_GetSerialNumber(self, h):
        return 3199

    def MCL_GetCalibration(self, ax, h):
        return 304.655

    def MCL_SingleReadN(self, ax, h):
        return -3.0 if self.fail else self.z

    def MCL_SingleWriteN(self, z, ax, h):
        self.z = z + 0.01
        return 0


def test_mcl():
    fake = MclFake()
    mk = driver_class("mcl.madlib", False)
    z = mk("z", dll=fake, limits_um=[0, 304], expected_serial=3199, axis=3)
    z.connect()
    assert z.move_to_um(50) == pytest.approx(50.01)
    with pytest.raises(DeviceError):
        z.move_to_um(305)
    fake.fail = True
    with pytest.raises(DeviceError, match="not attached"):
        z.get_position_um()
    fake.fail = False
    assert z.get_position_um() == pytest.approx(50.01) and fake.opened == 2
    with pytest.raises(DeviceError, match="exceed"):
        mk("z", dll=fake, limits_um=[0, 400]).connect()
