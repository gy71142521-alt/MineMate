"""Strict models for task planning, plan revision and explicit finish."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from ..execution.models import InventoryCheck
from .lifecycle import StopReason


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class PlanStep(StrictModel):
    step_id: str | None = Field(default=None, pattern=r"^step_[1-8]$")
    title: str = Field(min_length=1, max_length=200)
    success_criteria: str = Field(min_length=1, max_length=300)
    status: Literal["pending", "in_progress", "done", "blocked"] = "pending"
    skill: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,63}$")
    verify_inventory: InventoryCheck | None = None
    depends_on: list[str] = Field(default_factory=list, max_length=8)


class Goal(StrictModel):
    kind: Literal["action", "inventory", "query", "conversation", "auto"] = "auto"
    verify_inventory: list[InventoryCheck] = Field(default_factory=list, max_length=8)
    dimension: str | None = Field(default=None, min_length=1, max_length=100)
    required_skill: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,63}$")

    @model_validator(mode="after")
    def inventory_conditions(self):
        if self.kind == "inventory" and not self.verify_inventory:
            raise ValueError("inventory goal needs a measurable condition")
        if len({check.item for check in self.verify_inventory}) != len(self.verify_inventory):
            raise ValueError("combine repeated inventory goals")
        return self


class PlanDecision(StrictModel):
    mode: Literal["direct", "plan"]
    outcome: Goal = Field(default_factory=Goal)
    goal: str | None = Field(default=None, max_length=300)
    steps: list[PlanStep] = Field(default_factory=list, max_length=8)
    reason: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def validate_shape(self):
        if self.mode == "direct":
            if self.steps:
                raise ValueError("direct mode must not contain steps")
        else:
            if not self.goal or not self.goal.strip():
                raise ValueError("plan mode requires a goal")
            if not 1 <= len(self.steps) <= 8:
                raise ValueError("plan mode requires 1-8 steps")
            ids: list[str] = []
            for index, step in enumerate(self.steps):
                step.step_id = step.step_id or f"step_{index + 1}"
                if step.step_id in ids:
                    raise ValueError("plan step IDs must be unique")
                if any(dependency not in ids for dependency in step.depends_on):
                    raise ValueError("plan dependencies must point to earlier steps")
                if not step.depends_on and index:
                    step.depends_on = [ids[-1]]
                ids.append(step.step_id)
        return self


class UpdatePlanArgs(StrictModel):
    outcome: Goal | None = None
    reason: str | None = Field(default=None, max_length=300)
    goal: str | None = Field(default=None, max_length=300)
    steps: list[PlanStep] = Field(min_length=1, max_length=8)


class FinishArgs(StrictModel):
    status: Literal["completed", "partial", "blocked"]
    summary: str = Field(min_length=1, max_length=300)
    remaining: str | None = Field(default=None, max_length=300)
    reason: StopReason | None = None


def plan_validation_errors(error) -> list[dict]:
    """只导出固定字段路径和校验类型，未知字段名及原始值不进入日志/重试。"""
    fields = {"mode", "goal", "steps", "reason", "step_id", "depends_on", "title", "success_criteria", "status",
              "outcome", "skill", "required_skill", "verify_inventory", "kind", "dimension",
              "item", "count"}
    return [{"path": ".".join(str(p) if type(p) is int or p in fields else "*" for p in e["loc"]) or "$",
             "type": e["type"]}
            for e in error.errors(include_input=False, include_context=False, include_url=False)[:8]]
