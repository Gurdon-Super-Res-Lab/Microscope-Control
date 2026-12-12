"""Lab acquisition folder layout (skill lab-acquisition-file-layout; ImageDBviewer
docs/database-design.md §5.1 is the source of truth).

<data_root>/<user_code>/<YYYY-MM-DD>/<YYYYMMDD-HHMMSS>_<instrument>/
    <image>.metadata.json, <image>.manifest.json, raw/<image>_0001.<ext> ...
The software makes every name; users never type paths.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

_NAME_OK = re.compile(r"^[a-z0-9_-]+$")


class LayoutError(ValueError):
    pass


@dataclass(frozen=True)
class ImagePaths:
    image_name: str
    folder: Path

    @property
    def metadata(self) -> Path:
        return self.folder / f"{self.image_name}.metadata.json"

    @property
    def manifest(self) -> Path:
        return self.folder / f"{self.image_name}.manifest.json"

    @property
    def raw(self) -> Path:
        return self.folder / "raw"

    def segment(self, index: int, ext: str) -> Path:
        return self.raw / f"{self.image_name}_{index:04d}{ext}"


def check_code(code: str, what: str) -> str:
    if not code or not _NAME_OK.match(code):
        raise LayoutError(f"{what} {code!r} must be lowercase a-z 0-9 - _")
    return code


def plan_image_folder(data_root: str | Path, user_code: str, instrument_code: str,
                      start: datetime) -> ImagePaths:
    """Pick a new, unused image folder. ``start`` is local time with offset."""
    check_code(user_code, "user code")
    check_code(instrument_code, "instrument code")
    if start.tzinfo is None:
        raise LayoutError("start time must carry its UTC offset")
    day = Path(data_root) / user_code / start.strftime("%Y-%m-%d")
    base = f"{start.strftime('%Y%m%d-%H%M%S')}_{instrument_code}"
    name, n = base, 1
    while (day / name).exists():
        n += 1
        name = f"{base}_{n}"
    return ImagePaths(name, day / name)


# -- instrument and user files (C:\ProgramData\LabImageCatalog) --------------------------

def load_instrument(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        raise LayoutError(f"instrument config {path} missing: refusing to acquire")
    data = json.loads(path.read_text(encoding="utf-8-sig"))  # hand-edited: may carry a BOM
    for key in ("id", "code", "name", "data_root"):
        if not data.get(key):
            raise LayoutError(f"{path}: {key!r} missing: refusing to acquire")
    check_code(data["code"], "instrument code")
    return data


def load_active_user(catalog_dir: str | Path) -> dict[str, Any]:
    path = Path(catalog_dir) / "active_user.json"
    if not path.exists():
        raise LayoutError("nobody is logged in: refusing to acquire")
    # Written by the login window (ImageDBviewer sample_entry/users.py, set_active_user):
    # {"user": {"id", "code", "name"}, "lab_group": ..., "logged_in_at": ...}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    user = data.get("user") if isinstance(data, dict) else None
    if not isinstance(user, dict):
        raise LayoutError(f"{path}: no 'user' entry: refusing to acquire")
    for key in ("id", "code", "name"):
        if not user.get(key):
            raise LayoutError(f"{path}: {key!r} missing: refusing to acquire")
    check_code(user["code"], "user code")
    return {"id": user["id"], "code": user["code"], "name": user["name"]}
