import threading

from microscope_core.config.loader import UserDefaults
from microscope_core.experiments.runner import Runner
from microscope_core.server.rpc import Client, HardwareServer


def test_rpc_roundtrip(hw, tmp_path, identity):
    runner = Runner(hw, tmp_path / "state", identity, xy_stage="xy")
    srv = HardwareServer(hw, runner, UserDefaults(hw.config, tmp_path / "ud.json"),
                         "tcp://127.0.0.1:55871", "tcp://127.0.0.1:55872")
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    c = Client("tcp://127.0.0.1:55871", timeout_s=10)
    try:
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
        try:
            c.call("laser_488", "disconnect")
            raise AssertionError("disconnect should be refused")
        except RuntimeError as e:
            assert "not allowed" in str(e)
    finally:
        c.close()
        srv.stop()
        t.join(5)
