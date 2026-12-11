import json
import os
import stat
import time
from pathlib import Path

import tifffile

from microscope_core.experiments.runner import Runner
from microscope_core.server.hardware import Hardware
from microscope_core.config.loader import load_config
from system_2d import FACTORY_CONFIG

from conftest import read_json

PLAN = {
    "name": "dna-paint test",
    "description": "test run",
    "positions": [{"name": "p1", "x_um": 0, "y_um": 0}, {"name": "p2", "x_um": 100, "y_um": 50}],
    "per_position": [
        {"type": "set_position", "device": "filter_wheel", "name": "Light Red (600/40)"},
        {"type": "set_line", "line": "642", "percent": 40},
        {"type": "acquire", "camera": "camera", "frames": 25, "exposure_s": 0.1, "frames_per_segment": 10},
        {"type": "lines_off"},
    ],
    "sample": {"organism": "Drosophila melanogaster", "preparation": "Fixed"},
}


def make_runner(hw, tmp_path, identity):
    return Runner(hw, tmp_path / "state", identity, xy_stage="xy", z_stage="z")


def image_folders(tmp_path):
    return sorted(p.parent for p in (tmp_path / "ImageData").rglob("*.metadata.json"))


def test_full_run_writes_lab_layout(hw, tmp_path, identity):
    r = make_runner(hw, tmp_path, identity)
    r.start(PLAN)
    assert r.wait(60)
    assert r.status()["state"] == "finished", r.status()
    folders = image_folders(tmp_path)
    assert len(folders) == 2
    f = folders[0]
    name = f.name
    assert f.parent.parent.name == "ab123" and name.endswith("_sd99")
    md = read_json(f / f"{name}.metadata.json")
    man = read_json(f / f"{name}.manifest.json")
    assert md["schema_version"] == 2 and md["status"] == "complete"
    assert md["capture"]["cycles"] == 3 and md["capture"]["frames"] == 10
    assert md["sample"]["organism"] == "Drosophila melanogaster" and md["sample"]["tags"] == []
    assert md["devices"]["cameras"][0]["sensor_temperature_end_c"] == -10.0
    assert [x["frames"] for x in man["files"]] == [10, 10, 5]
    assert man["acquisition_id"] == md["acquisition_id"]
    segs = sorted((f / "raw").iterdir())
    assert [s.name for s in segs] == [f"{name}_000{i}.tif" for i in (1, 2, 3)]
    assert len(tifffile.TiffFile(segs[0]).pages) == 10
    assert not os.stat(segs[0]).st_mode & stat.S_IWRITE  # read-only
    assert not hw["laser_642"].get_emission() or not hw["aotf_642"].get_on()


def test_fault_skips_position_and_turns_light_off(tmp_path, identity):
    over = {"system": {"state_dir": str(tmp_path / "s"), "heartbeat_s": 60},
            "devices": {"camera": {"settings": {"sensor_pixels": [32, 32], "time_scale": 0.01,
                                                "fail_after_calls": 5}}}}
    hw = Hardware(load_config(FACTORY_CONFIG, simulate=True, overrides=over))
    hw.start()
    try:
        r = make_runner(hw, tmp_path, identity)
        r.start(PLAN)
        assert r.wait(60)
        st = r.status()
        assert st["state"] == "finished" and len(st["failed_positions"]) == 2
        assert not hw["aotf_642"].get_on()
        statuses = [read_json(next(f.glob("*.metadata.json")))["status"] for f in image_folders(tmp_path)]
        assert "aborted" in statuses
    finally:
        hw.stop()


def test_abort_ends_dataset_complete(hw, tmp_path, identity):
    plan = dict(PLAN, per_position=[{"type": "acquire", "camera": "camera", "frames": 100000,
                                     "exposure_s": 0.1, "frames_per_segment": 50}])
    r = make_runner(hw, tmp_path, identity)
    r.start(plan)
    time.sleep(1.0)
    r.abort()
    assert r.wait(30)
    assert r.status()["state"] == "aborted"
    folders = image_folders(tmp_path)
    assert len(folders) == 1
    assert read_json(next(folders[0].glob("*.metadata.json")))["status"] == "complete"


def test_resume_after_crash(hw, tmp_path, identity):
    r = make_runner(hw, tmp_path, identity)
    run_id = r.start(PLAN)
    assert r.wait(60)
    # simulate a crash part-way: rewrite the checkpoint as if we died in position 2, step 2
    ckpt = tmp_path / "state" / "runs" / run_id / "run.json"
    data = json.loads(ckpt.read_text())
    data.update(state="running", position_index=1, step_index=2, finished_at=None)
    ckpt.write_text(json.dumps(data))
    r2 = make_runner(hw, tmp_path, identity)
    assert [x["run_id"] for x in r2.interrupted_runs()] == [run_id]
    r2.resume(run_id)
    assert r2.wait(60)
    assert r2.status()["state"] == "finished"
    assert len(image_folders(tmp_path)) == 3   # one extra acquisition for position 2


def test_bad_plan_rejected_before_start(hw, tmp_path, identity):
    import pytest
    r = make_runner(hw, tmp_path, identity)
    with pytest.raises(ValueError):
        r.start(dict(PLAN, per_position=[{"type": "teleport"}]))


def _slow_plan(n_pos=3, frames=30):
    return {"positions": [{"name": f"p{i}", "x_um": i, "y_um": 0} for i in range(n_pos)],
            "per_position": [{"type": "set_channel", "channel": "642 DNA-PAINT"},
                             {"type": "acquire", "camera": "camera", "frames": frames,
                              "exposure_s": 0.1, "frames_per_segment": 1000},
                             {"type": "lines_off"}]}


def _wait_state(r, state, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if (r.status() or {}).get("state") == state:
            return True
        time.sleep(0.02)
    return False


def test_pause_after_position_then_continue(hw, tmp_path, identity):
    r = make_runner(hw, tmp_path, identity)
    r.start(_slow_plan())
    r.pause(after="position")
    assert _wait_state(r, "paused")
    st = r.status()
    assert st["position_index"] == 1 and st["positions"][0]["state"] == "done"
    assert not hw["aotf_642"].get_on()          # light off while paused
    r.resume_paused()
    assert r.wait(60) and r.status()["state"] == "finished"


def test_skip_position(hw, tmp_path, identity):
    r = make_runner(hw, tmp_path, identity)
    r.start(_slow_plan(n_pos=2, frames=100000))
    time.sleep(0.5)
    r.skip_position()
    time.sleep(0.5)
    r.skip_position()
    assert r.wait(30)
    st = r.status()
    assert st["state"] == "finished" and [p["state"] for p in st["positions"]] == ["skipped", "skipped"]


def test_stop_is_resumable(hw, tmp_path, identity):
    r = make_runner(hw, tmp_path, identity)
    run_id = r.start(_slow_plan(n_pos=2, frames=100000))
    time.sleep(0.5)
    r.stop()
    assert r.wait(30) and r.status()["state"] == "stopped"
    assert [x["run_id"] for x in r.resumable_runs()] == [run_id]
    r.resume(run_id)
    time.sleep(0.3)
    r.abort()
    assert r.wait(30) and r.status()["state"] == "aborted"


def test_per_position_sample_and_disk_check(hw, tmp_path, identity):
    plan = dict(PLAN)
    plan["positions"] = [dict(PLAN["positions"][0], sample={"organism": "Homo sapiens"})]
    r = make_runner(hw, tmp_path, identity)
    dc = r.disk_check(plan)
    assert dc["ok"] and dc["needed_bytes"] == 25 * 64 * 64 * 2
    r.start(plan)
    assert r.wait(60)
    md = read_json(next(image_folders(tmp_path)[0].glob("*.metadata.json")))
    assert md["sample"]["organism"] == "Homo sapiens" and md["sample"]["tags"] == []
    assert r.status()["positions"][0]["sample_info"] is True
