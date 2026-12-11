import json
from pathlib import Path

import pytest

from microscope_core.config.loader import load_config
from microscope_core.server.hardware import Hardware
from system_2d import FACTORY_CONFIG

INSTRUMENT = {"id": "11111111-1111-1111-1111-111111111111", "code": "sd99", "name": "2D test"}
USER = {"id": "22222222-2222-2222-2222-222222222222", "code": "ab123", "name": "Test User"}


@pytest.fixture
def config(tmp_path):
    over = {"system": {"state_dir": str(tmp_path / "state"), "heartbeat_s": 0.2},
            "devices": {"camera": {"settings": {"sensor_pixels": [64, 64], "time_scale": 0.01}}}}
    return load_config(FACTORY_CONFIG, simulate=True, overrides=over)


@pytest.fixture
def hw(config):
    h = Hardware(config)
    h.start()
    yield h
    h.stop()


@pytest.fixture
def identity(tmp_path):
    data_root = tmp_path / "ImageData"
    return lambda: ({**INSTRUMENT, "data_root": str(data_root)}, USER)


def read_json(p: Path):
    return json.loads(Path(p).read_text(encoding="utf-8"))
