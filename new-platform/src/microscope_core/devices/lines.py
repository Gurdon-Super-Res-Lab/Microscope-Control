"""Laser lines: what the user means by "the 647".

A line ties a laser to an optional modulator channel (AOTF) and an optional
emission filter. Procedures switch lines, not lasers, so the same plan works on a
system where a line is a directly modulated laser and on one with an AOTF.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .actor import DeviceProxy


@dataclass
class LaserLine:
    name: str
    laser: DeviceProxy
    modulator: DeviceProxy | None = None
    #: With a modulator, the laser stays at this power and the AOTF sets the level.
    laser_power_mw: float | None = None
    max_power_mw: float | None = None

    def turn_on(self, power_mw: float | None = None, percent: float | None = None) -> None:
        if self.modulator is None:
            if power_mw is not None:
                self.laser.set_power_mw(self._clip_mw(power_mw))
            self.laser.set_emission(True)
            return
        if self.laser_power_mw is not None:
            self.laser.set_power_mw(self._clip_mw(self.laser_power_mw))
        self.laser.set_emission(True)
        if percent is not None:
            self.modulator.set_power_percent(percent)
        self.modulator.set_on(True)

    def turn_off(self, emission_off: bool = False) -> None:
        """Blank the line. The laser keeps emitting behind a closed AOTF unless asked,
        because some lasers need minutes to stabilise after switching on."""
        if self.modulator is not None:
            self.modulator.set_on(False)
            if emission_off:
                self.laser.set_emission(False)
        else:
            self.laser.set_emission(False)

    def _clip_mw(self, value: float) -> float:
        limit = self.max_power_mw if self.max_power_mw is not None else self.laser.max_power_mw()
        if value < 0 or value > limit:
            raise ValueError(f"line {self.name}: {value} mW outside 0..{limit} mW")
        return value

    def snapshot(self) -> dict[str, Any]:
        snap = {"line": self.name, "laser": self.laser.name}
        if self.modulator is not None:
            snap["modulator"] = self.modulator.name
        return snap
