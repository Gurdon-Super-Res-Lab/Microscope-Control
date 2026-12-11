"""Builds every device of a system from its config and owns their actors."""
from __future__ import annotations

import logging
from typing import Any

from ..config.schema import SystemConfig
from ..devices.actor import DeviceActor, DeviceProxy
from ..devices.interfaces import (Camera, Laser, LightModulatorChannel, PositionDevice, Shutter,
                                  XYStage, ZStage)
from ..devices.channels import ChannelStore
from ..devices.lines import LaserLine
from ..drivers import driver_class

log = logging.getLogger(__name__)


class Hardware:
    def __init__(self, config: SystemConfig) -> None:
        self.config = config
        sim = config.system.simulate
        hb = config.system.heartbeat_s
        self.actors: dict[str, DeviceActor] = {}
        self.proxies: dict[str, DeviceProxy] = {}

        controllers: dict[str, Any] = {}
        groups: dict[str, list] = {}
        for name, spec in config.controllers.items():
            cls = driver_class(spec.driver, sim)
            controllers[name] = cls(name, name, port=spec.port, **spec.settings)
            groups[name] = [controllers[name]]
        for name, spec in config.devices.items():
            cls = driver_class(spec.driver, sim)
            kwargs = dict(spec.settings)
            if spec.port is not None:
                kwargs["port"] = spec.port
            if spec.controller:
                dev = cls(name, spec.role, controller=controllers[spec.controller], **kwargs)
                groups[spec.controller].append(dev)
            else:
                dev = cls(name, spec.role, **kwargs)
                groups[name] = [dev]
        for actor_name, devs in groups.items():
            actor = DeviceActor(actor_name, devs, heartbeat_s=hb)
            self.actors[actor_name] = actor
            for d in devs:
                self.proxies[d.name] = DeviceProxy(actor, d)

        self.lines: dict[str, LaserLine] = {}
        for name, ls in config.lines.items():
            self.lines[name] = LaserLine(
                name, self.proxies[ls.laser],
                self.proxies[ls.modulator] if ls.modulator else None,
                ls.laser_power_mw, ls.max_power_mw)

    # -- lifecycle ---------------------------------------------------------------
    def start(self) -> None:
        for actor in self.actors.values():
            log.info("connecting %s", actor.name)
            actor.start()
        sysc = self.config.system
        self.channels = ChannelStore(self, self.config.channels,
                                     sysc.state_dir / sysc.name / "channels.json")

    def stop(self) -> None:
        self.all_light_off()
        for actor in reversed(list(self.actors.values())):
            actor.stop()

    # -- lookup --------------------------------------------------------------------
    def __getitem__(self, name: str) -> DeviceProxy:
        return self.proxies[name]

    def of_kind(self, cls: type) -> list[DeviceProxy]:
        return [p for p in self.proxies.values() if p.isinstance_of(cls)]

    def by_role(self, role: str) -> DeviceProxy:
        for p in self.proxies.values():
            if p.role == role:
                return p
        raise KeyError(f"no device with role {role!r}")

    # -- safety --------------------------------------------------------------------
    def all_light_off(self) -> list[str]:
        """Blank every modulator and switch off every laser. Never raises; returns failures."""
        # Queued ahead of every other command, sent to all devices at once, then awaited.
        pending = []
        for p in self.of_kind(LightModulatorChannel) + self.of_kind(Laser) + self.of_kind(Shutter):
            pending.append((p.name, p._actor.submit(getattr(p._actor.devices[p.name], "safe_state"),
                                                    urgent=True)))
        failed = []
        for name, fut in pending:
            try:
                fut.result(timeout=10)
            except Exception as exc:  # noqa: BLE001 - try every device
                log.error("safe_state failed for %s: %s", name, exc)
                failed.append(name)
        return failed

    def health(self) -> dict[str, dict[str, Any]]:
        return {n: {"ok": a.health.ok, "last_ok": a.health.last_ok, "last_error": a.health.last_error}
                for n, a in self.actors.items()}

    def unhealthy(self) -> list[str]:
        return [n for n, a in self.actors.items() if not a.health.ok]

    # -- metadata ------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        """Full device state for the dataset (extra keys alongside the v2 ``devices`` block)."""
        out: dict[str, Any] = {}
        for name, p in self.proxies.items():
            try:
                out[name] = {"kind": p.kind, "role": p.role, **p.snapshot(timeout_s=10)}
            except Exception as exc:  # noqa: BLE001
                out[name] = {"kind": p.kind, "role": p.role, "error": str(exc)}
        return out

    def devices_block(self, recording_camera: str | None = None) -> dict[str, Any]:
        """The v2 metadata ``devices`` block."""
        lasers = [{"wavelength_nm": p.wavelength_nm(), "power_mw": p.get_power_mw(),
                   "emission": p.get_emission()} for p in self.of_kind(Laser)]
        aotf = [{"wavelength_nm": p.wavelength_nm(), "power_percent": p.get_power_percent(),
                 "on": p.get_on()} for p in self.of_kind(LightModulatorChannel)]
        stage: dict[str, Any] = {"x_um": None, "y_um": None, "z_um": None}
        xy = self.of_kind(XYStage)
        if xy:
            stage["x_um"], stage["y_um"] = xy[0].get_position_um()
        z = [p for p in self.of_kind(ZStage) if p.role.lower().startswith("sample z")] or self.of_kind(ZStage)
        if z:
            stage["z_um"] = z[0].get_position_um()
        fw = [p for p in self.of_kind(PositionDevice) if "filter" in p.role.lower()]
        cams = []
        for p in self.of_kind(Camera):
            if recording_camera and p.name != recording_camera:
                continue
            cams.append(camera_entry(p))
        return {"aotf": aotf, "lasers": lasers, "stage": stage,
                "filter_wheel": fw[0].snapshot() if fw else None, "cameras": cams}


#: Keys of the v2 camera entry; drivers fill what the camera reports, the rest is null.
CAMERA_KEYS = ["role", "make", "model", "serial", "firmware_version", "readout_mode", "sensor_mode",
               "trigger_source", "bit_depth", "binning", "exposure_s", "cooler", "cooler_status",
               "sensor_temperature_start_c", "sensor_temperature_end_c", "defect_correction",
               "hot_pixel_correction", "conversion_factor", "conversion_offset", "pixel_size_um",
               "sensor_pixels", "roi"]


def camera_entry(cam: DeviceProxy) -> dict[str, Any]:
    entry: dict[str, Any] = dict.fromkeys(CAMERA_KEYS)
    snap = cam.snapshot()
    entry.update({k: v for k, v in snap.items() if k in entry})
    entry["role"] = cam.role
    w, h = cam.sensor_pixels()
    entry["sensor_pixels"] = {"width": w, "height": h}
    entry["roi"] = cam.get_roi().as_dict()
    entry["exposure_s"] = cam.get_exposure_s()
    entry["sensor_temperature_start_c"] = cam.temperature_c()
    return entry
