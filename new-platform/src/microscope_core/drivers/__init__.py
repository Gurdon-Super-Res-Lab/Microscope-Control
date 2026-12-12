"""Driver registry. A driver name (e.g. ``coherent.obis``) maps to a real class and a
simulated twin with the same interface. Real driver modules register on import."""
from __future__ import annotations

import importlib

from ..devices.interfaces import Device

_REAL: dict[str, type[Device]] = {}
_SIM: dict[str, type[Device]] = {}
#: driver name -> module that registers the real class (imported lazily, so a missing
#: vendor SDK only matters on PCs that use that device).
_REAL_MODULES: dict[str, str] = {
    "thorlabs.fw102c": "microscope_core.drivers.thorlabs_fw102c",
    "thorlabs.ell6": "microscope_core.drivers.thorlabs_elliptec",
    "thorlabs.ell9": "microscope_core.drivers.thorlabs_elliptec",
    "coherent.obis": "microscope_core.drivers.coherent_obis",
    "mpb.vfl": "microscope_core.drivers.mpb_vfl",
    "gh.octal_aotf": "microscope_core.drivers.gh_octal_aotf",
    "gh.octal_aotf.channel": "microscope_core.drivers.gh_octal_aotf",
    "marzhauser.tango": "microscope_core.drivers.marzhauser_tango",
    "mcl.madlib": "microscope_core.drivers.mcl_madlib",
    "crestoptics.sdccb": "microscope_core.drivers.crestoptics_sdccb",
    "crestoptics.sdccb.disk": "microscope_core.drivers.crestoptics_sdccb",
    "crestoptics.sdccb.motor": "microscope_core.drivers.crestoptics_sdccb",
}


def register(name: str, cls: type[Device], simulated: bool = False) -> None:
    (_SIM if simulated else _REAL)[name] = cls


def register_module(name: str, module: str) -> None:
    _REAL_MODULES[name] = module


def driver_class(name: str, simulate: bool) -> type[Device]:
    from . import sim  # noqa: F401  (registers all twins)
    if simulate:
        if name not in _SIM:
            raise KeyError(f"no simulated twin for driver {name!r}")
        return _SIM[name]
    if name not in _REAL and name in _REAL_MODULES:
        importlib.import_module(_REAL_MODULES[name])
    if name not in _REAL:
        raise KeyError(f"driver {name!r} has no real implementation yet (run simulated)")
    return _REAL[name]


def known_drivers() -> dict[str, dict[str, bool]]:
    from . import sim  # noqa: F401
    names = set(_SIM) | set(_REAL) | set(_REAL_MODULES)
    return {n: {"real": n in _REAL or n in _REAL_MODULES, "simulated": n in _SIM} for n in sorted(names)}
