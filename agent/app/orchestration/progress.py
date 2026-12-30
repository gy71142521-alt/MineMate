"""Read-only, bounded progress views for the current process.

This is an observation surface, not another task executor or resume ledger.
"""
from __future__ import annotations

import copy
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable

from ..intent import redact

logger = logging.getLogger("minemate.orchestration")


@dataclass
class _Entry:
    state: Any
    started_at: float
    updated_at: float
    phase: str = "initializing"
    operation: dict | None = None
    last_result: dict | None = None


class RuntimeProgress:
    def __init__(self, *, api_key: str = "", recent_limit: int = 64,
                 clock: Callable[[], float] = time.time):
        self._active: dict[str, _Entry] = {}
        self._recent: OrderedDict[str, dict] = OrderedDict()
        self._api_key, self._limit, self._clock = api_key, recent_limit, clock

    def begin(self, player: str, state: Any) -> None:
        now = self._clock()
        self._active[player.lower()] = _Entry(state, now, now)

    def phase(self, player: str, state: Any, phase: str, *, kind: str | None = None,
              name: str | None = None) -> None:
        entry = self._active.get(player.lower())
        if entry is None or entry.state is not state:
            return
        operation = {"kind": kind, "name": name} if name else None
        if (entry.phase, entry.operation) == (phase, operation):
            return
        entry.phase, entry.operation, entry.updated_at = phase, operation, self._clock()
        logger.info("[Runtime] 进度 task_id=%s phase=%s operation=%s", state.task_id, phase, name or "-")

    def observe(self, player: str, state: Any, name: str, result: dict) -> None:
        entry = self._active.get(player.lower())
        if entry is None or entry.state is not state:
            return
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        error = result.get("error") if isinstance(result.get("error"), dict) else {}
        entry.last_result = {"name": name, "success": result.get("success") is True,
                             "status": data.get("status"), "error_code": error.get("code")}
        entry.updated_at = self._clock()

    def _snapshot(self, entry: _Entry) -> dict:
        state = entry.state
        plan = state.plan or state.task_decision
        steps = []
        skill_steps = [step for step in plan.steps if step.skill] if plan else []
        for step in plan.steps if plan else []:
            # LLM-provided "done", including restored checkpoints, is not a
            # fresh verification. Only transitions backed by record_step count.
            status = ("done" if step.step_id in state.verified_step_ids else
                      "unverified" if step.status == "done" else step.status)
            steps.append({"step_id": step.step_id, "title": redact(step.title, self._api_key)[:120],
                          "status": status})
        return {
            "task_id": state.task_id, "status": state.task_status, "phase": entry.phase,
            "lifecycle": state.lifecycle.model_dump(),
            "goal": redact(state.goal_text, self._api_key)[:240],
            "plan_version": state.plan_version, "mode": plan.mode if plan else None,
            "started_at": entry.started_at, "updated_at": entry.updated_at,
            "current_operation": entry.operation, "last_result": entry.last_result,
            "steps": steps, "verified_steps": sum(s["status"] == "done" for s in steps),
            "total_steps": len(steps), "tool_calls": state.tool_calls, "model_steps": state.llm_steps,
            "total_skill_steps": len(skill_steps),
            "verified_skill_steps": sum(step.step_id in state.verified_step_ids for step in skill_steps),
            "movement_pending": state.pending, "uncertain": bool(state.uncertain or state.effects_unsettled
                or any(e.get("status") in {"dispatching", "submitted", "unknown"} for e in state.operation_ledger)),
            "waiting_for_player": state.task_status == "waiting_player",
        }

    def view(self, player: str) -> dict:
        key = player.lower()
        entry = self._active.get(key)
        task = self._snapshot(entry) if entry else self._recent.get(key)
        # A caller must never obtain mutable execution objects or mutate the
        # retained terminal view through a returned dictionary.
        return copy.deepcopy({"enabled": True, "active": entry is not None, "task": task})

    def close(self, player: str, state: Any) -> None:
        key = player.lower()
        entry = self._active.get(key)
        if entry is None or entry.state is not state:
            return
        entry.phase, entry.operation, entry.updated_at = "finished", None, self._clock()
        self._recent[key] = copy.deepcopy(self._snapshot(entry))
        self._recent.move_to_end(key)
        self._active.pop(key)
        while len(self._recent) > self._limit:
            self._recent.popitem(last=False)
        logger.info("[Runtime] 进度 task_id=%s status=%s phase=finished", state.task_id, state.task_status)
