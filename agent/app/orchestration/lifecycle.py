"""Task lifecycle policy, independent of tools, skills and model wording.

A resumable task is permission to reassess remaining work, never permission to
replay a request. Unknown effects require inspection outside automatic resume.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

StopReason = Literal[
    "completed", "partial", "waiting_player", "waiting_world", "clarification",
    "unsupported", "budget", "timeout", "tool_failure", "model_error",
    "verification_failed", "cancelled", "internal_error", "unknown_result",
]


class Lifecycle(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1] = 1
    state: Literal["running", "completed", "waiting_player", "waiting_world", "paused",
                   "needs_inspection", "failed", "cancelled"] = "running"
    stop_reason: StopReason | None = None
    resume_policy: Literal["continue", "inspect", "none"] = "inspect"
    effects_settled: bool = False


def stopped(reason: StopReason, *, game_goal: bool, unsettled: bool,
            bot_unavailable: bool = False) -> Lifecycle:
    # Cancellation always closes authorization, even if effects need inspection.
    if reason == "cancelled":
        return Lifecycle(state="cancelled", stop_reason=reason, resume_policy="none",
                         effects_settled=not unsettled)
    if unsettled or reason == "unknown_result":
        return Lifecycle(state="needs_inspection", stop_reason="unknown_result",
                         resume_policy="inspect", effects_settled=False)
    if reason == "completed":
        return Lifecycle(state="completed", stop_reason=reason, resume_policy="none", effects_settled=True)
    if not game_goal or reason in {"clarification", "unsupported", "internal_error"}:
        return Lifecycle(state="failed", stop_reason=reason, resume_policy="none", effects_settled=True)
    state = ("waiting_world" if bot_unavailable or reason == "waiting_world" else
             "waiting_player" if reason == "waiting_player" else "paused")
    return Lifecycle(state=state, stop_reason=reason, resume_policy="continue", effects_settled=True)


def resume_policy(checkpoint: dict) -> str:
    """Validate persisted policy; only explicitly safe legacy states are accepted."""
    if "lifecycle" in checkpoint and checkpoint["lifecycle"] is not None:
        try:
            value = Lifecycle.model_validate(checkpoint["lifecycle"])
        except (TypeError, ValueError):
            return "inspect"
        if (value.resume_policy == "continue" and value.effects_settled
                and value.state in {"waiting_player", "waiting_world", "paused"}
                and value.stop_reason not in {None, "completed", "cancelled", "unknown_result",
                                              "clarification", "unsupported", "internal_error"}):
            return "continue"
        return "none" if value.resume_policy == "none" else "inspect"
    return "continue" if checkpoint.get("task_status") in {"waiting_player", "paused"} else "inspect"


def unknown_effects(result: dict, depth: int = 0) -> bool:
    """Preserve unknown nested Skill tool results even if the outer call failed."""
    if not isinstance(result, dict):
        return False
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    error = result.get("error") if isinstance(result.get("error"), dict) else {}
    if data.get("status") in {"uncertain", "cancelled"} or error.get("code") in {
        "TOOL_API_TIMEOUT", "TIMEOUT", "UNCONFIRMED_REQUEST", "UNCONFIRMED_RESULT",
        "NODE_UNAVAILABLE", "INVALID_TOOL_RESPONSE", "EXECUTION_FAILED",
        "SKILL_EXECUTION_FAILED", "INTERRUPTED", "TASK_TIMEOUT", "CANCELLED",
    }:
        return True
    steps = data.get("steps")
    if depth < 4 and isinstance(steps, list):
        return any(unknown_effects(step.get("result"), depth + 1)
                   for step in steps[:192] if isinstance(step, dict))
    return False
