"""Simulated twins. Same interfaces as the real drivers, plus fault injection so the
runner's recovery paths can be tested without the microscope.

Fault settings any sim device accepts:
  fail_after_calls = N   raise DeviceError on every call after N calls
  hang_after_calls = N   block for ``hang_s`` (default 3600) after N calls
"""
from __future__ import annotations

import threading
import time
from typing import Any

import numpy as np

from ..devices.interfaces import (Camera, Controller, DeviceError, Laser, LightModulatorChannel,
                                  PositionDevice, Roi, Switch, XYStage, ZStage)
from . import register


class _Faults:
    def _fault_check(self) -> None:
        s = self.settings  # type: ignore[attr-defined]
        self._calls = getattr(self, "_calls", 0) + 1
        if s.get("fail_after_calls") is not None and self._calls > s["fail_after_calls"]:
            raise DeviceError(f"{self.name}: simulated fault")  # type: ignore[attr-defined]
        if s.get("hang_after_calls") is not None and self._calls > s["hang_after_calls"]:
            time.sleep(s.get("hang_s", 3600))

    def status(self) -> dict[str, Any]:
        self._fault_check()
        return {"connected": self.connected, "simulated": True}  # type: ignore[attr-defined]


class SimController(_Faults, Controller):
    pass


class SimCamera(_Faults, Camera):
    """Blinking-spot frames with Poisson noise, paced by the exposure time."""

    def __init__(self, name: str, role: str = "", controller: Any = None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        w, h = settings.get("sensor_pixels", [2048, 2048])
        self._sensor = (int(w), int(h))
        self._roi = Roi(0, 0, *self._sensor)
        self._exposure = float(settings.get("exposure_s", 0.1))
        self._running = False
        self._remaining: int | None = None
        self._next_frame = 1
        self._t_next = 0.0
        self._rng = np.random.default_rng(settings.get("seed", 0))
        self._last: tuple[int, np.ndarray] | None = None

    def identity(self) -> dict[str, Any]:
        self._fault_check()
        return {"make": self.settings.get("make", "Simulated"),
                "model": self.settings.get("model", "SIM-CAM"),
                "serial": self.settings.get("serial", f"S/N: SIM-{self.name}"),
                "firmware_version": "sim"}

    def get_exposure_s(self) -> float:
        return self._exposure

    def set_exposure_s(self, value: float) -> float:
        self._fault_check()
        if value <= 0:
            raise DeviceError("exposure must be > 0")
        self._exposure = float(value)
        return self._exposure

    def sensor_pixels(self) -> tuple[int, int]:
        return self._sensor

    def get_roi(self) -> Roi:
        return self._roi

    def set_roi(self, roi: Roi) -> Roi:
        w, h = self._sensor
        # mimic sCMOS increments of 4 px
        x, y = roi.x // 4 * 4, roi.y // 4 * 4
        width, height = max(4, roi.width // 4 * 4), max(4, roi.height // 4 * 4)
        if x + width > w or y + height > h:
            raise DeviceError(f"ROI {roi} outside sensor {self._sensor}")
        self._roi = Roi(x, y, width, height)
        return self._roi

    def _frame(self) -> np.ndarray:
        r = self._roi
        img = self._rng.poisson(100, size=(r.height, r.width)).astype(np.uint16)
        n = max(1, r.width * r.height // 20000)
        ys = self._rng.integers(2, max(3, r.height - 2), n)
        xs = self._rng.integers(2, max(3, r.width - 2), n)
        img[ys, xs] += 400
        return img

    def snap(self) -> np.ndarray:
        self._fault_check()
        time.sleep(min(self._exposure, 0.05))
        return self._frame()

    def start_sequence(self, frames: int | None = None) -> None:
        self._fault_check()
        self._running = True
        self._remaining = frames
        self._next_frame = 1
        self._t_next = time.monotonic() + self._exposure

    def stop_sequence(self) -> None:
        self._running = False

    def is_acquiring(self) -> bool:
        return self._running

    def read_frames(self, max_frames: int = 0, wait_s: float = 1.0) -> list[tuple[int, np.ndarray]]:
        self._fault_check()
        out: list[tuple[int, np.ndarray]] = []
        deadline = time.monotonic() + wait_s
        speed = float(self.settings.get("time_scale", 1.0))  # <1 runs faster than real time
        while self._running and (not max_frames or len(out) < max_frames):
            now = time.monotonic()
            if now < self._t_next:
                if out or now >= deadline:
                    break
                time.sleep(min(self._t_next - now, deadline - now))
                continue
            frame = (self._next_frame, self._frame())
            out.append(frame)
            self._last = frame
            self._next_frame += 1
            self._t_next += self._exposure * speed
            if self._remaining is not None:
                self._remaining -= 1
                if self._remaining <= 0:
                    self._running = False
        return out

    def latest_frame(self) -> tuple[int, np.ndarray] | None:
        return self._last

    def temperature_c(self) -> float | None:
        return -10.0

    def snapshot(self) -> dict[str, Any]:
        return {**self.identity(), "exposure_s": self._exposure, "roi": self._roi.as_dict()}


class _Motion:
    def _settle(self, wait: bool) -> None:
        if wait:
            time.sleep(float(self.settings.get("move_s", 0.0)))  # type: ignore[attr-defined]


class SimZStage(_Faults, _Motion, ZStage):
    def __init__(self, name: str, role: str = "", controller: Any = None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        lo, hi = settings.get("limits_um", [0.0, 300.0])
        self._limits = (float(lo), float(hi))
        self._z = float(settings.get("start_um", (lo + hi) / 2))

    def get_position_um(self) -> float:
        self._fault_check()
        return self._z

    def move_to_um(self, z: float, wait: bool = True) -> float:
        self._fault_check()
        lo, hi = self._limits
        if not lo <= z <= hi:
            raise DeviceError(f"{self.name}: {z} µm outside {self._limits}")
        self._z = float(z)
        self._settle(wait)
        return self._z

    def limits_um(self) -> tuple[float, float]:
        return self._limits

    def is_moving(self) -> bool:
        return False


class SimXYStage(_Faults, _Motion, XYStage):
    def __init__(self, name: str, role: str = "", controller: Any = None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        lim = settings.get("limits_um", [[-60000.0, 60000.0], [-40000.0, 40000.0]])
        self._limits = (tuple(map(float, lim[0])), tuple(map(float, lim[1])))
        self._xy = (0.0, 0.0)

    def get_position_um(self) -> tuple[float, float]:
        self._fault_check()
        return self._xy

    def move_to_um(self, x: float, y: float, wait: bool = True) -> tuple[float, float]:
        self._fault_check()
        (x0, x1), (y0, y1) = self._limits
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            raise DeviceError(f"{self.name}: ({x}, {y}) outside limits")
        self._xy = (float(x), float(y))
        self._settle(wait)
        return self._xy

    def limits_um(self):
        return self._limits

    def is_moving(self) -> bool:
        return False


class SimLaser(_Faults, Laser):
    def __init__(self, name: str, role: str = "", controller: Any = None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self._power = 0.0
        self._emission = False

    def wavelength_nm(self) -> float:
        return float(self.settings["wavelength_nm"])

    def max_power_mw(self) -> float:
        return float(self.settings.get("max_power_mw", 100.0))

    def get_power_mw(self) -> float:
        self._fault_check()
        return self._power

    def set_power_mw(self, value: float) -> float:
        self._fault_check()
        if not 0 <= value <= self.max_power_mw():
            raise DeviceError(f"{self.name}: {value} mW outside 0..{self.max_power_mw()}")
        self._power = float(value)
        return self._power

    def get_emission(self) -> bool:
        return self._emission

    def set_emission(self, on: bool) -> None:
        self._fault_check()
        self._emission = bool(on)

    def safe_state(self) -> None:
        self._emission = False  # never fails: safety path

    def laser_status(self) -> dict[str, Any]:
        return {"ready": True, "interlock_closed": True}


class SimModulatorChannel(_Faults, LightModulatorChannel):
    def __init__(self, name: str, role: str = "", controller: Any = None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self.controller = controller
        self._percent = 0.0
        self._on = False

    def wavelength_nm(self) -> float:
        return float(self.settings["wavelength_nm"])

    def get_power_percent(self) -> float:
        return self._percent

    def set_power_percent(self, value: float) -> float:
        self._fault_check()
        if not 0 <= value <= 100:
            raise DeviceError("percent must be 0..100")
        self._percent = float(value)
        return self._percent

    def get_on(self) -> bool:
        return self._on

    def set_on(self, on: bool) -> None:
        self._fault_check()
        self._on = bool(on)

    def safe_state(self) -> None:
        self._on = False


class SimPositions(_Faults, PositionDevice):
    def __init__(self, name: str, role: str = "", controller: Any = None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self.controller = controller
        self._n = int(settings.get("num_positions", len(settings.get("position_names", [])) or 6))
        self._pos = 1

    def get_position(self) -> int:
        self._fault_check()
        return self._pos

    def set_position(self, position: int) -> int:
        self._fault_check()
        if not 1 <= position <= self._n:
            raise DeviceError(f"{self.name}: position {position} outside 1..{self._n}")
        self._pos = int(position)
        return self._pos

    def num_positions(self) -> int:
        return self._n


class SimSwitch(_Faults, Switch):
    def __init__(self, name: str, role: str = "", controller: Any = None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self.controller = controller
        self._on = False

    def get_on(self) -> bool:
        return self._on

    def set_on(self, on: bool) -> None:
        self._fault_check()
        self._on = bool(on)


_TWINS: dict[str, type] = {
    "sim.camera": SimCamera, "hamamatsu.dcam": SimCamera, "ids.ueye": SimCamera,
    "sim.xy_stage": SimXYStage, "marzhauser.tango": SimXYStage,
    "sim.z_stage": SimZStage, "mcl.madlib": SimZStage, "olympus.ix83.focus": SimZStage,
    "sim.laser": SimLaser, "coherent.obis": SimLaser, "mpb.vfl": SimLaser,
    "sim.controller": SimController, "gh.octal_aotf": SimController,
    "crestoptics.sdccb": SimController, "olympus.ix83": SimController,
    "sim.modulator_channel": SimModulatorChannel, "gh.octal_aotf.channel": SimModulatorChannel,
    "sim.positions": SimPositions, "thorlabs.fw102c": SimPositions,
    "thorlabs.ell9": SimPositions, "thorlabs.ell6": SimPositions,
    "crestoptics.sdccb.disk": SimPositions, "crestoptics.sdccb.dichroic": SimPositions,
    "crestoptics.sdccb.filter": SimPositions, "olympus.ix83.objective": SimPositions,
    "olympus.ix83.port": SimPositions,
    "sim.switch": SimSwitch, "crestoptics.sdccb.motor": SimSwitch,
}
for _name, _cls in _TWINS.items():
    register(_name, _cls, simulated=True)
