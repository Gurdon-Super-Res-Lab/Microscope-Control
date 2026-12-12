"""Thorlabs FW102C filter wheel. ASCII over USB serial, 115200 8N1.

The wheel echoes each command, answers, then sends the prompt "> ". Commands end in
CR. It does not answer ``*idn?`` on our unit, so identity is checked by the number of
positions (and the port by its USB serial number).
"""
from __future__ import annotations

import time
from typing import Any

from ..devices.interfaces import DeviceError, PositionDevice
from . import register
from .serial_link import SerialLink

MOVE_TIMEOUT_S = 10.0


class FW102C(PositionDevice):
    def __init__(self, name: str, role: str = "", port=None, opener=None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self._n = int(settings.get("num_positions", 6))
        self._link = SerialLink(name, port, 115200, opener)

    def _ask(self, command: str, timeout_s: float = 2.0) -> str:
        text = self._link.ask(command + "\r", lambda b: b.rstrip(b" ").endswith(b">"), timeout_s)
        if "error" in text.lower():
            raise DeviceError(f"{self.name}: {command!r} refused: {text.strip()!r}")
        lines = [ln.strip() for ln in text.replace("\n", "\r").split("\r")]
        return next((ln for ln in lines if ln and ln != command and ln != ">"), "")

    def _ask_int(self, command: str) -> int:
        answer = self._ask(command)
        if not answer.isdigit():
            raise DeviceError(f"{self.name}: unexpected answer to {command!r}: {answer!r}")
        return int(answer)

    def connect(self) -> None:
        self._link.open()
        try:
            found = self._ask_int("pcount?")
            if found != self._n:
                raise DeviceError(f"{self.name}: wheel has {found} positions, config says {self._n}")
        except DeviceError:
            self._link.close()
            raise
        self.connected = True

    def disconnect(self) -> None:
        self._link.close()
        self.connected = False

    def status(self) -> dict[str, Any]:
        return {"connected": True, "position": self.get_position()}

    def num_positions(self) -> int:
        return self._n

    def get_position(self) -> int:
        return self._ask_int("pos?")

    def set_position(self, position: int) -> int:
        if not 1 <= position <= self._n:
            raise DeviceError(f"{self.name}: position {position} outside 1..{self._n}")
        self._ask(f"pos={int(position)}", MOVE_TIMEOUT_S)
        end = time.monotonic() + MOVE_TIMEOUT_S
        while (at := self.get_position()) != position:
            if time.monotonic() > end:
                raise DeviceError(f"{self.name}: asked for position {position}, still at {at}")
            time.sleep(0.05)
        return at


register("thorlabs.fw102c", FW102C)
