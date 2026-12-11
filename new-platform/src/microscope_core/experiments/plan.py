"""Experiment plans as data. The GUI, scripts and the MCP server all submit these, so
there is one tested path to the hardware. Plans are validated before they run.

System packages add their own step types with ``register_step``.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str

    #: rough duration estimate for progress display, seconds
    def estimate_s(self) -> float:
        return 0.0

    def run(self, ctx: "Any") -> None:  # implemented by each step (see steps.py)
        raise NotImplementedError


class Position(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    x_um: float
    y_um: float
    z_um: float | None = None
    #: sample section from the lab sample-entry window; overrides the experiment's sample
    sample: dict[str, Any] | None = None


class Experiment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = "experiment"
    description: str = ""
    positions: list[Position] = Field(default_factory=list)
    #: steps run once per position; with no positions they run once where the stage is
    per_position: list[dict[str, Any]]
    on_error: Literal["skip_position", "abort"] = "skip_position"
    sample: dict[str, Any] = Field(default_factory=dict)

    def steps(self) -> list[Step]:
        return [parse_step(s) for s in self.per_position]


_STEP_TYPES: dict[str, type[Step]] = {}


def register_step(cls: type[Step]) -> type[Step]:
    name = cls.model_fields["type"].default
    if not name:
        raise ValueError(f"{cls.__name__} needs a default for 'type'")
    _STEP_TYPES[name] = cls
    return cls


def parse_step(data: dict[str, Any] | Step) -> Step:
    if isinstance(data, Step):
        return data
    kind = data.get("type")
    if kind not in _STEP_TYPES:
        raise ValueError(f"unknown step type {kind!r}; known: {sorted(_STEP_TYPES)}")
    return _STEP_TYPES[kind].model_validate(data)


def step_types() -> dict[str, dict[str, Any]]:
    """JSON schemas of all step types (used by the plan editor and MCP)."""
    return {k: v.model_json_schema() for k, v in sorted(_STEP_TYPES.items())}


def validate_plan(data: dict[str, Any]) -> Experiment:
    exp = Experiment.model_validate(data)
    exp.steps()  # raises on a bad step
    return exp
