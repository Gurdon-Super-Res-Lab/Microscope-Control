"""Mad City Labs Nano-Drive piezo Z stage, through Madlib.dll (64-bit)."""
from __future__ import annotations

import ctypes as C
import time
from typing import Any

from ..devices.interfaces import DeviceError, ZStage
from . import register

DLL = r"C:\Program Files\Mad City Labs\NanoDrive\Madlib.dll"
ERRORS = {-1: "general error", -2: "device error", -3: "not attached", -4: "usage error",
          -5: "not ready", -6: "bad argument", -7: "invalid axis", -8: "invalid handle"}


def load_dll(path: str = DLL):
    try:
        d = C.CDLL(path)
    except OSError as exc:
        raise DeviceError(f"cannot load {path}: {exc}") from exc
    d.MCL_SingleReadN.restype = d.MCL_GetCalibration.restype = C.c_double
    d.MCL_SingleReadN.argtypes = d.MCL_GetCalibration.argtypes = [C.c_uint, C.c_int]
    d.MCL_SingleWriteN.argtypes = [C.c_double, C.c_uint, C.c_int]
    d.MCL_GetSerialNumber.argtypes = d.MCL_ReleaseHandle.argtypes = [C.c_int]
    d.MCL_ReleaseHandle.restype = None
    return d


class Madlib(ZStage):
    def __init__(self, name: str, role: str = "", port=None, dll=None, **settings: Any) -> None:
        super().__init__(name, role, **settings)
        self._axis = int(settings.get("axis", 3))
        lo, hi = settings["limits_um"]
        self._limits = (float(lo), float(hi))
        self._tol = float(settings.get("tolerance_um", 0.05))
        self._d, self._h = dll, 0
        self._target: float | None = None

    def check_identity(self) -> None:
        """Read-only."""
        wanted, found = self.settings.get("expected_serial"), self._d.MCL_GetSerialNumber(self._h)
        if wanted and int(wanted) != found:
            raise DeviceError(f"{self.name}: serial {found}, config says {wanted}")
        travel = self._check(self._d.MCL_GetCalibration(self._axis, self._h))
        if self._limits[0] < 0 or self._limits[1] > travel:
            raise DeviceError(f"{self.name}: limits {self._limits} exceed the stage's 0..{travel:.1f} um")

    def _handle(self) -> int:
        """The open handle; opens the stage again if it was lost."""
        if not self._h:
            if self._d is None:
                self._d = load_dll(self.settings.get("dll_path", DLL))
            self._h = self._d.MCL_InitHandle()
            if not self._h:
                raise DeviceError(f"{self.name}: no Nano-Drive found (is it on, and LabVIEW closed?)")
            try:
                self.check_identity()
            except DeviceError:
                self._release()
                raise
        return self._h

    def _release(self) -> None:
        h, self._h = self._h, 0
        if h:
            self._d.MCL_ReleaseHandle(h)

    def connect(self) -> None:
        self._handle()
        self.connected = True

    def disconnect(self) -> None:
        self._release()
        self.connected = False

    def _check(self, value: float) -> float:
        # positions can read slightly below zero; only the exact error codes are errors
        if value in ERRORS:
            self._release()
            raise DeviceError(f"{self.name}: {ERRORS[value]}")
        return value

    def status(self) -> dict[str, Any]:
        return {"connected": True, "z_um": self.get_position_um()}

    def limits_um(self) -> tuple[float, float]:
        return self._limits

    def get_position_um(self) -> float:
        h = self._handle()
        return self._check(self._d.MCL_SingleReadN(self._axis, h))

    def is_moving(self) -> bool:
        return self._target is not None and abs(self.get_position_um() - self._target) > self._tol

    def move_to_um(self, z: float, wait: bool = True) -> float:
        if not self._limits[0] <= z <= self._limits[1]:
            raise DeviceError(f"{self.name}: {z} um outside {self._limits}")
        h = self._handle()
        self._check(self._d.MCL_SingleWriteN(float(z), self._axis, h))
        self._target = float(z)
        if not wait:
            return z
        end = time.monotonic() + float(self.settings.get("settle_timeout_s", 3.0))
        while self.is_moving():
            if time.monotonic() > end:
                raise DeviceError(f"{self.name}: asked for {z} um, still at {self.get_position_um():.3f}")
            time.sleep(0.005)
        return self.get_position_um()


register("mcl.madlib", Madlib)
