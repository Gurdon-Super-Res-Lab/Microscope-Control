"""Coherent OBIS lasers on their USB mini-controller. ASCII, 115200 8N1, CR LF.

Queries answer ``value CRLF OK CRLF``, commands ``OK CRLF``, errors ``ERR-n CRLF``.
Powers are in watts on the wire.

On the 2D rig both lasers power up with emission ENABLED and follow an analog input.
So the driver switches emission off first, and only then selects constant power (CWP):
doing it the other way round would light the laser at its stored set point.
"""
from __future__ import annotations

import re
from typing import Any

from ..devices.interfaces import DeviceError, Laser
from . import register
from .serial_link import SerialLink

_DONE = re.compile(rb"(^|\n)(OK|ERR-?\d+)\r\n$")


class Obis(Laser):
    def __init__(self, name: str, role: str = "", port=None, opener=None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self._max = float(settings["max_power_mw"])
        self._min = float(settings.get("min_power_mw", 0))
        self._link = SerialLink(name, port, 115200, opener)

    def _ask(self, command: str) -> str:
        text = self._link.ask(command + "\r\n", lambda b: bool(_DONE.search(b)))
        lines = text.split()
        if lines[-1] != "OK":
            raise DeviceError(f"{self.name}: {command!r} refused: {lines[-1]}")
        return " ".join(lines[:-1])

    def _ask_float(self, command: str) -> float:
        answer = self._ask(command)
        try:
            return float(answer)
        except ValueError:
            raise DeviceError(f"{self.name}: unexpected answer to {command!r}: {answer!r}") from None

    def check_identity(self) -> None:
        """Read-only. Refuse a laser other than the one in the config (no USB serial number)."""
        wavelength = self._ask_float("SYST:INF:WAV?")
        if abs(wavelength - self.wavelength_nm()) > 5:
            raise DeviceError(f"{self.name}: laser is {wavelength} nm, config says {self.wavelength_nm()} nm")
        wanted, found = self.settings.get("expected_serial"), self._ask("SYST:INF:SNUM?")
        if wanted and wanted != found:
            raise DeviceError(f"{self.name}: serial {found}, config says {wanted}")
        limit = self._ask_float("SOUR:POW:LIM:HIGH?") * 1000
        if self._max > limit + 0.5:
            raise DeviceError(f"{self.name}: config allows {self._max} mW, laser limit is {limit:.0f} mW")

    def connect(self) -> None:
        self._link.open()
        try:
            self.check_identity()
            self._constant_power()
        except DeviceError:
            self._link.close()
            raise
        self.connected = True

    def _constant_power(self) -> None:
        self.set_emission(False)
        if self._ask("SOUR:AM:SOUR?") != "CWP":
            self._ask("SOUR:AM:INT CWP")
            source = self._ask("SOUR:AM:SOUR?")
            if source != "CWP":
                raise DeviceError(f"{self.name}: still in {source} mode, not constant power")

    def disconnect(self) -> None:
        self._link.close()
        self.connected = False

    def status(self) -> dict[str, Any]:
        return {"connected": True, "emission": self.get_emission()}

    def wavelength_nm(self) -> float:
        return float(self.settings["wavelength_nm"])

    def max_power_mw(self) -> float:
        return self._max

    def get_power_mw(self) -> float:
        return self._ask_float("SOUR:POW:LEV:IMM:AMPL?") * 1000

    def set_power_mw(self, value: float) -> float:
        if not self._min <= value <= self._max:
            raise DeviceError(f"{self.name}: {value} mW outside {self._min}..{self._max} mW")
        self._ask(f"SOUR:POW:LEV:IMM:AMPL {value / 1000:.6f}")
        at = self.get_power_mw()
        if abs(at - value) > 0.1:
            raise DeviceError(f"{self.name}: asked for {value} mW, set point reads {at} mW")
        return at

    def get_emission(self) -> bool:
        answer = self._ask("SOUR:AM:STAT?")
        if answer not in ("ON", "OFF"):
            raise DeviceError(f"{self.name}: unexpected emission state {answer!r}")
        return answer == "ON"

    def set_emission(self, on: bool) -> None:
        if on:
            if self._ask("SYST:LOCK?") != "ON":
                raise DeviceError(f"{self.name}: key is off")
            if self._ask("SOUR:AM:SOUR?") != "CWP":     # laser was power-cycled since connect
                self._constant_power()
        self._ask("SOUR:AM:STAT " + ("ON" if on else "OFF"))
        if self.get_emission() != on:
            raise DeviceError(f"{self.name}: emission did not switch {'on' if on else 'off'}")

    def laser_status(self) -> dict[str, Any]:
        return {"key_on": self._ask("SYST:LOCK?") == "ON",
                "output_mw": self._ask_float("SOUR:POW:LEV?") * 1000}


register("coherent.obis", Obis)
