"""Thorlabs Elliptec sliders: ELL6 (2 positions) and ELL9 (4 positions).

ASCII over the interface board's USB serial port, 9600 8N1. Commands are
``<address><two letters><hex data>`` with no terminator; answers end in CR LF.
Follows Thorlabs' own ELLO source: an ELL9 is sent to 32 x index and reports back
0x00/0x1F/0x3E/0x5D; an ELL6 is moved with forward/backward.
"""
from __future__ import annotations

import logging
import time
from typing import Any, ClassVar

from ..devices.interfaces import DeviceError, PositionDevice
from . import register
from .serial_link import SerialLink

STATUS = {1: "communication time-out", 2: "mechanical time-out", 3: "command not supported",
          4: "value out of range", 5: "module isolated", 6: "module out of isolation",
          7: "initialising error", 8: "thermal error", 9: "busy", 10: "sensor error",
          11: "motor error", 12: "out of range", 13: "over current", 14: "general error"}
BUSY = 9
SENSOR_ERROR = 10
MOVE_TIMEOUT_S = 6.0
PITCH = 31  # reported counts between neighbouring positions

log = logging.getLogger(__name__)


class SensorError(DeviceError):
    pass


class _Slider(PositionDevice):
    type_code: ClassVar[int]
    positions: ClassVar[int]

    def __init__(self, name: str, role: str = "", port=None, opener=None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self._address = str(settings.get("address", "0")).upper()
        if len(self._address) != 1 or self._address not in "0123456789ABCDEF":
            raise DeviceError(f"{name}: address must be one hex digit")
        if int(settings.get("num_positions", self.positions)) != self.positions:
            raise DeviceError(f"{name}: this slider has {self.positions} positions")
        self._link = SerialLink(name, port, 9600, opener)

    def _ask(self, command: str, timeout_s: float = 2.0) -> tuple[str, str]:
        """Returns (reply code, data), e.g. ("PO", "0000001F")."""
        text = self._link.ask(self._address + command if command else "",
                              lambda b: b.endswith(b"\r\n"), timeout_s)
        line = text.strip().splitlines()[-1].strip()
        if len(line) < 3 or line[0].upper() != self._address:
            raise DeviceError(f"{self.name}: unexpected answer {text!r}")
        return line[1:3], line[3:]

    def connect(self) -> None:
        self._link.open()
        try:
            code, data = self._ask("in")
            if code != "IN" or int(data[:2], 16) != self.type_code:
                raise DeviceError(f"{self.name}: expected an ELL{self.type_code}, got {code}{data}")
            serial_number = data[2:10]
            wanted = self.settings.get("expected_serial")
            if wanted and str(wanted) != serial_number:
                raise DeviceError(f"{self.name}: serial {serial_number}, config says {wanted}")
        except DeviceError:
            self._link.close()
            raise
        self.connected = True

    def disconnect(self) -> None:
        self._link.close()
        self.connected = False

    def status(self) -> dict[str, Any]:
        code, data = self._ask("gs")
        if code != "GS":
            raise DeviceError(f"{self.name}: unexpected status answer {code}{data}")
        value = int(data, 16)
        if value not in (0, BUSY):
            raise DeviceError(f"{self.name}: {STATUS.get(value, value)}")
        return {"connected": True, "busy": value == BUSY}

    def num_positions(self) -> int:
        return self.positions

    def _to_position(self, data: str) -> int:
        raw = int(data, 16)
        raw -= (raw & 0x80000000) << 1          # two's complement: can read just below 0
        index = round(raw / PITCH)
        if abs(raw - index * PITCH) > 4 or not 0 <= index < self.positions:
            raise DeviceError(f"{self.name}: between positions (reads {raw})")
        return index + 1

    def get_position(self) -> int:
        code, data = self._ask("gp")
        if code != "PO":
            raise DeviceError(f"{self.name}: cannot read position: {code}{data}")
        return self._to_position(data)

    def _move_command(self, position: int) -> str:
        raise NotImplementedError

    def set_position(self, position: int) -> int:
        if not 1 <= position <= self.positions:
            raise DeviceError(f"{self.name}: position {position} outside 1..{self.positions}")
        self._clear_old_error()
        if self.get_position() == position:
            return position
        try:
            self._move(self._move_command(position))
        except SensorError as exc:
            # Seen in 27 of about 1000 logged moves on the 2D rig since 2023, and it then
            # repeats for every move. Homing cleared it each time it was tried.
            log.warning("%s: %s; homing and trying once more", self.name, exc)
            self._move("ho0")
            self._move(self._move_command(position))
        at = self.get_position()
        if at != position:
            raise DeviceError(f"{self.name}: asked for position {position}, at {at}")
        return at

    def home(self) -> int:
        """Re-find the zero position (slider ends up in position 1)."""
        self._clear_old_error()
        self._move("ho0")
        return self.get_position()

    def _clear_old_error(self) -> None:
        """The slider keeps its last error until it is read once."""
        self._ask("gs")

    def _move(self, command: str) -> None:
        end = time.monotonic() + MOVE_TIMEOUT_S
        code, data = self._ask(command, MOVE_TIMEOUT_S)
        while code == "GS":                      # a status instead of the position
            value = int(data, 16)
            if value == 0:
                return
            if value == SENSOR_ERROR:
                raise SensorError(f"{self.name}: move failed: {STATUS[value]}")
            if value != BUSY:
                raise DeviceError(f"{self.name}: move failed: {STATUS.get(value, value)}")
            if time.monotonic() > end:
                raise DeviceError(f"{self.name}: still moving after {MOVE_TIMEOUT_S} s")
            time.sleep(0.05)
            code, data = self._ask("gs")


class ELL9(_Slider):
    type_code, positions = 9, 4

    def _move_command(self, position: int) -> str:
        return f"ma{(position - 1) * 32:08X}"


class ELL6(_Slider):
    type_code, positions = 6, 2

    def _move_command(self, position: int) -> str:
        return "fw" if position == 2 else "bw"


register("thorlabs.ell9", ELL9)
register("thorlabs.ell6", ELL6)
