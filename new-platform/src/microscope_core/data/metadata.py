"""Lab metadata v2 (skill lab-imaging-metadata-v2). Never invent new top-level or
camera keys without updating ImageDBviewer docs/database-design.md."""
from __future__ import annotations

import copy
import json
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .atomic import write_json_atomic

SAMPLE_KEYS: dict[str, Any] = {
    "organism": "", "type": "", "preparation": "", "stage": "", "stage_system": "", "genotype": "",
    "mounting": {"holder": "", "sealant": ""}, "probes": [], "buffer": [], "buffer_ph": None,
    "attributes": [], "tags": [], "notes": "", "preset": "",
}

CAPTURE_KEYS = ["exposure_s", "cycles", "frames", "z_steps", "z_step_um", "init_z_um", "line_scan",
                "filter_position", "opm"]


def software_version(repo: Path | None = None) -> str:
    try:
        out = subprocess.run(["git", "describe", "--always", "--dirty"], cwd=repo or Path(__file__).parent,
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def build_metadata(*, image_name: str, acquired_at: datetime, instrument: dict[str, Any],
                   user: dict[str, Any], description: str, capture: dict[str, Any],
                   devices: dict[str, Any], sample: dict[str, Any] | None = None,
                   software: dict[str, str] | None = None, acquisition_id: str | None = None,
                   extra: dict[str, Any] | None = None) -> dict[str, Any]:
    cap = dict.fromkeys(CAPTURE_KEYS)
    cap["line_scan"] = False
    cap.update(capture)
    unknown = set(cap) - set(CAPTURE_KEYS)
    if unknown:
        raise ValueError(f"unknown capture keys {sorted(unknown)}")
    smp = copy.deepcopy(SAMPLE_KEYS)
    smp.update(sample or {})
    md: dict[str, Any] = {
        "schema_version": 2,
        "acquisition_id": acquisition_id or str(uuid.uuid4()),
        "acquired_at": acquired_at.isoformat(timespec="seconds"),
        "software": software or {"name": "microscope-control", "version": software_version()},
        "instrument": {k: instrument[k] for k in ("id", "code", "name")},
        "user": {k: user[k] for k in ("id", "code", "name")},
        "image_name": image_name,
        "description": description,
        "status": "acquiring",
        "capture": cap,
        "devices": devices,
        "sample": smp,
    }
    if extra:
        clash = set(extra) & set(md)
        if clash:
            raise ValueError(f"extra keys clash with the standard: {sorted(clash)}")
        md.update(extra)
    return md


def merge(base: dict, update: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in update.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def update_metadata_file(path: Path, update: dict[str, Any]) -> dict[str, Any]:
    md = merge(json.loads(path.read_text(encoding="utf-8")), update)
    write_json_atomic(path, md)
    return md
