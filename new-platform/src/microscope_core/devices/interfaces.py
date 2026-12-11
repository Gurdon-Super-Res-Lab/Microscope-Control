"""Device-type interfaces.

Every driver implements exactly one of these. Procedures, the UI and the MCP server
only ever talk to these interfaces, never to a vendor class, so a driver can be
replaced (or simulated) without touching anything above it.

Rules for drivers:
- One class per device model/protocol; many instances come from config.
- Units are fixed: seconds, micrometres, milliwatts, nanometres, percent.
- Methods are blocking and are only ever called from that device's actor thread,
  so drivers need no locking of their own.
- ``snapshot()`` returns plain JSON-able values for the dataset metadata.
- ``safe_state()`` must never raise for a reachable device: it is called when a run
  fails, so it turns emission off and stops motion.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, asdict
from typing import Any, ClassVar

import numpy as np


class DeviceError(RuntimeError):
    """A device refused a command or reported a fault."""


@dataclass(frozen=True)
class Roi:
    """Camera region of interest, 0-based, in unbinned sensor pixels."""
    x: int
    y: int
    width: int
    height: int

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


class Device(ABC):
    kind: ClassVar[str] = "device"

    def __init__(self, name: str, role: str = "", **settings: Any) -> None:
        self.name = name
        self.role = role or name
        self.settings = settings
        self.connected = False

    def connect(self) -> None:
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def status(self) -> dict[str, Any]:
        """Cheap health check used by the heartbeat. Raise if the device is not answering."""
        return {"connected": self.connected}

    def snapshot(self) -> dict[str, Any]:
        return {}

    def safe_state(self) -> None:
        return None


class Camera(Device):
    kind = "camera"
    #: True if the driver writes its own raw files (DCIMG on Hamamatsu cameras).
    native_recording: ClassVar[bool] = False
    raw_extension: ClassVar[str] = ".tif"

    @abstractmethod
    def identity(self) -> dict[str, Any]:
        """make, model, serial, firmware_version as the camera reports them."""

    @abstractmethod
    def get_exposure_s(self) -> float: ...
    @abstractmethod
    def set_exposure_s(self, value: float) -> float:
        """Set exposure; return the value the camera actually applied."""

    @abstractmethod
    def sensor_pixels(self) -> tuple[int, int]: ...
    @abstractmethod
    def get_roi(self) -> Roi: ...
    @abstractmethod
    def set_roi(self, roi: Roi) -> Roi:
        """Set ROI; return the ROI the camera applied (after its own increments)."""

    @abstractmethod
    def snap(self) -> np.ndarray: ...

    @abstractmethod
    def start_sequence(self, frames: int | None = None) -> None:
        """Start a free-running sequence. ``None`` = until stopped (live view)."""

    @abstractmethod
    def stop_sequence(self) -> None: ...

    @abstractmethod
    def read_frames(self, max_frames: int = 0, wait_s: float = 1.0) -> list[tuple[int, np.ndarray]]:
        """Return new frames as (frame_number, image), oldest first, never the same frame twice.

        Frame numbers start at 1 for each sequence and are gap-free unless frames were
        dropped, so the caller can detect drops."""

    @abstractmethod
    def is_acquiring(self) -> bool: ...

    def temperature_c(self) -> float | None:
        return None

    def latest_frame(self) -> tuple[int, np.ndarray] | None:
        return None


class ZStage(Device):
    kind = "z_stage"

    @abstractmethod
    def get_position_um(self) -> float: ...
    @abstractmethod
    def move_to_um(self, z: float, wait: bool = True) -> float: ...
    @abstractmethod
    def limits_um(self) -> tuple[float, float]: ...
    @abstractmethod
    def is_moving(self) -> bool: ...

    def move_by_um(self, dz: float, wait: bool = True) -> float:
        return self.move_to_um(self.get_position_um() + dz, wait)

    def halt(self) -> None:
        return None

    def snapshot(self) -> dict[str, Any]:
        return {"z_um": self.get_position_um()}

    def safe_state(self) -> None:
        self.halt()


class XYStage(Device):
    kind = "xy_stage"

    @abstractmethod
    def get_position_um(self) -> tuple[float, float]: ...
    @abstractmethod
    def move_to_um(self, x: float, y: float, wait: bool = True) -> tuple[float, float]: ...
    @abstractmethod
    def limits_um(self) -> tuple[tuple[float, float], tuple[float, float]]: ...
    @abstractmethod
    def is_moving(self) -> bool: ...

    def move_by_um(self, dx: float, dy: float, wait: bool = True) -> tuple[float, float]:
        x, y = self.get_position_um()
        return self.move_to_um(x + dx, y + dy, wait)

    def halt(self) -> None:
        return None

    def snapshot(self) -> dict[str, Any]:
        x, y = self.get_position_um()
        return {"x_um": x, "y_um": y}

    def safe_state(self) -> None:
        self.halt()


class Laser(Device):
    kind = "laser"

    @abstractmethod
    def wavelength_nm(self) -> float: ...
    @abstractmethod
    def max_power_mw(self) -> float: ...
    @abstractmethod
    def get_power_mw(self) -> float:
        """Power set point in mW."""
    @abstractmethod
    def set_power_mw(self, value: float) -> float: ...
    @abstractmethod
    def get_emission(self) -> bool: ...
    @abstractmethod
    def set_emission(self, on: bool) -> None: ...

    def laser_status(self) -> dict[str, Any]:
        """ready / warming_up / interlock_open / fault, as far as the laser reports it."""
        return {}

    def snapshot(self) -> dict[str, Any]:
        return {"wavelength_nm": self.wavelength_nm(), "power_mw": self.get_power_mw(),
                "emission": self.get_emission()}

    def safe_state(self) -> None:
        self.set_emission(False)


class LightModulatorChannel(Device):
    """One channel of a multi-channel modulator (an AOTF line).

    The controller is shared; each channel is its own device so a laser line can
    refer to it by name."""
    kind = "modulator_channel"

    @abstractmethod
    def wavelength_nm(self) -> float: ...
    @abstractmethod
    def get_power_percent(self) -> float: ...
    @abstractmethod
    def set_power_percent(self, value: float) -> float: ...
    @abstractmethod
    def get_on(self) -> bool: ...
    @abstractmethod
    def set_on(self, on: bool) -> None: ...

    def snapshot(self) -> dict[str, Any]:
        return {"wavelength_nm": self.wavelength_nm(), "power_percent": self.get_power_percent(),
                "on": self.get_on()}

    def safe_state(self) -> None:
        self.set_on(False)


class PositionDevice(Device):
    """Anything with numbered positions: filter wheels, dichroic turrets, objectives."""
    kind = "positions"

    @abstractmethod
    def get_position(self) -> int:
        """1-based position."""
    @abstractmethod
    def set_position(self, position: int) -> int: ...
    @abstractmethod
    def num_positions(self) -> int: ...

    def position_names(self) -> list[str]:
        names = self.settings.get("position_names") or []
        return [names[i] if i < len(names) else str(i + 1) for i in range(self.num_positions())]

    def set_position_by_name(self, name: str) -> int:
        names = self.position_names()
        if name not in names:
            raise DeviceError(f"{self.name}: no position named {name!r} (have {names})")
        return self.set_position(names.index(name) + 1)

    def snapshot(self) -> dict[str, Any]:
        pos = self.get_position()
        return {"position": pos, "name": self.position_names()[pos - 1]}


class Switch(Device):
    """On/off devices: spinning-disk motor, shutters."""
    kind = "switch"

    @abstractmethod
    def get_on(self) -> bool: ...
    @abstractmethod
    def set_on(self, on: bool) -> None: ...

    def snapshot(self) -> dict[str, Any]:
        return {"on": self.get_on()}


class Shutter(Switch):
    """A light shutter: ``on`` = open. Closed by all-light-off."""
    kind = "shutter"

    def safe_state(self) -> None:
        self.set_on(False)


class Controller(Device):
    """A shared connection that several channel devices use (AOTF box, disk box, IX83).

    It is created before its channel devices, lives on the same actor, and is passed
    to each of them as ``controller=``."""
    kind = "controller"
