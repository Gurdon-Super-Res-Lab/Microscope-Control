"""Configuration schema, validated at start-up so a typo fails at launch, not mid-run."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PortSpec(_Strict):
    """How to find a serial port. Prefer usb_serial: COM numbers change on re-plug."""
    usb_serial: str | None = None
    vid_pid: str | None = Field(None, description="e.g. '0403:6001'")
    port: str | None = Field(None, description="Fixed COM port; last resort")
    baudrate: int = 9600
    bytesize: int = 8
    parity: str = "N"
    stopbits: float = 1
    timeout_s: float = 1.0
    write_termination: str = "\r\n"
    read_termination: str = "\r\n"

    @model_validator(mode="after")
    def _one_selector(self) -> "PortSpec":
        if not (self.usb_serial or self.vid_pid or self.port):
            raise ValueError("give usb_serial, vid_pid or port")
        return self


class ControllerSpec(_Strict):
    driver: str
    port: PortSpec | None = None
    settings: dict[str, Any] = {}


class DeviceSpec(_Strict):
    driver: str
    role: str = ""
    controller: str | None = None
    port: PortSpec | None = None
    settings: dict[str, Any] = {}


class LineSpec(_Strict):
    laser: str
    modulator: str | None = None
    laser_power_mw: float | None = None
    max_power_mw: float | None = None
    filter: str | None = Field(None, description="'<device>:<position name>'")


class SystemSpec(_Strict):
    name: str
    package: str
    simulate: bool = False
    instrument_file: Path = Path(r"C:\ProgramData\LabImageCatalog\instrument.json")
    heartbeat_s: float = 5.0
    state_dir: Path = Path(r"C:\ProgramData\MicroscopeControl")


class SystemConfig(_Strict):
    system: SystemSpec
    controllers: dict[str, ControllerSpec] = {}
    devices: dict[str, DeviceSpec] = {}
    lines: dict[str, LineSpec] = {}
    #: Factory channel presets (see devices/channels.py); users may edit their own copy.
    channels: dict[str, dict[str, Any]] = {}
    #: Factory defaults users may override (and reset). Free-form per system.
    defaults: dict[str, Any] = {}

    @model_validator(mode="after")
    def _references(self) -> "SystemConfig":
        for name, dev in self.devices.items():
            if dev.controller and dev.controller not in self.controllers:
                raise ValueError(f"device {name}: unknown controller {dev.controller!r}")
        for name, line in self.lines.items():
            for ref in (line.laser, line.modulator):
                if ref and ref not in self.devices:
                    raise ValueError(f"line {name}: unknown device {ref!r}")
            if line.filter:
                dev = line.filter.split(":", 1)[0]
                if dev not in self.devices:
                    raise ValueError(f"line {name}: unknown filter device {dev!r}")
        return self
