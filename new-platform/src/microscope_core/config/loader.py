"""Layered configuration: factory file (in git) + user defaults (resettable)."""
from __future__ import annotations

import copy
import json
import tomllib
from pathlib import Path
from typing import Any

from .schema import SystemConfig
from ..data.atomic import write_json_atomic


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_factory(path: str | Path) -> dict[str, Any]:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def load_config(factory_path: str | Path, simulate: bool | None = None,
                overrides: dict[str, Any] | None = None) -> SystemConfig:
    raw = load_factory(factory_path)
    if overrides:
        raw = deep_merge(raw, overrides)
    if simulate is not None:
        raw.setdefault("system", {})["simulate"] = simulate
    return SystemConfig.model_validate(raw)


class UserDefaults:
    """User-editable defaults on top of the factory ``[defaults]`` table.

    Only keys that exist in the factory defaults can be overridden, so a stale
    user file can never introduce settings the factory config doesn't know."""

    def __init__(self, config: SystemConfig, path: Path | None = None) -> None:
        self.factory = config.defaults
        self.path = path or (config.system.state_dir / config.system.name / "user_defaults.json")
        self._user: dict[str, Any] = {}
        if self.path.exists():
            self._user = json.loads(self.path.read_text(encoding="utf-8"))

    def get(self, key: str) -> Any:
        return self._user.get(key, self.factory[key])

    def all(self) -> dict[str, Any]:
        return {k: self.get(k) for k in self.factory}

    def set(self, key: str, value: Any) -> None:
        if key not in self.factory:
            raise KeyError(f"{key!r} is not a configurable default")
        self._user[key] = value
        self._save()

    def reset(self, key: str | None = None) -> None:
        """Reset one key, or all of them, to the factory value."""
        if key is None:
            self._user.clear()
        else:
            self._user.pop(key, None)
        self._save()

    def _save(self) -> None:
        write_json_atomic(self.path, self._user)
