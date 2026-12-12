"""Märzhäuser Tango controller for the SCAN IM XY stage. ASCII, 57600 8N1, CR.

``?`` reads, ``!`` sets. Units on the wire follow ``?dim`` (2 = mm on our box).
``?statusaxis`` gives one letter per axis: M = moving, J or @ = standing still.

The controller forgets where it is at power-off and then reports 0,0 with limits of
+/-2600 mm, so its own limits protect nothing. Moves are checked against ``limits_um``
from the config, measured from wherever zero is.
"""
from __future__ import annotations

import time
from typing import Any

from ..devices.interfaces import DeviceError, XYStage
from . import register
from .serial_link import SerialLink

_UM_PER_UNIT = {"1": 1.0, "2": 1000.0}


class Tango(XYStage):
    def __init__(self, name: str, role: str = "", port=None, opener=None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        lim = settings.get("limits_um")
        self._limits = (tuple(map(float, lim[0])), tuple(map(float, lim[1]))) if lim else None
        self._scale = 1000.0
        self._link = SerialLink(name, port, 57600, opener)

    def _ask(self, command: str) -> str:
        """Send a query (only ``?...``, so repeating it is harmless)."""
        done = lambda b: b.endswith(b"\r")  # noqa: E731
        try:
            return self._link.ask(command + "\r", done, 1.0).strip()
        except DeviceError:
            # seen on the rig: the first query after a long idle time got no answer
            return self._link.ask(command + "\r", done, 2.0).strip()

    def _tell(self, command: str) -> None:
        """Send a command that has no answer, then make sure the controller accepted it."""
        self._link.ask(command + "\r", lambda b: True)
        code = self._ask("?err")
        if code != "0":
            raise DeviceError(f"{self.name}: {command!r} refused, Tango error {code}")

    def check_identity(self) -> None:
        """Read-only."""
        version = self._ask("?version")
        if "TANGO" not in version:
            raise DeviceError(f"{self.name}: not a Tango controller: {version!r}")
        wanted, found = self.settings.get("expected_serial"), self._ask("?readsn")
        if wanted and str(wanted) != found:
            raise DeviceError(f"{self.name}: serial {found}, config says {wanted}")
        dims = self._ask("?dim").split()[:2]
        if len(set(dims)) != 1 or dims[0] not in _UM_PER_UNIT:
            raise DeviceError(f"{self.name}: unsupported units {dims}")
        self._scale = _UM_PER_UNIT[dims[0]]

    def connect(self) -> None:
        self._link.open()
        try:
            self.check_identity()
            self._tell("!autostatus 0")      # otherwise every move sends an extra line
        except DeviceError:
            self._link.close()
            raise
        self.connected = True

    def disconnect(self) -> None:
        self._link.close()
        self.connected = False

    def status(self) -> dict[str, Any]:
        return {"connected": True, "moving": self.is_moving()}

    def get_position_um(self) -> tuple[float, float]:
        answer = self._ask("?pos")
        try:
            x, y = (float(v) * self._scale for v in answer.split()[:2])
        except ValueError:
            raise DeviceError(f"{self.name}: unexpected position {answer!r}") from None
        return x, y

    def limits_um(self):
        if self._limits is None:
            raise DeviceError(f"{self.name}: no limits_um in the config")
        return self._limits

    def is_moving(self) -> bool:
        axes = self._ask("?statusaxis")[:2]
        if len(axes) != 2 or any(letter not in "M@J" for letter in axes):
            raise DeviceError(f"{self.name}: axis status {axes!r} (limit switch or axis fault)")
        return "M" in axes

    def move_to_um(self, x: float, y: float, wait: bool = True) -> tuple[float, float]:
        (x0, x1), (y0, y1) = self.limits_um()
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            raise DeviceError(f"{self.name}: ({x}, {y}) um outside {self._limits}")
        start = self.get_position_um()
        self._tell(f"!moa {x / self._scale:.4f} {y / self._scale:.4f}")
        if not wait:
            return x, y
        # slowest plausible speed 1 mm/s; a stage that needs longer is stuck
        end = time.monotonic() + 5 + max(abs(x - start[0]), abs(y - start[1])) / 1000
        time.sleep(0.02)
        while self.is_moving():
            if time.monotonic() > end:
                self.halt()
                raise DeviceError(f"{self.name}: move timed out and was stopped")
            time.sleep(0.02)
        at = self.get_position_um()
        tol = float(self.settings.get("tolerance_um", 1.0))
        if abs(at[0] - x) > tol or abs(at[1] - y) > tol:
            raise DeviceError(f"{self.name}: asked for ({x}, {y}) um, at {at}")
        return at

    def halt(self) -> None:
        self._link.ask("!a\r", lambda b: True)


register("marzhauser.tango", Tango)
