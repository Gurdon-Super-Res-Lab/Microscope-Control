import itertools
import json
import threading
import time
import uuid

import pytest
import zmq

from microscope_core.config.loader import UserDefaults
from microscope_core.experiments.runner import Runner
from microscope_core.server.frames import FrameRing
from microscope_core.server.rpc import Client, HardwareServer

_ports = itertools.count(55800, 10)


@pytest.fixture
def server(hw, tmp_path, identity):
    base = next(_ports)
    addrs = [f"tcp://127.0.0.1:{base + i}" for i in range(3)]
    runner = Runner(hw, tmp_path / "state", identity, xy_stage="xy", z_stage="z")
    srv = HardwareServer(hw, runner, UserDefaults(hw.config, tmp_path / "ud.json"), *addrs,
                         frame_ring=f"mc_test_{uuid.uuid4().hex[:8]}")
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    c = Client(addrs[0], timeout_s=10)
    yield srv, c, addrs
    runner.abort()
    runner.wait(10)
    c.close()
    srv.stop()
    t.join(5)


def test_rpc_roundtrip(server):
    srv, c, _ = server
    assert c.request("ping") == "pong"
    assert c.request("state")["simulated"] is True
    c.call("xy", "move_to_um", 10.0, 20.0)
    assert c.call("xy", "get_position_um") == [10.0, 20.0]
    c.request("line", line="488", on=True, power_mw=5)
    assert c.call("laser_488", "get_emission") is True
    assert c.request("all_light_off") == []
    assert "acquire" in c.request("step_types")
    snap = c.call("camera", "snap")
    assert snap["ndarray"] and snap["shape"] == [64, 64]
    with pytest.raises(RuntimeError, match="not allowed"):
        c.call("laser_488", "disconnect")


def test_channels_apply_and_edit(server):
    srv, c, _ = server
    chans = c.request("channels")
    assert "642 DNA-PAINT" in chans
    c.request("channel_apply", name="642 DNA-PAINT")
    assert c.call("aotf_642", "get_on") is True
    assert c.call("filter_wheel", "get_position") == 3
    assert c.call("disk_motor", "get_on") is True
    c.request("channel_save", name="mine", channel={"line": "488", "power_mw": 3,
                                                     "positions": {"filter_wheel": "GFP (525/50)"}})
    c.request("channel_apply", name="mine")
    assert c.call("aotf_642", "get_on") is False   # other lines go off
    assert c.call("laser_488", "get_power_mw") == 3
    with pytest.raises(RuntimeError, match="no position"):
        c.request("channel_save", name="bad", channel={"positions": {"filter_wheel": "Nope"}})
    c.request("channels_reset")
    assert "mine" not in c.request("channels")


def test_urgent_light_off_and_tick_stream(server):
    srv, c, addrs = server
    ctx = zmq.Context.instance()
    sub = ctx.socket(zmq.SUB)
    sub.connect(addrs[1])
    sub.setsockopt(zmq.SUBSCRIBE, b"tick")
    time.sleep(0.3)
    c.request("line", line="405", on=True, power_mw=5)
    urgent = Client(addrs[2], timeout_s=5)
    assert urgent.request("all_light_off") == []
    urgent.close()
    assert c.call("laser_405", "get_emission") is False
    assert sub.poll(3000)
    topic, body = sub.recv_multipart()
    tick = json.loads(body)
    assert set(tick) >= {"health", "light", "stage", "any_light_on"}
    sub.close(0)


def test_live_view_frames_in_shared_memory(server):
    srv, c, _ = server
    info = c.request("live_start", camera="camera")
    ring = FrameRing(info["ring"], create=False)
    deadline = time.time() + 5
    got = None
    while time.time() < deadline and got is None:
        got = ring.latest()
        time.sleep(0.05)
    c.request("live_stop")
    assert got is not None
    number, ts, img = got
    assert img.shape == (64, 64) and number >= 1
    ring.close()


def test_hardware_changes_refused_during_run(server, tmp_path):
    srv, c, _ = server
    plan = {"positions": [{"name": "a", "x_um": 0, "y_um": 0}],
            "per_position": [{"type": "acquire", "camera": "camera", "frames": 100000,
                              "exposure_s": 0.1, "frames_per_segment": 1000}]}
    c.request("run_start", plan=plan)
    time.sleep(0.5)
    with pytest.raises(RuntimeError, match="not allowed during a run"):
        c.call("xy", "move_to_um", 5.0, 5.0)
    assert c.call("xy", "get_position_um") == [0.0, 0.0]   # reading is fine
    st = c.request("run_status")
    assert st["positions"][0]["state"] == "current" and st["eta_run_s"] > 0
    c.request("run_abort")
