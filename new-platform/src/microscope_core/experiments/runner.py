"""Experiment runner. Runs inside the hardware server, never in the GUI.

- One run at a time, on its own thread.
- Controls: pause after the current step or after the current position; skip the
  current position; stop safely (resumable later); abort (final).
  Skip, stop and abort also end an acquisition in progress; that dataset ends
  ``complete`` (a deliberate early stop, as the lab standard says).
- Checkpoints after every step to ``<state_dir>/runs/<run_id>/run.json``. After a crash
  or power cut, ``resume(run_id)`` continues at the first unfinished step; a dataset
  that was mid-write is marked ``aborted`` and its step is run again in a new folder.
- On a step error: all light off, log, then skip the position or abort (plan's choice).
  Three positions failing in a row ends the run: the hardware is probably down.
- Device health (heartbeat) is checked before every step; free disk space before the
  run starts (whole plan) and before every acquisition.
- Everything that happens is published to listeners (GUI, MCP) as events.
"""
from __future__ import annotations

import json
import logging
import shutil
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
from .steps import Acquire

log = logging.getLogger(__name__)

MAX_CONSECUTIVE_POSITION_FAILURES = 3
FINAL_STATES = ("finished", "aborted", "failed")


class RunError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class _Context:
    def __init__(self, runner: "Runner", run: "_Run") -> None:
        self.hw = runner.hw
        self.instrument, self.user = runner.identity()
        self.experiment = run.experiment
        self._runner = runner
        self._run = run

    def stop_requested(self) -> bool:
        """True when the current step should end early (skip, stop or abort)."""
        r = self._run
        return r.abort.is_set() or r.stop.is_set() or r.skip.is_set()

    def event(self, kind: str, **data: Any) -> None:
        self._run.event(kind, **data)

    def publish(self, kind: str, **data: Any) -> None:
        """Stream data that isn't logged, e.g. drift samples or localisation counts."""
        self._runner._notify(kind, run_id=self._run.id, **data)

    def progress(self, **data: Any) -> None:
        self._run.step_progress = data
        self._runner._notify("progress", run_id=self._run.id, **data)

    def frame(self, camera: str, number: int, img: Any) -> None:
        """Offer a frame to live view (the server rate-limits it)."""
        sink = self._runner.frame_sink
        if sink is not None:
            try:
                sink(camera, number, img)
            except Exception:  # noqa: BLE001 - display must never stop an acquisition
                log.exception("frame sink failed")

    def sample(self) -> dict[str, Any]:
        pos = self._run.current_position()
        if pos is not None and pos.sample is not None:
            return pos.sample
        return self.experiment.sample

    def run_info(self) -> dict[str, Any]:
        pos = self._run.current_position()
        return {"run_id": self._run.id, "position_index": self._run.position_index,
                "position_name": pos.name if pos else None, "step_index": self._run.step_index}

    def plan_dict(self) -> dict[str, Any]:
        return self._run.experiment.model_dump()


class _Run:
    def __init__(self, run_id: str, experiment: Experiment, folder: Path,
                 notify: Callable[..., None]) -> None:
        self.id = run_id
        self.experiment = experiment
        self.folder = folder
        self._notify = notify
        self.state = "queued"
        self.position_index = 0
        self.step_index = 0
        self.failed_positions: list[dict[str, Any]] = []
        self.skipped_positions: list[int] = []
        self.position_durations: list[float] = []
        self.position_started: float | None = None
        self.started_at = _now()
        self.finished_at: str | None = None
        self.error: str | None = None
        self.step_progress: dict[str, Any] = {}
        self.pause_mode: str | None = None          # None | "step" | "position"
        self.resume_evt = threading.Event()
        self.skip = threading.Event()
        self.stop = threading.Event()
        self.abort = threading.Event()
        self._events = folder / "events.jsonl"

    def current_position(self):
        p = self.experiment.positions
        return p[self.position_index] if self.position_index < len(p) else None

    def event(self, kind: str, **data: Any) -> None:
        rec = {"t": datetime.now().astimezone().isoformat(timespec="milliseconds"), "event": kind, **data}
        with open(self._events, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        log.info("run %s: %s %s", self.id, kind, data)
        self._notify("log", run_id=self.id, **rec)

    def events(self) -> list[dict[str, Any]]:
        if not self._events.exists():
            return []
        return [json.loads(line) for line in self._events.read_text(encoding="utf-8").splitlines() if line]

    def checkpoint(self) -> None:
        write_json_atomic(self.folder / "run.json", {
            "run_id": self.id, "state": self.state, "plan": self.experiment.model_dump(),
            "position_index": self.position_index, "step_index": self.step_index,
            "failed_positions": self.failed_positions, "skipped_positions": self.skipped_positions,
            "position_durations": self.position_durations, "started_at": self.started_at,
            "finished_at": self.finished_at, "error": self.error})

    # -- progress for the GUI ----------------------------------------------------------
    def estimates(self) -> dict[str, Any]:
        steps = self.experiment.steps()
        planned = sum(s.estimate_s() for s in steps)
        per_pos = (sum(self.position_durations) / len(self.position_durations)
                   if self.position_durations else planned)
        n_pos = max(1, len(self.experiment.positions))
        done_here = sum(s.estimate_s() for s in steps[:self.step_index])
        elapsed_here = time.monotonic() - self.position_started if self.position_started else 0.0
        remaining_here = max(0.0, max(per_pos - elapsed_here, planned - done_here))
        remaining_positions = max(0, n_pos - self.position_index - 1)
        return {"eta_position_s": remaining_here,
                "eta_run_s": remaining_here + remaining_positions * per_pos,
                "position_estimate_s": per_pos}

    def summary(self) -> dict[str, Any]:
        exp = self.experiment
        steps = exp.steps()
        positions = []
        for i, p in enumerate(exp.positions):
            if i in [f["index"] for f in self.failed_positions]:
                st = "failed"
            elif i in self.skipped_positions:
                st = "skipped"
            elif i < self.position_index:
                st = "done"
            elif i == self.position_index and self.state not in FINAL_STATES:
                st = "current"
            else:
                st = "pending"
            positions.append({"index": i, "name": p.name, "state": st,
                              "sample_info": p.sample is not None or bool(exp.sample)})
        step_states = [{"index": i, "type": s.type,
                        "state": "done" if i < self.step_index else
                        ("running" if i == self.step_index and self.state == "running" else "pending")}
                       for i, s in enumerate(steps)]
        return {"run_id": self.id, "name": exp.name, "state": self.state,
                "pause_mode": self.pause_mode, "position_index": self.position_index,
                "positions": positions, "step_index": self.step_index, "steps": step_states,
                "failed_positions": self.failed_positions, "step_progress": self.step_progress,
                "started_at": self.started_at, "finished_at": self.finished_at, "error": self.error,
                **self.estimates()}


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
        self.frame_sink: Callable[[str, int, Any], None] | None = None

    # -- public API --------------------------------------------------------------
    def disk_check(self, plan: dict[str, Any] | Experiment) -> dict[str, Any]:
        """Bytes the plan will write vs free space on the data drive."""
        exp = plan if isinstance(plan, Experiment) else validate_plan(plan)
        instrument, _user = self.identity()
        per_position = 0
        for step in exp.steps():
            if isinstance(step, Acquire):
                roi = self.hw[step.camera].get_roi()
                per_position += step.frames * roi.width * roi.height * 2
        needed = per_position * max(1, len(exp.positions))
        probe = Path(instrument["data_root"])
        while not probe.exists():
            probe = probe.parent
        free = shutil.disk_usage(probe).free
        return {"needed_bytes": needed, "free_bytes": free, "ok": free >= needed * 1.1}

    def start(self, plan: dict[str, Any] | Experiment) -> str:
        exp = plan if isinstance(plan, Experiment) else validate_plan(plan)
        self.identity()  # refuse now, not at the first acquisition, if nobody is logged in
        disk = self.disk_check(exp)
        if not disk["ok"]:
            raise RunError(f"not enough disk space: run needs {disk['needed_bytes'] / 1e9:.1f} GB "
                           f"(+10 %), {disk['free_bytes'] / 1e9:.1f} GB free")
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        folder = self.runs_dir / run_id
        folder.mkdir(parents=True)
        return self._launch(_Run(run_id, exp, folder, self._notify))

    def resume(self, run_id: str) -> str:
        """Continue an interrupted or stopped run from its last checkpoint."""
        folder = self.runs_dir / run_id
        data = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        if data["state"] in FINAL_STATES:
            raise RunError(f"run {run_id} already {data['state']}")
        run = _Run(run_id, validate_plan(data["plan"]), folder, self._notify)
        run.position_index, run.step_index = data["position_index"], data["step_index"]
        run.failed_positions, run.started_at = data["failed_positions"], data["started_at"]
        run.skipped_positions = data.get("skipped_positions", [])
        run.position_durations = data.get("position_durations", [])
        self._close_orphan_datasets(run)
        run.event("resumed", position_index=run.position_index, step_index=run.step_index)
        return self._launch(run)

    def resumable_runs(self) -> list[dict[str, Any]]:
        out = []
        for f in sorted(self.runs_dir.glob("*/run.json")):
            data = json.loads(f.read_text(encoding="utf-8"))
            if data["state"] not in FINAL_STATES and \
                    not (self.current and self.current.id == data["run_id"] and self.is_running()):
                out.append({k: data[k] for k in ("run_id", "state", "position_index", "step_index")})
        return out

    interrupted_runs = resumable_runs

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def pause(self, after: str = "step") -> None:
        """Pause after the current step, or after the current position."""
        if after not in ("step", "position"):
            raise ValueError("after must be 'step' or 'position'")
        if self.current:
            self.current.pause_mode = after
            self.current.resume_evt.clear()
            self._notify("state", **self.current.summary())

    def resume_paused(self) -> None:
        if self.current:
            self.current.pause_mode = None
            self.current.resume_evt.set()

    def skip_position(self) -> None:
        if self.current:
            self.current.skip.set()
            self.current.resume_evt.set()

    def stop(self) -> None:
        """Stop safely; the run can be resumed later at the step it stopped in."""
        if self.current:
            self.current.stop.set()
            self.current.resume_evt.set()

    def abort(self) -> None:
        if self.current:
            self.current.abort.set()
            self.current.resume_evt.set()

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
            if self.is_running():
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

    def _finish(self, run: _Run, state: str, event: str, **data: Any) -> None:
        if state != "stopped":
            run.finished_at = _now()
        run.event(event, **data)
        self._set_state(run, state)

    def _execute(self, run: _Run) -> None:
        ctx = _Context(self, run)
        exp = run.experiment
        positions = exp.positions or [None]
        steps = exp.steps()
        consecutive_failures = 0
        run.event("run_started", positions=len(positions), steps=len(steps))
        self._notify("state", **run.summary())
        try:
            while run.position_index < len(positions):
                pos = positions[run.position_index]
                run.position_started = time.monotonic()
                run.skip.clear()
                try:
                    if run.step_index == 0 and pos is not None:
                        self._check_health()
                        self._move_to(pos)
                        run.event("at_position", index=run.position_index, name=pos.name)
                    while run.step_index < len(steps):
                        self._boundary(run, "step")
                        if run.skip.is_set():
                            raise _Skip()
                        self._check_health()
                        step = steps[run.step_index]
                        run.event("step_started", position=run.position_index, step=run.step_index,
                                  type=step.type)
                        self._notify("state", **run.summary())
                        step.run(ctx)
                        self._raise_if_ended(run)
                        if run.skip.is_set():
                            raise _Skip()
                        run.step_index += 1
                        run.checkpoint()
                    consecutive_failures = 0
                    run.position_durations.append(time.monotonic() - run.position_started)
                except _Skip:
                    self.hw.all_light_off()
                    run.skipped_positions.append(run.position_index)
                    run.event("position_skipped", index=run.position_index)
                except (_Stopped, _Aborted):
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
                if run.position_index < len(positions):
                    self._boundary(run, "position")
            self._finish(run, "finished", "run_finished", failed_positions=len(run.failed_positions))
        except _Stopped:
            self.hw.all_light_off()
            self._finish(run, "stopped", "run_stopped", position_index=run.position_index,
                         step_index=run.step_index)
        except _Aborted:
            self.hw.all_light_off()
            self._finish(run, "aborted", "run_aborted_by_user")
        except _Failed:
            self._finish(run, "failed", "run_failed", error=run.error)
        except BaseException as exc:  # noqa: BLE001 - last line of defence
            self.hw.all_light_off()
            run.error = f"runner crashed: {exc}"
            self._finish(run, "failed", "runner_crashed", error=str(exc), trace=traceback.format_exc())

    def _raise_if_ended(self, run: _Run) -> None:
        if run.abort.is_set():
            raise _Aborted()
        if run.stop.is_set():
            raise _Stopped()

    def _boundary(self, run: _Run, kind: str) -> None:
        """Called between steps ("step") and between positions ("position")."""
        self._raise_if_ended(run)
        if run.pause_mode is None or (kind == "step" and run.pause_mode == "position"):
            return
        self.hw.all_light_off()
        self._set_state(run, "paused")
        run.event("paused", at=kind)
        while not run.resume_evt.wait(0.2):
            pass
        run.resume_evt.clear()
        self._raise_if_ended(run)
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


class _Skip(Exception):
    pass


class _Stopped(Exception):
    pass


class _Aborted(Exception):
    pass


class _Failed(Exception):
    pass
