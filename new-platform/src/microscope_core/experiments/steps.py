"""Built-in step types."""
from __future__ import annotations

import time
from datetime import datetime
from typing import Literal

import tifffile

from ..data.layout import plan_image_folder
from ..data.metadata import build_metadata
from ..data.writer import AcquisitionWriter
from ..devices.interfaces import DeviceError
from .plan import Step, register_step


@register_step
class SetLine(Step):
    """Switch a laser line on (with power) or off."""
    type: Literal["set_line"] = "set_line"
    line: str
    on: bool = True
    power_mw: float | None = None
    percent: float | None = None

    def run(self, ctx) -> None:
        line = ctx.hw.lines[self.line]
        if self.on:
            line.turn_on(power_mw=self.power_mw, percent=self.percent)
        else:
            line.turn_off()


@register_step
class SetChannel(Step):
    """Apply a channel preset (whole light path) by name."""
    type: Literal["set_channel"] = "set_channel"
    channel: str

    def run(self, ctx) -> None:
        ctx.hw.channels.apply(self.channel)


@register_step
class LinesOff(Step):
    type: Literal["lines_off"] = "lines_off"
    emission_off: bool = False

    def run(self, ctx) -> None:
        for line in ctx.hw.lines.values():
            line.turn_off(emission_off=self.emission_off)


@register_step
class SetPosition(Step):
    """Move a position device (filter wheel, dichroic, disk, objective) by name or number."""
    type: Literal["set_position"] = "set_position"
    device: str
    name: str | None = None
    position: int | None = None

    def run(self, ctx) -> None:
        dev = ctx.hw[self.device]
        if self.name is not None:
            dev.set_position_by_name(self.name)
        elif self.position is not None:
            dev.set_position(self.position)
        else:
            raise ValueError("set_position needs name or position")


@register_step
class SetSwitch(Step):
    type: Literal["set_switch"] = "set_switch"
    device: str
    on: bool

    def run(self, ctx) -> None:
        ctx.hw[self.device].set_on(self.on)


@register_step
class MoveZ(Step):
    type: Literal["move_z"] = "move_z"
    device: str
    z_um: float
    relative: bool = False

    def run(self, ctx) -> None:
        dev = ctx.hw[self.device]
        if self.relative:
            dev.move_by_um(self.z_um)
        else:
            dev.move_to_um(self.z_um)


@register_step
class Wait(Step):
    type: Literal["wait"] = "wait"
    seconds: float

    def estimate_s(self) -> float:
        return self.seconds

    def run(self, ctx) -> None:
        end = time.monotonic() + self.seconds
        while time.monotonic() < end and not ctx.stop_requested():
            time.sleep(min(0.2, max(0.0, end - time.monotonic())))


@register_step
class Acquire(Step):
    """Record ``frames`` frames into one lab-standard image folder.

    Frames are split into segments of ``frames_per_segment``. An abort mid-way
    ends the dataset as ``complete`` (a deliberate stop); a fault ends it ``aborted``.
    """
    type: Literal["acquire"] = "acquire"
    camera: str
    frames: int
    exposure_s: float
    frames_per_segment: int = 2000
    description: str = ""

    def estimate_s(self) -> float:
        return self.frames * self.exposure_s

    def run(self, ctx) -> None:
        cam = ctx.hw[self.camera]
        if cam.device_class.native_recording:
            raise NotImplementedError("native (DCIMG) recording is done by the camera driver: TODO")
        exposure = cam.set_exposure_s(self.exposure_s)
        roi = cam.get_roi()
        start = datetime.now().astimezone()
        paths = plan_image_folder(ctx.instrument["data_root"], ctx.user["code"],
                                  ctx.instrument["code"], start)
        segments = -(-self.frames // self.frames_per_segment)
        devices = ctx.hw.devices_block(recording_camera=self.camera)
        md = build_metadata(
            image_name=paths.image_name, acquired_at=start, instrument=ctx.instrument, user=ctx.user,
            description=self.description or ctx.experiment.description,
            capture={"exposure_s": exposure, "cycles": segments, "frames": self.frames_per_segment,
                     "init_z_um": devices["stage"]["z_um"]},
            devices=devices, sample=ctx.sample(),
            extra={"device_state": ctx.hw.snapshot(), "run": ctx.run_info(), "plan": ctx.plan_dict()})
        writer = AcquisitionWriter(paths, md, segments, cam.device_class.raw_extension,
                                   needed_bytes=self.frames * roi.width * roi.height * 2)
        writer.start()
        ctx.event("acquire_started", image=paths.image_name, folder=str(paths.folder))
        status = "aborted"
        written = 0
        tif = None
        seg_path = None
        seg_frames = 0
        last_number = 0
        dropped = 0
        try:
            cam.start_sequence(self.frames)
            while written < self.frames:
                if ctx.stop_requested():
                    ctx.event("acquire_stopped_by_user", frames=written)
                    break
                frames = cam.read_frames(0, 2.0 + 3 * exposure, timeout_s=10 + 5 * exposure)
                if not frames and not cam.is_acquiring():
                    raise DeviceError(f"camera stopped after {written} of {self.frames} frames")
                for number, img in frames:
                    if number != last_number + 1:
                        dropped += number - last_number - 1
                        ctx.event("frames_dropped", missing=number - last_number - 1, at=number)
                    last_number = number
                    ctx.frame(self.camera, number, img)
                    if tif is None:
                        seg_path = writer.next_segment_path()
                        tif = tifffile.TiffWriter(seg_path, bigtiff=True)
                        seg_frames = 0
                    tif.write(img, contiguous=True)
                    seg_frames += 1
                    written += 1
                    if seg_frames == self.frames_per_segment or written == self.frames:
                        tif.close()
                        tif = None
                        writer.segment_closed(seg_path, seg_frames)
                    if written == self.frames:
                        break
                ctx.progress(frames=written, of=self.frames)
            status = "complete"
        finally:
            try:
                cam.stop_sequence()
            except Exception as exc:  # noqa: BLE001
                ctx.event("camera_stop_failed", error=str(exc))
            if tif is not None:
                tif.close()
                writer.segment_closed(seg_path, seg_frames)
            temp = None
            try:
                temp = cam.temperature_c()
            except Exception:  # noqa: BLE001
                pass
            writer.finish(status, {"devices": {"cameras": [{**md["devices"]["cameras"][0],
                                                            "sensor_temperature_end_c": temp}]},
                                   "frames_written": written, "frames_dropped": dropped})
            ctx.event("acquire_finished", image=paths.image_name, status=status, frames=written,
                      dropped=dropped)
