"""CrestOptics custom spinning-disk box ("Crest driver Ver 1.0.0").

ASCII, 115200 8N1 (not the 9600 in the X-Light V2 manual), commands and answers end
in CR. ``v`` version; ``D0/1/2`` disk out/1/2; ``N0/1`` motor; ``rD``, ``rN`` read back.
A move is answered by an echo once it is done. The box has no dichroic or filter wheel.
"""
from __future__ import annotations

from typing import Any

from ..devices.interfaces import Controller, DeviceError, PositionDevice, Switch
from . import register
from .serial_link import SerialLink

MOVE_TIMEOUT_S = 15.0


class DiskBox(Controller):
    def __init__(self, name: str, role: str = "", port=None, opener=None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self._link = SerialLink(name, port, 115200, opener)

    def ask(self, command: str, timeout_s: float = 2.0) -> str:
        return self._link.ask(command + "\r", lambda b: b.endswith(b"\r") and bool(b.strip()),
                              timeout_s).strip()

    def read(self, letter: str) -> int:
        answer = self.ask("r" + letter)
        if not (answer.startswith("r" + letter) and answer[2:].isdigit()):
            raise DeviceError(f"{self.name}: unexpected answer to r{letter}: {answer!r}")
        return int(answer[2:])

    def write(self, letter: str, value: int) -> int:
        self.ask(f"{letter}{value}", MOVE_TIMEOUT_S)
        at = self.read(letter)
        if at != value:
            raise DeviceError(f"{self.name}: set {letter}{value} but it reads {at}")
        return at

    def connect(self) -> None:
        self._link.open()
        try:
            version = self.ask("v")
            if "crest driver" not in version.lower():
                raise DeviceError(f"{self.name}: not the CrestOptics box: {version!r}")
        except DeviceError:
            self._link.close()
            raise
        self.version = version
        self.connected = True

    def disconnect(self) -> None:
        self._link.close()
        self.connected = False

    def status(self) -> dict[str, Any]:
        return {"connected": True, "disk": self.read("D"), "motor": self.read("N")}


class DiskPosition(PositionDevice):
    """Disk slider. Position 1 = disk out, 2 and 3 = the two disks."""

    def __init__(self, name: str, role: str = "", controller: DiskBox | None = None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self.controller = controller

    def num_positions(self) -> int:
        return 3

    def get_position(self) -> int:
        return self.controller.read("D") + 1

    def set_position(self, position: int) -> int:
        if not 1 <= position <= 3:
            raise DeviceError(f"{self.name}: position {position} outside 1..3")
        return self.controller.write("D", position - 1) + 1


class DiskMotor(Switch):
    def __init__(self, name: str, role: str = "", controller: DiskBox | None = None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self.controller = controller

    def get_on(self) -> bool:
        return self.controller.read("N") > 0

    def set_on(self, on: bool) -> None:
        self.controller.write("N", int(bool(on)))


register("crestoptics.sdccb", DiskBox)
register("crestoptics.sdccb.disk", DiskPosition)
register("crestoptics.sdccb.motor", DiskMotor)
