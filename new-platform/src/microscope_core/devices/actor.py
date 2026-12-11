"""Device actors: one thread per hardware connection.

Each physical connection (a serial port, a DLL handle, a camera) is owned by one
actor thread. Every call to any device on that connection is queued to that thread,
so drivers never see concurrent calls, and a slow device never blocks another one.

A multi-channel controller (AOTF, spinning-disk box, IX83) is one connection with
several devices; they share the controller's actor.

The actor also runs a heartbeat: when idle it calls ``status()`` on its devices
every ``heartbeat_s``. Failures and call timeouts mark the actor unhealthy, which
the experiment runner checks before every step.
"""
from __future__ import annotations

import logging
import itertools
import queue
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any, Callable

from .interfaces import Device

log = logging.getLogger(__name__)

_STOP = object()


class DeviceTimeout(TimeoutError):
    pass


@dataclass
class Health:
    ok: bool = True
    last_ok: float = field(default_factory=time.time)
    last_error: str = ""
    consecutive_failures: int = 0


class DeviceActor:
    def __init__(self, name: str, devices: list[Device], heartbeat_s: float = 5.0,
                 default_timeout_s: float = 30.0) -> None:
        self.name = name
        self.devices = {d.name: d for d in devices}
        self.heartbeat_s = heartbeat_s
        self.default_timeout_s = default_timeout_s
        self.health = Health()
        # (priority, sequence, item): urgent calls (all light off) jump the queue
        self._queue: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = itertools.count()
        self._thread = threading.Thread(target=self._run, name=f"actor:{name}", daemon=True)
        self._started = False

    # -- lifecycle -------------------------------------------------------------
    def start(self) -> None:
        if not self._started:
            self._started = True
            self._thread.start()
        self.submit(self._connect_all).result(timeout=120)

    def _connect_all(self) -> None:
        for d in self.devices.values():
            d.connect()

    def stop(self, timeout_s: float = 10.0) -> None:
        if not self._started:
            return
        try:
            self.submit(self._disconnect_all).result(timeout=timeout_s)
        except Exception as exc:  # noqa: BLE001 - shutdown must continue
            log.warning("%s: disconnect failed: %s", self.name, exc)
        self._queue.put((2, next(self._seq), _STOP))
        self._thread.join(timeout_s)

    def _disconnect_all(self) -> None:
        for d in self.devices.values():
            try:
                d.safe_state()
            finally:
                d.disconnect()

    # -- calls -----------------------------------------------------------------
    def submit(self, fn: Callable[..., Any], *args: Any, urgent: bool = False, **kwargs: Any) -> Future:
        fut: Future = Future()
        self._queue.put((0 if urgent else 1, next(self._seq), (fut, fn, args, kwargs)))
        return fut

    def call_urgent(self, device: str, method: str, timeout_s: float = 10.0) -> Any:
        """Run ahead of everything already queued (used for all-light-off)."""
        fut = self.submit(getattr(self.devices[device], method), urgent=True)
        return fut.result(timeout=timeout_s)

    def call(self, device: str, method: str, *args: Any, timeout_s: float | None = None,
             **kwargs: Any) -> Any:
        dev = self.devices[device]
        fn = getattr(dev, method)
        fut = self.submit(fn, *args, **kwargs)
        try:
            return fut.result(timeout=timeout_s or self.default_timeout_s)
        except TimeoutError as exc:
            self._mark_failure(f"{device}.{method} timed out")
            raise DeviceTimeout(f"{device}.{method} did not answer in "
                                f"{timeout_s or self.default_timeout_s} s") from exc

    # -- thread ------------------------------------------------------------------
    def _run(self) -> None:
        while True:
            try:
                _prio, _n, item = self._queue.get(timeout=self.heartbeat_s)
            except queue.Empty:
                self._heartbeat()
                continue
            if item is _STOP:
                return
            fut, fn, args, kwargs = item
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(*args, **kwargs))
            except BaseException as exc:  # noqa: BLE001 - reported through the future
                fut.set_exception(exc)

    def _heartbeat(self) -> None:
        try:
            for d in self.devices.values():
                if d.connected:
                    d.status()
        except Exception as exc:  # noqa: BLE001
            self._mark_failure(f"heartbeat: {exc}")
        else:
            self.health.ok = True
            self.health.last_ok = time.time()
            self.health.consecutive_failures = 0

    def _mark_failure(self, message: str) -> None:
        self.health.ok = False
        self.health.last_error = message
        self.health.consecutive_failures += 1
        log.error("%s: %s", self.name, message)


class DeviceProxy:
    """Call a device as if it were local; every call goes through its actor."""

    def __init__(self, actor: DeviceActor, device: Device) -> None:
        self._actor = actor
        self._device = device
        self.name = device.name
        self.role = device.role
        self.kind = device.kind

    @property
    def device_class(self) -> type:
        return type(self._device)

    def __getattr__(self, method: str) -> Callable[..., Any]:
        if method.startswith("_"):
            raise AttributeError(method)
        if not callable(getattr(self._device, method, None)):
            raise AttributeError(f"{self.name} has no method {method}")

        def _call(*args: Any, timeout_s: float | None = None, **kwargs: Any) -> Any:
            return self._actor.call(self.name, method, *args, timeout_s=timeout_s, **kwargs)
        return _call

    def isinstance_of(self, cls: type) -> bool:
        return isinstance(self._device, cls)
