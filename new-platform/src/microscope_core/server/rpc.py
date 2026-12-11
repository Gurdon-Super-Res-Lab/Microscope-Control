"""Hardware server API over ZeroMQ.

Sockets (all JSON):
- command (REQ/REP): {"op": "...", ...} -> {"ok": true, "result": ...} | {"ok": false, "error": "..."}
- urgent (REQ/REP, own thread): only "all_light_off" and "ping", answered even while a
  slow command is being served on the command socket.
- events (PUB): topic + JSON. Topics: "state" (run summary), "tick" (devices, light,
  stage, health; sent on change), "log" (run events), "progress", "frame" (a new live
  frame is in shared memory), plus anything steps publish (e.g. "drift", "localisations").

Images never go over the sockets: live frames are in a shared-memory ring (frames.py),
named in the "frame" events and by the "live_info" op.

Every client (GUI, Jupyter, MCP server) uses this; none of them touch hardware.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import threading
import time
from typing import Any

import numpy as np
import zmq

from ..config.loader import UserDefaults
from ..experiments.plan import step_types, validate_plan
from ..experiments.runner import Runner
from .frames import FrameRing
from .hardware import Hardware

log = logging.getLogger(__name__)

DEFAULT_CMD = "tcp://127.0.0.1:5555"
DEFAULT_PUB = "tcp://127.0.0.1:5556"
DEFAULT_URGENT = "tcp://127.0.0.1:5557"
TICK_S = 0.5
LIVE_MAX_FPS = 20
_FORBIDDEN = {"connect", "disconnect"}
#: methods that only read, allowed while a run is in progress
_READ_ONLY = ("get_", "is_", "snapshot", "status", "identity", "limits", "sensor_pixels",
              "position_names", "num_positions", "wavelength", "max_power", "temperature",
              "laser_status", "latest_frame")


def to_jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, np.ndarray):
        return {"ndarray": True, "shape": list(value.shape), "dtype": str(value.dtype),
                "min": float(value.min()) if value.size else None,
                "max": float(value.max()) if value.size else None,
                "mean": float(value.mean()) if value.size else None}
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    return value


class HardwareServer:
    def __init__(self, hw: Hardware, runner: Runner, defaults: UserDefaults,
                 cmd_addr: str = DEFAULT_CMD, pub_addr: str = DEFAULT_PUB,
                 urgent_addr: str = DEFAULT_URGENT, frame_ring: str | None = None) -> None:
        self.hw, self.runner, self.defaults = hw, runner, defaults
        self.cmd_addr, self.pub_addr, self.urgent_addr = cmd_addr, pub_addr, urgent_addr
        self._ctx = zmq.Context.instance()
        self._stop = threading.Event()
        self._pub_lock = threading.Lock()
        self._pub: zmq.Socket | None = None
        self._last_tick: str = ""
        self.ring = FrameRing(frame_ring or f"mc_{hw.config.system.name}_frames")
        self._last_frame_t = 0.0
        self._live_camera: str | None = None
        self._live_stop = threading.Event()
        self._live_thread: threading.Thread | None = None
        runner.listeners.append(self.publish)
        runner.frame_sink = self._offer_frame

    def publish(self, kind: str, data: dict[str, Any]) -> None:
        if self._pub is None:
            return
        with self._pub_lock:
            self._pub.send_multipart([kind.encode(), json.dumps(to_jsonable(data)).encode()])

    # -- background threads ----------------------------------------------------------
    def _serve_urgent(self) -> None:
        sock = self._ctx.socket(zmq.REP)
        sock.bind(self.urgent_addr)
        try:
            while not self._stop.is_set():
                if not sock.poll(200):
                    continue
                try:
                    op = json.loads(sock.recv()).get("op")
                    if op == "all_light_off":
                        reply = {"ok": True, "result": self.hw.all_light_off()}
                    elif op == "ping":
                        reply = {"ok": True, "result": "pong"}
                    else:
                        reply = {"ok": False, "error": "urgent socket only serves all_light_off and ping"}
                except Exception as exc:  # noqa: BLE001
                    reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                sock.send(json.dumps(reply).encode())
        finally:
            sock.close(0)

    def tick_state(self) -> dict[str, Any]:
        """Devices, light, stage and health: what the GUI shows all the time."""
        light = {}
        for name, line in self.hw.lines.items():
            try:
                on = line.laser.get_emission() and (line.modulator is None or line.modulator.get_on())
                light[name] = bool(on)
            except Exception:  # noqa: BLE001
                light[name] = None
        stage: dict[str, Any] = {}
        for key, dev in (("xy", self.runner.xy_stage), ("z", self.runner.z_stage)):
            if dev:
                try:
                    stage[key] = self.hw[dev].get_position_um(timeout_s=2)
                except Exception:  # noqa: BLE001
                    stage[key] = None
        return {"health": {n: {"ok": h["ok"], "last_error": h["last_error"]}
                           for n, h in self.hw.health().items()},
                "light": light, "any_light_on": any(light.values()), "stage": stage,
                "live": self._live_camera, "run_state": (self.runner.status() or {}).get("state")}

    def _tick_loop(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                state = to_jsonable(self.tick_state())
                text = json.dumps(state, sort_keys=True)
                if text != self._last_tick:
                    self._last_tick = text
                    self.publish("tick", state)
            except Exception:  # noqa: BLE001 - the stream must keep going
                log.exception("state tick failed")

    def _offer_frame(self, camera: str, number: int, img: Any) -> None:
        now = time.monotonic()
        if now - self._last_frame_t < 1.0 / LIVE_MAX_FPS:
            return
        self._last_frame_t = now
        slot = self.ring.write(number, img)
        self.publish("frame", {"camera": camera, "frame_number": number, "slot": slot,
                               "ring": self.ring.name, "shape": list(img.shape)})

    def _live_loop(self, camera: str) -> None:
        cam = self.hw[camera]
        try:
            cam.start_sequence(None)
            while not self._live_stop.is_set():
                frames = cam.read_frames(0, 0.5)
                if frames:
                    number, img = frames[-1]
                    self._offer_frame(camera, number, img)
        except Exception as exc:  # noqa: BLE001
            log.error("live view on %s stopped: %s", camera, exc)
            self.publish("log", {"event": "live_failed", "camera": camera, "error": str(exc)})
        finally:
            try:
                cam.stop_sequence()
            except Exception:  # noqa: BLE001
                pass
            self._live_camera = None

    def serve_forever(self) -> None:
        rep = self._ctx.socket(zmq.REP)
        rep.bind(self.cmd_addr)
        self._pub = self._ctx.socket(zmq.PUB)
        self._pub.bind(self.pub_addr)
        threading.Thread(target=self._serve_urgent, name="urgent", daemon=True).start()
        threading.Thread(target=self._tick_loop, name="tick", daemon=True).start()
        poller = zmq.Poller()
        poller.register(rep, zmq.POLLIN)
        log.info("hardware server on %s (events %s)", self.cmd_addr, self.pub_addr)
        try:
            while not self._stop.is_set():
                if not poller.poll(200):
                    continue
                try:
                    req = json.loads(rep.recv())
                    reply = {"ok": True, "result": to_jsonable(self.handle(req))}
                except Exception as exc:  # noqa: BLE001 - errors go back to the client
                    reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                rep.send(json.dumps(reply).encode())
        finally:
            self.op_live_stop()
            rep.close(0)
            with self._pub_lock:
                self._pub.close(0)
                self._pub = None
            self.ring.close(unlink=True)

    def stop(self) -> None:
        self._stop.set()

    # -- operations ------------------------------------------------------------------
    def handle(self, req: dict[str, Any]) -> Any:
        op = req.get("op")
        fn = getattr(self, f"op_{op}", None)
        if fn is None:
            raise ValueError(f"unknown op {op!r}")
        return fn(**{k: v for k, v in req.items() if k != "op"})

    def op_ping(self) -> str:
        return "pong"

    def op_state(self) -> dict[str, Any]:
        return {"system": self.hw.config.system.name, "simulated": self.hw.config.system.simulate,
                **self.tick_state(), "run": self.runner.status(),
                "resumable_runs": self.runner.resumable_runs(),
                "events": {"pub": self.pub_addr, "urgent": self.urgent_addr},
                "frames": {"ring": self.ring.name, "slots": self.ring.slots,
                           "max_pixels": self.ring.max_pixels}}

    def op_devices(self) -> list[dict[str, Any]]:
        return [{"name": p.name, "role": p.role, "kind": p.kind} for p in self.hw.proxies.values()]

    def op_snapshot(self) -> dict[str, Any]:
        return self.hw.snapshot()

    def op_call(self, device: str, method: str, args: list | None = None,
                kwargs: dict | None = None) -> Any:
        if method.startswith("_") or method in _FORBIDDEN:
            raise PermissionError(f"method {method!r} not allowed")
        if self.runner.is_running() and not method.startswith(_READ_ONLY):
            raise PermissionError(f"{device}.{method} changes hardware; not allowed during a run")
        if method == "set_roi" and args and isinstance(args[0], dict):
            from ..devices.interfaces import Roi
            args = [Roi(**args[0])]
        return getattr(self.hw[device], method)(*(args or []), **(kwargs or {}))

    def op_lines(self) -> list[str]:
        return list(self.hw.lines)

    def op_line(self, line: str, on: bool, power_mw: float | None = None,
                percent: float | None = None) -> None:
        if on:
            self._refuse_during_run("switch a line on")
            self.hw.lines[line].turn_on(power_mw=power_mw, percent=percent)
        else:
            self.hw.lines[line].turn_off()

    def op_all_light_off(self) -> list[str]:
        return self.hw.all_light_off()

    def op_step_types(self) -> dict[str, Any]:
        return step_types()

    def op_validate_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        exp = validate_plan(plan)
        return {"valid": True, "estimated_s": sum(s.estimate_s() for s in exp.steps())
                * max(1, len(exp.positions))}

    def op_run_start(self, plan: dict[str, Any]) -> str:
        return self.runner.start(plan)

    def op_disk_check(self, plan: dict[str, Any]) -> dict[str, Any]:
        return self.runner.disk_check(plan)

    def op_run_status(self) -> dict[str, Any] | None:
        return self.runner.status()

    def op_run_pause(self, after: str = "step") -> None:
        self.runner.pause(after)

    def op_run_continue(self) -> None:
        self.runner.resume_paused()

    def op_run_skip_position(self) -> None:
        self.runner.skip_position()

    def op_run_stop(self) -> None:
        """Stop safely; resumable with run_resume."""
        self.runner.stop()

    def op_run_abort(self) -> None:
        self.runner.abort()

    # channels (presets for the whole light path)
    def op_channels(self) -> dict[str, Any]:
        return self.hw.channels.list()

    def op_channel_apply(self, name: str) -> None:
        self._refuse_during_run("apply a channel")
        self.hw.channels.apply(name)

    def op_channel_save(self, name: str, channel: dict[str, Any]) -> None:
        self.hw.channels.save(name, channel)

    def op_channel_delete(self, name: str) -> None:
        self.hw.channels.delete(name)

    def op_channels_reset(self) -> None:
        self.hw.channels.reset()

    # live view
    def op_live_start(self, camera: str) -> dict[str, Any]:
        self._refuse_during_run("start live view")
        self.op_live_stop()
        self._live_stop.clear()
        self._live_camera = camera
        self._live_thread = threading.Thread(target=self._live_loop, args=(camera,), name="live",
                                             daemon=True)
        self._live_thread.start()
        return {"ring": self.ring.name}

    def op_live_stop(self) -> None:
        self._live_stop.set()
        if self._live_thread:
            self._live_thread.join(10)
            self._live_thread = None

    def _refuse_during_run(self, what: str) -> None:
        if self.runner.is_running():
            raise RuntimeError(f"cannot {what} while a run is in progress")

    def op_run_resume(self, run_id: str) -> str:
        return self.runner.resume(run_id)

    def op_defaults(self) -> dict[str, Any]:
        return {"values": self.defaults.all(), "factory": self.defaults.factory}

    def op_defaults_set(self, key: str, value: Any) -> None:
        self.defaults.set(key, value)

    def op_defaults_reset(self, key: str | None = None) -> None:
        self.defaults.reset(key)


class Client:
    """Small synchronous client. One per thread (ZeroMQ REQ sockets are not thread-safe)."""

    def __init__(self, cmd_addr: str = DEFAULT_CMD, timeout_s: float = 60.0) -> None:
        self._ctx = zmq.Context.instance()
        self.cmd_addr = cmd_addr
        self.timeout_ms = int(timeout_s * 1000)
        self._connect()

    def _connect(self) -> None:
        self._sock = self._ctx.socket(zmq.REQ)
        self._sock.setsockopt(zmq.LINGER, 0)
        self._sock.setsockopt(zmq.RCVTIMEO, self.timeout_ms)
        self._sock.connect(self.cmd_addr)

    def request(self, op: str, **kwargs: Any) -> Any:
        try:
            self._sock.send(json.dumps({"op": op, **kwargs}).encode())
            reply = json.loads(self._sock.recv())
        except zmq.Again:
            self._sock.close(0)
            self._connect()  # a REQ socket is stuck after a timeout
            raise TimeoutError(f"hardware server did not answer {op!r}")
        if not reply["ok"]:
            raise RuntimeError(reply["error"])
        return reply["result"]

    def call(self, device: str, method: str, *args: Any, **kwargs: Any) -> Any:
        return self.request("call", device=device, method=method, args=list(args), kwargs=kwargs)

    def close(self) -> None:
        self._sock.close(0)
