"""Experiment runner. Runs inside the hardware server, never in the GUI.

- One run at a time, on its own thread.
- Pause takes effect between steps; abort also stops an acquisition in progress
  (that dataset ends ``complete``, as a deliberate early stop).
- Checkpoints after every step to ``<state_dir>/runs/<run_id>/run.json``. After a crash
  or power cut, ``resume(run_id)`` continues at the first unfinished step; a dataset
  that was mid-write is marked ``aborted`` and its step is run again in a new folder.
- On a step error: all light off, log, then skip the position or abort (plan's choice).
  Three positions failing in a row aborts the run: the hardware is probably down.
- Device health (heartbeat) is checked before every step.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ..data.atomic import write_json_atomic
from ..data.metadata import update_metadata_file
from . import steps as _builtin_steps  # noqa: F401  (registers step types)
from .plan import Experiment, validate_plan

log = logging.getLogger(__name__)

MAX_CONSECUTIVE_POSITION_FAILURES = 3


class RunError(RuntimeError):
    pass


class _Context:
    def __init__(self, runner: "Runner", run: "_Run") -> None:
        self.hw = runner.hw
        self.instrument, self.user = runner.identity()
        self.experiment = run.experiment
        self._runner = runner
        self._run = run

    def stop_requested(self) -> bool:
        return self._run.abort.is_set()

    def event(self, kind: str, **data: Any) -> None:
        self._run.event(kind, **data)

    def progress(self, **data: Any) -> None:
        self._run.step_progress = data
        self._runner._notify("progress", run_id=self._run.id, **data)

    def run_info(self) -> dict[str, Any]:
        return {"run_id": self._run.id, "position_index": self._run.position_index,
                "step_index": self._run.step_index}

    def plan_dict(self) -> dict[str, Any]:
        return self._run.experiment.model_dump()


class _Run:
    def __init__(self, run_id: str, experiment: Experiment, folder: Path) -> None:
        self.id = run_id
        self.experiment = experiment
        self.folder = folder
        self.state = "queued"
        self.position_index = 0
        self.step_index = 0
        self.failed_positions: list[dict[str, Any]] = []
        self.started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        self.finished_at: str | None = None
        self.error: str | None = None
        self.step_progress: dict[str, Any] = {}
        self.pause = threading.Event()
        self.abort = threading.Event()
        self._events = folder / "events.jsonl"

    def event(self, kind: str, **data: Any) -> None:
        rec = {"t": datetime.now().astimezone().isoformat(timespec="milliseconds"), "event": kind, **data}
        with open(self._events, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        log.info("run %s: %s %s", self.id, kind, data)

    def events(self) -> list[dict[str, Any]]:
        if not self._events.exists():
            return []
        return [json.loads(line) for line in self._events.read_text(encoding="utf-8").splitlines() if line]

    def checkpoint(self) -> None:
        write_json_atomic(self.folder / "run.json", {
            "run_id": self.id, "state": self.state, "plan": self.experiment.model_dump(),
            "position_index": self.position_index, "step_index": self.step_index,
            "failed_positions": self.failed_positions, "started_at": self.started_at,
            "finished_at": self.finished_at, "error": self.error})

    def summary(self) -> dict[str, Any]:
        n_pos = max(1, len(self.experiment.positions))
        return {"run_id": self.id, "name": self.experiment.name, "state": self.state,
                "position_index": self.position_index, "positions": n_pos,
                "step_index": self.step_index, "steps": len(self.experiment.per_position),
                "failed_positions": self.failed_positions, "step_progress": self.step_progress,
                "started_at": self.started_at, "finished_at": self.finished_at, "error": self.error}


class Runner:
    def __init__(self, hw: Any, state_dir: Path,
                 identity: Callable[[], tuple[dict[str, Any], dict[str, Any]]],
                 xy_stage: str | None = None, z_stage: str | None = None) -> None:
        self.hw = hw
        self.runs_dir = Path(state_dir) / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.identity = identity
        self.xy_stage = xy_stage
        self.z_stage = z_stage
        self.current: _Run | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.listeners: list[Callable[[str, dict[str, Any]], None]] = []

    # -- public API --------------------------------------------------------------
    def start(self, plan: dict[str, Any] | Experiment) -> str:
        exp = plan if isinstance(plan, Experiment) else validate_plan(plan)
        self.identity()  # refuse now, not at the first acquisition, if nobody is logged in
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        folder = self.runs_dir / run_id
        folder.mkdir(parents=True)
        return self._launch(_Run(run_id, exp, folder))

    def resume(self, run_id: str) -> str:
        """Continue an interrupted run from its last checkpoint."""
        folder = self.runs_dir / run_id
        data = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        if data["state"] in ("finished", "aborted"):
            raise RunError(f"run {run_id} already {data['state']}")
        run = _Run(run_id, validate_plan(data["plan"]), folder)
        run.position_index, run.step_index = data["position_index"], data["step_index"]
        run.failed_positions, run.started_at = data["failed_positions"], data["started_at"]
        self._close_orphan_datasets(run)
        run.event("resumed", position_index=run.position_index, step_index=run.step_index)
        return self._launch(run)

    def interrupted_runs(self) -> list[dict[str, Any]]:
        out = []
        for f in sorted(self.runs_dir.glob("*/run.json")):
            data = json.loads(f.read_text(encoding="utf-8"))
            if data["state"] in ("queued", "running", "paused", "stopping") and \
                    not (self.current and self.current.id == data["run_id"]):
                out.append({k: data[k] for k in ("run_id", "state", "position_index", "step_index")})
        return out

    def pause(self) -> None:
        if self.current:
            self.current.pause.set()

    def resume_paused(self) -> None:
        if self.current:
            self.current.pause.clear()

    def abort(self) -> None:
        if self.current:
            self.current.abort.set()
            self.current.pause.clear()

    def status(self) -> dict[str, Any] | None:
        return self.current.summary() if self.current else None

    def wait(self, timeout_s: float | None = None) -> bool:
        if self._thread:
            self._thread.join(timeout_s)
            return not self._thread.is_alive()
        return True

    # -- internals -----------------------------------------------------------------
    def _launch(self, run: _Run) -> str:
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RunError(f"run {self.current.id} is still running")  # type: ignore[union-attr]
            self.current = run
            run.state = "running"
            run.checkpoint()
            self._thread = threading.Thread(target=self._execute, args=(run,), name=f"run:{run.id}",
                                            daemon=True)
            self._thread.start()
        return run.id

    def _notify(self, kind: str, **data: Any) -> None:
        for fn in list(self.listeners):
            try:
                fn(kind, data)
            except Exception:  # noqa: BLE001 - a bad listener must not stop a run
                log.exception("listener failed")

    def _set_state(self, run: _Run, state: str) -> None:
        run.state = state
        run.checkpoint()
        self._notify("state", **run.summary())

    def _execute(self, run: _Run) -> None:
        ctx = _Context(self, run)
        exp = run.experiment
        positions = exp.positions or [None]
        steps = exp.steps()
        consecutive_failures = 0
        run.event("run_started", positions=len(positions), steps=len(steps))
        try:
            while run.position_index < len(positions):
                pos = positions[run.position_index]
                try:
                    if run.step_index == 0 and pos is not None:
                        self._check_health()
                        self._move_to(pos)
                        run.event("at_position", index=run.position_index, name=pos.name)
                    while run.step_index < len(steps):
                        self._wait_if_paused(run)
                        if run.abort.is_set():
                            raise _Aborted()
                        self._check_health()
                        step = steps[run.step_index]
                        run.event("step_started", position=run.position_index, step=run.step_index,
                                  type=step.type)
                        self._notify("step", run_id=run.id, position=run.position_index,
                                     step=run.step_index, type=step.type)
                        step.run(ctx)
                        if run.abort.is_set():
                            raise _Aborted()
                        run.step_index += 1
                        run.checkpoint()
                    consecutive_failures = 0
                except _Aborted:
                    raise
                except Exception as exc:  # noqa: BLE001 - every failure is handled here
                    failed = self.hw.all_light_off()
                    run.event("step_failed", position=run.position_index, step=run.step_index,
                              error=str(exc), trace=traceback.format_exc(), light_off_failed=failed)
                    run.failed_positions.append({"index": run.position_index, "step": run.step_index,
                                                 "error": str(exc)})
                    consecutive_failures += 1
                    if exp.on_error == "abort" or consecutive_failures >= MAX_CONSECUTIVE_POSITION_FAILURES:
                        run.error = f"stopped after error at position {run.position_index}: {exc}"
                        raise _Failed() from exc
                run.position_index += 1
                run.step_index = 0
                run.checkpoint()
            run.finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
            run.event("run_finished", failed_positions=len(run.failed_positions))
            self._set_state(run, "finished")
        except _Aborted:
            self.hw.all_light_off()
            run.finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
            run.event("run_aborted_by_user")
            self._set_state(run, "aborted")
        except _Failed:
            run.finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
            run.event("run_failed", error=run.error)
            self._set_state(run, "failed")
        except BaseException as exc:  # noqa: BLE001 - last line of defence
            self.hw.all_light_off()
            run.error = f"runner crashed: {exc}"
            run.event("runner_crashed", error=str(exc), trace=traceback.format_exc())
            self._set_state(run, "failed")

    def _wait_if_paused(self, run: _Run) -> None:
        if not run.pause.is_set():
            return
        self._set_state(run, "paused")
        run.event("paused")
        while run.pause.is_set() and not run.abort.is_set():
            time.sleep(0.1)
        run.event("resumed_from_pause")
        self._set_state(run, "running")

    def _check_health(self) -> None:
        bad = self.hw.unhealthy()
        if bad:
            raise RunError(f"devices not answering: {', '.join(bad)}")

    def _move_to(self, pos: Any) -> None:
        if not self.xy_stage:
            raise RunError("plan has positions but the system has no XY stage configured")
        self.hw[self.xy_stage].move_to_um(pos.x_um, pos.y_um)
        if pos.z_um is not None and self.z_stage:
            self.hw[self.z_stage].move_to_um(pos.z_um)

    def _close_orphan_datasets(self, run: _Run) -> None:
        started: dict[str, str] = {}
        for ev in run.events():
            if ev["event"] == "acquire_started":
                started[ev["image"]] = ev["folder"]
            elif ev["event"] == "acquire_finished":
                started.pop(ev["image"], None)
        for image, folder in started.items():
            md = Path(folder) / f"{image}.metadata.json"
            if md.exists():
                update_metadata_file(md, {"status": "aborted"})
                run.event("orphan_dataset_marked_aborted", image=image)


class _Aborted(Exception):
    pass


class _Failed(Exception):
    pass
