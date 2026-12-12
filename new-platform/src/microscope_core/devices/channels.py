"""Channel presets: one named object that sets the whole light path.

A channel = laser line + power, positions (disk, dichroic, filters), switches (disk
motor), camera exposure. Applying one is all-or-nothing from the user's point of
view: if any part fails, all light goes off and the error is raised.

Factory channels come from the system config (``[channels.<name>]``). Users can
create, edit and delete channels; their set is stored in the state folder and can
be reset to the factory set.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from ..data.atomic import write_json_atomic


class Channel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line: str | None = None
    power_mw: float | None = None
    percent: float | None = None
    #: device name -> position name, e.g. {"filter_wheel": "Light Red (600/40)", "disk": "50 um"}
    positions: dict[str, str] = {}
    #: device name -> on/off, e.g. {"disk_motor": true}
    switches: dict[str, bool] = {}
    camera: str | None = None
    exposure_s: float | None = None
    notes: str = ""


def check_channel(hw: Any, name: str, ch: Channel) -> None:
    """Raise if the channel refers to anything the system doesn't have."""
    if ch.line and ch.line not in hw.lines:
        raise ValueError(f"channel {name}: unknown line {ch.line!r}")
    for dev, pos in ch.positions.items():
        if dev not in hw.proxies:
            raise ValueError(f"channel {name}: unknown device {dev!r}")
        names = hw[dev].position_names()
        if pos not in names:
            raise ValueError(f"channel {name}: {dev} has no position {pos!r} (has {names})")
    for dev in list(ch.switches) + ([ch.camera] if ch.camera else []):
        if dev not in hw.proxies:
            raise ValueError(f"channel {name}: unknown device {dev!r}")


def apply_channel(hw: Any, ch: Channel) -> None:
    try:
        # Every line, including the one wanted next: moving an ND filter, clean-up filter
        # or dichroic with light on could hit the sample or camera with full power.
        for line in hw.lines.values():
            line.turn_off()
        for dev, on in ch.switches.items():
            hw[dev].set_on(on)
        for dev, pos in ch.positions.items():
            hw[dev].set_position_by_name(pos)
        if ch.camera and ch.exposure_s is not None:
            hw[ch.camera].set_exposure_s(ch.exposure_s)
        if ch.line:
            hw.lines[ch.line].turn_on(power_mw=ch.power_mw, percent=ch.percent)
    except Exception:
        hw.all_light_off()
        raise


class ChannelStore:
    def __init__(self, hw: Any, factory: dict[str, dict[str, Any]], path: Path) -> None:
        self.hw = hw
        self.factory = {k: Channel.model_validate(v) for k, v in factory.items()}
        self.path = path
        for name, ch in self.factory.items():
            check_channel(hw, name, ch)
        self._channels = copy.deepcopy(self.factory)
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            self._channels = {k: Channel.model_validate(v) for k, v in saved.items()}

    def list(self) -> dict[str, dict[str, Any]]:
        return {k: v.model_dump() for k, v in self._channels.items()}

    def get(self, name: str) -> Channel:
        if name not in self._channels:
            raise KeyError(f"no channel {name!r}; have {sorted(self._channels)}")
        return self._channels[name]

    def apply(self, name: str) -> None:
        apply_channel(self.hw, self.get(name))

    def save(self, name: str, channel: dict[str, Any]) -> None:
        ch = Channel.model_validate(channel)
        check_channel(self.hw, name, ch)
        self._channels[name] = ch
        self._write()

    def delete(self, name: str) -> None:
        self._channels.pop(name, None)
        self._write()

    def reset(self) -> None:
        self._channels = copy.deepcopy(self.factory)
        if self.path.exists():
            self.path.unlink()

    def _write(self) -> None:
        write_json_atomic(self.path, self.list())
