import pytest
from pydantic import ValidationError

from microscope_core.config.loader import UserDefaults, load_config
from microscope_core.devices.interfaces import Laser, Roi
from system_2d import FACTORY_CONFIG


def test_factory_config_validates(config):
    assert config.system.name == "sd01"
    assert set(config.lines) == {"405", "488", "546", "560", "642"}


def test_bad_reference_fails_at_load(tmp_path):
    with pytest.raises(ValidationError):
        load_config(FACTORY_CONFIG, overrides={"lines": {"x": {"laser": "nope"}}})


def test_unknown_key_fails_at_load():
    with pytest.raises(ValidationError):
        load_config(FACTORY_CONFIG, overrides={"system": {"heartbeet_s": 1}})


def test_channels_share_controller_actor(hw):
    assert hw["aotf_642"]._actor is hw["aotf_560"]._actor
    assert hw["disk"]._actor is hw["disk_motor"]._actor
    assert hw["laser_405"]._actor is not hw["laser_488"]._actor


def test_line_with_and_without_modulator(hw):
    hw.lines["405"].turn_on(power_mw=20)
    assert hw["laser_405"].get_emission() and hw["laser_405"].get_power_mw() == 20
    hw.lines["642"].turn_on(percent=50)
    assert hw["aotf_642"].get_on() and hw["aotf_642"].get_power_percent() == 50
    hw.lines["642"].turn_off()
    assert not hw["aotf_642"].get_on() and hw["laser_642"].get_emission()
    assert hw.all_light_off() == []
    assert not any(p.get_emission() for p in hw.of_kind(Laser))


def test_power_limit_enforced(hw):
    with pytest.raises(ValueError):
        hw.lines["405"].turn_on(power_mw=5000)


def test_camera_roi_and_metadata_block(hw):
    roi = hw["camera"].set_roi(Roi(1, 1, 30, 30))
    assert roi == Roi(0, 0, 28, 28)
    block = hw.devices_block(recording_camera="camera")
    cam = block["cameras"][0]
    assert cam["role"] == "Primary" and cam["roi"] == {"x": 0, "y": 0, "width": 28, "height": 28}
    assert cam["defect_correction"] is None  # unknown -> null, never guessed
    assert block["stage"]["z_um"] is not None


def test_filter_by_name(hw):
    hw["filter_wheel"].set_position_by_name("SF 577/25")
    assert hw["filter_wheel"].get_position() == 5


def test_user_defaults_reset(config, tmp_path):
    d = UserDefaults(config, tmp_path / "ud.json")
    d.set("exposure_s", 0.05)
    assert UserDefaults(config, tmp_path / "ud.json").get("exposure_s") == 0.05
    d.reset()
    assert d.get("exposure_s") == 0.1
    with pytest.raises(KeyError):
        d.set("not_a_default", 1)


def test_heartbeat_marks_dead_device(tmp_path):
    over = {"system": {"state_dir": str(tmp_path), "heartbeat_s": 0.05},
            "devices": {"laser_488": {"settings": {"fail_after_calls": 0}}}}
    from microscope_core.server.hardware import Hardware
    import time
    h = Hardware(load_config(FACTORY_CONFIG, simulate=True, overrides=over))
    h.start()
    try:
        time.sleep(0.3)
        assert "laser_488" in h.unhealthy()
    finally:
        h.stop()
