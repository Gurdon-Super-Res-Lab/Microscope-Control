"""Small serial helper shared by the ASCII drivers.

A cable glitch must not need a restart: any port error closes the port, and the next
call finds it again (by USB serial number) and reopens it.
"""
from __future__ import annotations

import time
from typing import Callable

import serial

from ..config.ports import resolve_port
from ..config.schema import PortSpec
from ..devices.interfaces import DeviceError


class SerialLink:
    def __init__(self, name: str, spec: PortSpec | None, baudrate: int,
                 opener: Callable[[], object] | None = None) -> None:
        if spec is None and opener is None:
            raise DeviceError(f"{name}: no port configured")
        self.name, self.spec, self.baudrate = name, spec, baudrate
        self._opener = opener or self._open_port
        self._s = None

    def _open_port(self):
        return serial.Serial(resolve_port(self.spec), self.baudrate, timeout=0.02, write_timeout=2)

    def open(self) -> None:
        if self._s is None:
            try:
                self._s = self._opener()
            except (OSError, LookupError) as exc:
                raise DeviceError(f"{self.name}: cannot open port: {exc}") from exc

    def close(self) -> None:
        s, self._s = self._s, None
        if s is not None:
            try:
                s.close()
            except OSError:
                pass

    def ask(self, command: str, until: Callable[[bytes], bool], timeout_s: float = 2.0) -> str:
        """Send ``command`` and collect the reply until ``until(reply)`` is true."""
        self.open()
        try:
            self._s.reset_input_buffer()
            if command:
                self._s.write(command.encode("ascii"))
            return self._collect(command, until, timeout_s)
        except OSError as exc:  # serial.SerialException is an OSError
            self.close()
            raise DeviceError(f"{self.name}: serial error: {exc}") from exc

    def _collect(self, command: str, until: Callable[[bytes], bool], timeout_s: float) -> str:
        buf, end = b"", time.monotonic() + timeout_s
        while time.monotonic() < end:
            buf += self._s.read(self._s.in_waiting or 1)
            if until(buf):
                return buf.decode("ascii", "replace")
        raise DeviceError(f"{self.name}: no complete answer to {command!r} in {timeout_s} s (got {buf!r})")
