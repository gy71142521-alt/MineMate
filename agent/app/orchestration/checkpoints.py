"""Compact evidence for rechecking inventory steps on explicit continuation.

Receipts describe historical success, not executable requests. Only current
inventory conditions can be rechecked here; world/container effects are outside
this projection. No game actions or model requests are performed.
"""
from __future__ import annotations

from typing import Literal

from pydantic import Field, ValidationError

from ..execution.manager import ExecutionError, inventory_counts
from ..execution.models import InventoryCheck
from .checks import inventory_matches
from .models import PlanDecision, PlanStep, StrictModel


class InventoryStepReceipt(StrictModel):
    plan_version: int = Field(ge=1)
    step_id: str = Field(pattern=r"^step_[1-8]$")
    skill: Literal["craft_item", "gather_resource"]
    check: InventoryCheck
    before_count: int = Field(ge=0)
    after_count: int = Field(ge=0)
    dimension: str = Field(min_length=1, max_length=100)

    def matches(self, step: PlanStep, version: int) -> bool:
        return (self.plan_version == version and self.step_id == step.step_id
                and self.skill == step.skill and self.check == step.verify_inventory
                and self.after_count >= self.minimum_count())

    def minimum_count(self) -> int:
        return self.check.count + (self.before_count if self.check.mode == "increase" else 0)


def _counts(snapshot: dict, dimension: str) -> dict[str, int]:
    if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("player"), dict)
            or snapshot["player"].get("dimension") != dimension
            or snapshot["player"].get("alive") is not True
            or not isinstance(snapshot.get("availability"), dict)
            or snapshot["availability"].get("player") != "available"
            or not isinstance(snapshot.get("inventory"), list)
            or (snapshot.get("truncated") or {}).get("inventory")):
        raise ExecutionError("INVENTORY_UNAVAILABLE")
    return inventory_counts(snapshot)


def capture_inventory_step(step: PlanStep, version: int, result: dict) -> dict | None:
    """Only a real, newly verified Skill step can produce a receipt."""
    data = result.get("data") or {}
    verification = data.get("verification") or {}
    details = data.get("data") or {}
    if (step.status != "done" or step.skill not in {"craft_item", "gather_resource"}
            or step.verify_inventory is None or result.get("success") is not True
            or data.get("status") != "completed" or data.get("skill") != step.skill
            or verification.get("verified") is not True
            or details.get("item_name") != step.verify_inventory.item):
        return None
    try:
        before, after = verification.get("before"), verification.get("after")
        dimension = after["player"]["dimension"]
        first, last = _counts(before, dimension), _counts(after, dimension)
        if not inventory_matches([step.verify_inventory], before, after):
            return None
        return InventoryStepReceipt(
            plan_version=version, step_id=step.step_id, skill=step.skill,
            check=step.verify_inventory,
            before_count=first.get(step.verify_inventory.item, 0),
            after_count=last.get(step.verify_inventory.item, 0), dimension=dimension,
        ).model_dump()
    except (ExecutionError, ValidationError, KeyError, TypeError, AttributeError):
        return None


def recheck_inventory_steps(plan: PlanDecision, version: int, raw: object,
                            snapshot: dict) -> tuple[dict[str, dict], set[str], list[dict]]:
    """Return bounded receipts, freshly verified IDs, and explicit limitations.

    A changed condition does not erase a historical completed operation or
    authorize repeating it: materials may have been consumed by a later step.
    Legacy/model-only done flags remain unverified.
    """
    parsed: dict[str, InventoryStepReceipt] = {}
    duplicates: set[str] = set()
    for value in raw if isinstance(raw, list) and len(raw) <= 8 else []:
        try:
            receipt = InventoryStepReceipt.model_validate(value)
        except (ValidationError, TypeError, ValueError):
            continue
        if receipt.step_id in parsed:
            duplicates.add(receipt.step_id)
        parsed[receipt.step_id] = receipt
    saved, verified, reports = {}, set(), []
    for step in plan.steps:
        if step.status != "done":
            continue
        receipt = parsed.get(step.step_id)
        report = {"step_id": step.step_id, "skill": step.skill, "status": "unverifiable"}
        if (receipt is not None and step.step_id not in duplicates and receipt.matches(step, version)):
            saved[step.step_id] = receipt.model_dump()
            report.update(item=receipt.check.item, required_count=receipt.minimum_count())
            try:
                current = _counts(snapshot, receipt.dimension).get(receipt.check.item, 0)
                report.update(current_count=current, status="satisfied" if current >= receipt.minimum_count() else "changed")
                if report["status"] == "satisfied":
                    verified.add(step.step_id)
            except (ExecutionError, TypeError, AttributeError):
                pass
        reports.append(report)
    return saved, verified, reports
