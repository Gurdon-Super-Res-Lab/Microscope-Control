"""MPB Communications visible fibre lasers (2RU-VFL). ASCII, 9600 8N1, commands end in CR.

Answers end in ``D >`` (done) or ``F >`` (failed). Command list: DOC-04384R5.
The set point cannot go below about 100 mW (546) or 200 mW (560, 642): the AOTF sets
the power at the sample.
"""
from __future__ import annotations

from typing import Any

from ..devices.interfaces import DeviceError, Laser
from . import register
from .serial_link import SerialLink


class VFL(Laser):
    def __init__(self, name: str, role: str = "", port=None, opener=None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self._max = float(settings["max_power_mw"])
        self._min = float(settings.get("min_power_mw", 0))
        self._link = SerialLink(name, port, 9600, opener)

    def _ask(self, command: str) -> str:
        text = self._link.ask(command + "\r", lambda b: b.rstrip().endswith((b"D >", b"F >")), 3.0).strip()
        body = text[:-3].strip()
        if text.endswith("F >"):
            raise DeviceError(f"{self.name}: {command!r} refused: {body}")
        return body

    def _ask_numbers(self, command: str) -> list[float]:
        answer = self._ask(command)
        try:
            numbers = [float(x) for x in answer.split()]
        except ValueError:
            numbers = []
        if not numbers:
            raise DeviceError(f"{self.name}: unexpected answer to {command!r}: {answer!r}")
        return numbers

    def check_identity(self) -> None:
        """Read-only. Refuse a laser other than the one in the config (no USB serial number)."""
        model, found = self._ask("GETMODEL"), self._ask("GETSN")
        if f"-{self.wavelength_nm():.0f}-" not in model:
            raise DeviceError(f"{self.name}: model {model}, config says {self.wavelength_nm():.0f} nm")
        wanted = self.settings.get("expected_serial")
        if wanted and wanted != found:
            raise DeviceError(f"{self.name}: serial {found}, config says {wanted}")
        low, high = self._ask_numbers("GETPOWERSETPTLIM 0")[:2]
        if self._max > high or self._min < low:
            raise DeviceError(f"{self.name}: config allows {self._min}..{self._max} mW, laser {low}..{high}")

    def connect(self) -> None:
        self._link.open()
        try:
            self.check_identity()
            self.set_emission(False)
            if self._ask_numbers("GETPOWERENABLE")[0] != 1:
                self._ask("POWERENABLE 1")              # constant power, not constant current
        except DeviceError:
            self._link.close()
            raise
        self.connected = True

    def disconnect(self) -> None:
        self._link.close()
        self.connected = False

    def status(self) -> dict[str, Any]:
        if self._ask_numbers("GETOUT")[0]:
            raise DeviceError(f"{self.name}: laser reports a fault")
        return {"connected": True}

    def wavelength_nm(self) -> float:
        return float(self.settings["wavelength_nm"])

    def max_power_mw(self) -> float:
        return self._max

    def get_power_mw(self) -> float:
        return self._ask_numbers("GETPOWER 0")[0]

    def set_power_mw(self, value: float) -> float:
        if not self._min <= value <= self._max:
            raise DeviceError(f"{self.name}: {value} mW outside {self._min}..{self._max} mW")
        self._ask(f"SETPOWER 0 {value:.1f}")
        at = self.get_power_mw()
        if abs(at - value) > 1:
            raise DeviceError(f"{self.name}: asked for {value} mW, set point reads {at} mW")
        return at

    def get_emission(self) -> bool:
        return self._ask_numbers("GETLDENABLE")[0] == 1

    def set_emission(self, on: bool) -> None:
        if on and self._ask_numbers("GETINPUT 2")[0] == 1:
            raise DeviceError(f"{self.name}: key is off")
        self._ask(f"SETLDENABLE {int(bool(on))}")
        if self.get_emission() != on:
            raise DeviceError(f"{self.name}: emission did not switch {'on' if on else 'off'}")

    def laser_status(self) -> dict[str, Any]:
        fault, laser_on, warming, _ = (self._ask_numbers("GETOUT") + [0, 0, 0, 0])[:4]
        return {"key_on": self._ask_numbers("GETINPUT 2")[0] == 0, "fault": bool(fault),
                "laser_on": bool(laser_on), "warming_up": bool(warming),
                "output_mw": self._ask_numbers("POWER 0")[0]}


register("mpb.vfl", VFL)
