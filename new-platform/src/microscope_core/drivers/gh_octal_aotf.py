"""Gooch & Housego / Crystal Technology 8-channel AOTF, through AotfLibrary.dll (64-bit).

Same text commands as the LabVIEW engine: ``dds f <channel> <MHz>`` and
``dds a <channel> <amplitude>``. Amplitude = percent of the channel's calibrated
``max_power``; off = amplitude 0. We know of no read-back, so on/off and percent are
what was last sent. If USB drops out, reopening blanks every channel.
"""
from __future__ import annotations

import ctypes as C
import time
from typing import Any

from ..devices.interfaces import Controller, DeviceError, LightModulatorChannel
from . import register

DLL = r"C:\Program Files\Crystal Technology\Developer\AotfLibrary\Dll\AotfLibrary.dll"
CHANNELS = 8


class AotfUsb:
    """Raw text in and out of the DLL."""

    def __init__(self, dll: str, index: int) -> None:
        try:
            d = C.WinDLL(dll)
        except OSError as exc:
            raise DeviceError(f"cannot load {dll}: {exc}") from exc
        d.AotfOpen.restype, d.AotfOpen.argtypes = C.c_void_p, [C.c_int]
        d.AotfWrite.argtypes = [C.c_void_p, C.c_uint, C.c_char_p]
        d.AotfRead.argtypes = [C.c_void_p, C.c_uint, C.c_void_p, C.POINTER(C.c_uint)]
        d.AotfIsReadDataAvailable.argtypes = d.AotfClose.argtypes = [C.c_void_p]
        self._d, self._h = d, d.AotfOpen(index)
        if not self._h:
            raise DeviceError("AOTF not found (is it on, and is its vendor program closed?)")

    def write(self, data: bytes) -> None:
        if not self._d.AotfWrite(self._h, len(data), data):
            raise OSError("AotfWrite failed")

    def read(self) -> bytes:
        out = b""
        while self._d.AotfIsReadDataAvailable(self._h):
            buf, n = C.create_string_buffer(1), C.c_uint()
            if not self._d.AotfRead(self._h, 1, buf, C.byref(n)):
                raise OSError("AotfRead failed")
            out += buf.raw[:n.value]
        return out

    def close(self) -> None:
        self._d.AotfClose(self._h)


class OctalAotf(Controller):
    def __init__(self, name: str, role: str = "", port=None, opener=None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self._opener = opener or (lambda: AotfUsb(settings.get("dll", DLL), int(settings.get("index", 0))))
        self._io = None
        self.channels: list[OctalChannel] = []

    def _close(self) -> None:
        io, self._io = self._io, None
        if io is not None:
            io.close()

    def _exchange(self, command: str, timeout_s: float = 2.0) -> str:
        buf = b""
        try:
            self._io.read()                                 # drop anything stale
            self._io.write(command.encode("ascii") + b"\r")
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                buf += self._io.read()
                if buf.rstrip(b" ").endswith(b"\n*"):
                    return buf.decode("ascii", "replace")
                time.sleep(0.002)
        except OSError as exc:
            self._close()
            raise DeviceError(f"{self.name}: {exc}") from exc
        self._close()
        raise DeviceError(f"{self.name}: no complete answer to {command!r} (got {buf!r})")

    def check_identity(self) -> None:
        """Read-only."""
        if self._io is None:
            self._io = self._opener()
        text = self._exchange("BoardId Serial")
        wanted = self.settings.get("expected_serial")
        if wanted and wanted not in text:
            self._close()
            raise DeviceError(f"{self.name}: serial {wanted} not in answer {text!r}")

    def ask(self, command: str) -> str:
        if self._io is None:
            self._start()
        text = self._exchange(command)
        if "error" in text.lower() or "invalid" in text.lower():
            raise DeviceError(f"{self.name}: {command!r} refused: {text!r}")
        return text

    def _start(self) -> None:
        """Open, then blank everything before any frequency is loaded."""
        for ch in self.channels:
            ch.lost_state()
        self.check_identity()
        try:
            for n in range(CHANNELS):
                self._exchange(f"dds a {n} 0")
            for ch in self.channels:
                self._exchange(ch.frequency_command())
        except DeviceError:
            self._close()           # half set up: start again next time
            raise

    def connect(self) -> None:
        self._start()
        self.connected = True

    def disconnect(self) -> None:
        self._close()
        self.connected = False

    def status(self) -> dict[str, Any]:
        if self._io is None:
            self._start()
        else:
            self._exchange("BoardId Serial")
        return {"connected": True}


class OctalChannel(LightModulatorChannel):
    def __init__(self, name: str, role: str = "", controller: OctalAotf | None = None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self.controller = controller
        self._n, self._max = int(settings["channel"]), int(settings["max_power"])
        if not 0 <= self._n < CHANNELS or not 0 < self._max <= 16383:
            raise DeviceError(f"{name}: channel or max_power out of range")
        self._percent, self._on = 0.0, False
        controller.channels.append(self)

    def frequency_command(self) -> str:
        return f"dds f {self._n} {float(self.settings['frequency_mhz']):.4f}"

    def lost_state(self) -> None:
        self._on = False

    def wavelength_nm(self) -> float:
        return float(self.settings["wavelength_nm"])

    def get_power_percent(self) -> float:
        return self._percent

    def _send(self, percent: float) -> None:
        self.controller.ask(f"dds a {self._n} {round(self._max * percent / 100)}")

    def set_power_percent(self, value: float) -> float:
        if not 0 <= value <= 100:
            raise DeviceError(f"{self.name}: {value} % outside 0..100")
        if self._on:
            self._send(value)
        self._percent = float(value)
        return self._percent

    def get_on(self) -> bool:
        return self._on

    def set_on(self, on: bool) -> None:
        self._send(self._percent if on else 0)
        self._on = bool(on)


register("gh.octal_aotf", OctalAotf)
register("gh.octal_aotf.channel", OctalChannel)
