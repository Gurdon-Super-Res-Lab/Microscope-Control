"""Acquisition writer: enforces the lab write order for every acquisition.

1. check config and free disk; 2. folder + metadata (status acquiring) + empty manifest;
3. segments into raw/, manifest rewritten after each segment is closed;
4. final manifest, status complete/aborted, cycles, end-only values; 5. read-only.
Aborted acquisitions are never deleted.
"""
from __future__ import annotations

import os
import shutil
import stat
from datetime import datetime
from pathlib import Path
from typing import Any

from .atomic import write_json_atomic
from .layout import ImagePaths
from .metadata import update_metadata_file


class DiskSpaceError(OSError):
    pass


def check_free_space(folder: Path, needed_bytes: int, margin: float = 1.1) -> None:
    probe = folder
    while not probe.exists():
        probe = probe.parent
    free = shutil.disk_usage(probe).free
    if free < needed_bytes * margin:
        raise DiskSpaceError(f"need {needed_bytes * margin / 1e9:.1f} GB on {probe}, "
                             f"only {free / 1e9:.1f} GB free")


class AcquisitionWriter:
    def __init__(self, paths: ImagePaths, metadata: dict[str, Any], segments_planned: int,
                 raw_extension: str, needed_bytes: int = 0) -> None:
        self.paths = paths
        self.metadata = metadata
        self.ext = raw_extension
        if needed_bytes:
            check_free_space(paths.folder, needed_bytes)
        self.manifest: dict[str, Any] = {
            "manifest_version": 1, "image_name": paths.image_name,
            "acquisition_id": metadata["acquisition_id"], "segments_planned": segments_planned,
            "files": []}
        self.finished = False

    def start(self) -> None:
        self.paths.raw.mkdir(parents=True, exist_ok=False)
        write_json_atomic(self.paths.metadata, self.metadata)
        write_json_atomic(self.paths.manifest, self.manifest)

    def next_segment_path(self) -> Path:
        return self.paths.segment(len(self.manifest["files"]) + 1, self.ext)

    def segment_closed(self, path: Path, frames: int) -> None:
        """Call only after the file is closed by whoever wrote it."""
        rel = path.relative_to(self.paths.folder).as_posix()
        self.manifest["files"].append({
            "name": rel, "bytes": path.stat().st_size, "frames": int(frames),
            "closed_at": datetime.now().astimezone().isoformat(timespec="seconds")})
        write_json_atomic(self.paths.manifest, self.manifest)

    def finish(self, status: str, end_values: dict[str, Any] | None = None) -> None:
        if self.finished:
            return
        if status not in ("complete", "aborted"):
            raise ValueError(status)
        write_json_atomic(self.paths.manifest, self.manifest)
        update = {"status": status, "capture": {"cycles": len(self.manifest["files"])}}
        if end_values:
            update = {**end_values, **update,
                      "capture": {**end_values.get("capture", {}), **update["capture"]}}
        self.metadata = update_metadata_file(self.paths.metadata, update)
        self._make_read_only()
        self.finished = True

    def _make_read_only(self) -> None:
        targets = [self.paths.metadata, *self.paths.raw.iterdir()]
        for p in targets:
            os.chmod(p, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
