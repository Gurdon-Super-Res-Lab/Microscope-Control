"""Hardware server API over ZeroMQ (REQ/REP for commands, PUB for events).

Every client (GUI, Jupyter, MCP server) uses this; none of them touch hardware.
Messages are JSON: {"op": "...", ...} -> {"ok": true, "result": ...} | {"ok": false, "error": "..."}.
Images are not sent here; live view will use a shared-memory ring buffer.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import threading
from typing import Any

import numpy as np
import zmq

from ..config.loader import UserDefaults
from ..experiments.plan import step_types, validate_plan
from ..experiments.runner import Runner
from .hardware import Hardware

log = logging.getLogger(__name__)

DEFAULT_CMD = "tcp://127.0.0.1:5555"
DEFAULT_PUB = "tcp://127.0.0.1:5556"
_FORBIDDEN = {"connect", "disconnect"}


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
                 cmd_addr: str = DEFAULT_CMD, pub_addr: str = DEFAULT_PUB) -> None:
        self.hw, self.runner, self.defaults = hw, runner, defaults
        self.cmd_addr, self.pub_addr = cmd_addr, pub_addr
        self._ctx = zmq.Context.instance()
        self._stop = threading.Event()
        self._pub_lock = threading.Lock()
        self._pub: zmq.Socket | None = None
        runner.listeners.append(self.publish)

    def publish(self, kind: str, data: dict[str, Any]) -> None:
        if self._pub is None:
            return
        with self._pub_lock:
            self._pub.send_multipart([kind.encode(), json.dumps(to_jsonable(data)).encode()])

    def serve_forever(self) -> None:
        rep = self._ctx.socket(zmq.REP)
        rep.bind(self.cmd_addr)
        self._pub = self._ctx.socket(zmq.PUB)
        self._pub.bind(self.pub_addr)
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
            rep.close(0)
            self._pub.close(0)
            self._pub = None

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
                "health": self.hw.health(), "run": self.runner.status(),
                "interrupted_runs": self.runner.interrupted_runs()}

    def op_devices(self) -> list[dict[str, Any]]:
        return [{"name": p.name, "role": p.role, "kind": p.kind} for p in self.hw.proxies.values()]

    def op_snapshot(self) -> dict[str, Any]:
        return self.hw.snapshot()

    def op_call(self, device: str, method: str, args: list | None = None,
                kwargs: dict | None = None) -> Any:
        if method.startswith("_") or method in _FORBIDDEN:
            raise PermissionError(f"method {method!r} not allowed")
        if method == "set_roi" and args and isinstance(args[0], dict):
            from ..devices.interfaces import Roi
            args = [Roi(**args[0])]
        return getattr(self.hw[device], method)(*(args or []), **(kwargs or {}))

    def op_lines(self) -> list[str]:
        return list(self.hw.lines)

    def op_line(self, line: str, on: bool, power_mw: float | None = None,
                percent: float | None = None) -> None:
        if on:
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

    def op_run_pause(self) -> None:
        self.runner.pause()

    def op_run_continue(self) -> None:
        self.runner.resume_paused()

    def op_run_abort(self) -> None:
        self.runner.abort()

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
