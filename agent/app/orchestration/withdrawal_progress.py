"""Bounded remaining quantities for confirmed, partially fulfilled withdrawals.

Counts come from terminal Node transfer receipts, never from model prose or from
assuming that every new inventory item was withdrawn. Unknown transfers block.
"""
from __future__ import annotations

import copy
import json
from typing import Annotated

from pydantic import Field
from skills.withdraw_items import WithdrawItems, WithdrawParameters

from ..execution.manager import ExecutionError
from .checkpoints import _counts
from .models import StrictModel


class ProgressError(Exception):
    def __init__(self, code: str):
        self.code = code


class WithdrawalTarget(StrictModel):
    item_name: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=64)
    requested: int = Field(ge=1, le=4096)
    taken: int = Field(ge=0, le=4096)


class WithdrawalProgress(StrictModel):
    version: int = Field(ge=1, le=1)
    dimension: str = Field(min_length=1, max_length=100)
    targets: list[WithdrawalTarget] = Field(min_length=1, max_length=8)
    baseline_inventory: dict[str, Annotated[int, Field(ge=0)]] = Field(max_length=128)
    last_operation_id: str = Field(min_length=1, max_length=180)
    revision: int = Field(ge=1)


def has_withdrawal_progress(entry: dict) -> bool:
    return (entry.get("kind") == "skill" and entry.get("name") == "withdraw_items"
            and "withdrawal_progress" in entry and entry.get("withdrawal_retired") is not True)


def progress_value(entry: dict) -> WithdrawalProgress:
    try:
        value = WithdrawalProgress.model_validate(entry["withdrawal_progress"])
        if (len({target.item_name for target in value.targets}) != len(value.targets)
                or any(target.taken > target.requested for target in value.targets)
                or len(json.dumps(value.model_dump(), ensure_ascii=False)) > 6000):
            raise ValueError("invalid progress")
        return value
    except (KeyError, TypeError, ValueError):
        raise ProgressError("WITHDRAW_PROGRESS_INVALID") from None


def expected_inventory(value: WithdrawalProgress) -> dict[str, int]:
    expected = dict(value.baseline_inventory)
    for target in value.targets:
        expected[target.item_name] = expected.get(target.item_name, 0) + target.taken
    return {name: count for name, count in expected.items() if count}


def check_inventory(value: WithdrawalProgress, snapshot: dict) -> None:
    try:
        current = {name: count for name, count in _counts(snapshot, value.dimension).items() if count}
        if current != expected_inventory(value):
            raise ProgressError("WITHDRAW_INVENTORY_CHANGED")
    except (ExecutionError, TypeError, ValueError, AttributeError):
        raise ProgressError("WITHDRAW_INVENTORY_CHANGED") from None


def summary(value: WithdrawalProgress) -> list[dict]:
    return [{"item_name": target.item_name, "requested": target.requested, "taken": target.taken,
             "remaining": target.requested - target.taken} for target in value.targets]


def verify_completed_progress(value: WithdrawalProgress, snapshot: dict) -> bool:
    """Recheck the original additional-quantity goal with the real Skill verifier."""
    if any(target.taken != target.requested for target in value.targets):
        return False
    try:
        check_inventory(value, snapshot)
        parameters = WithdrawParameters(items=[{"item_name": target.item_name, "count": target.requested}
                                               for target in value.targets])
        before = {"availability": {"inventory": "available"}, "player": {"dimension": value.dimension},
                  "inventory": [{"name": name, "count": count} for name, count in value.baseline_inventory.items()]}
        data = {"dimension": value.dimension, "requests": [
            {"item_name": target.item_name, "requested": target.requested} for target in value.targets]}
        verification = WithdrawItems(None, "").verify(parameters, data, before, snapshot)
        return ({check.criterion for check in verification.checks} == set(WithdrawItems.success_criteria)
                and all(check.passed for check in verification.checks))
    except (ProgressError, ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        return False


def withdrawal_receipt(result: dict, arguments: dict) -> dict | None:
    """Extract confirmed transfers and their exact inventory/count evidence."""
    try:
        params = WithdrawParameters.model_validate(arguments)
        envelope, error = result["data"], result.get("error") or {}
        complete = result.get("success") is True and envelope["status"] == "completed" and not error
        shortage = result.get("success") is False and envelope["status"] == "failed" and error.get("code") == "ITEMS_INSUFFICIENT"
        if result.get("tool") != "execute_skill" or envelope["skill"] != "withdraw_items" or not (complete or shortage):
            return None
        details, steps = envelope["data"], envelope["steps"]
        requests = details["requests"]
        if (not isinstance(steps, list) or not 1 <= len(steps) <= 192 or not isinstance(requests, list)
                or len(requests) != len(params.items)):
            return None
        targets = []
        for actual, requested in zip(requests, params.items):
            if (not isinstance(actual.get("item_name"), str) or type(actual.get("requested")) is not int
                    or actual["requested"] != requested.count or type(actual.get("initial")) is not int
                    or actual["initial"] < 0):
                return None
            targets.append({"item_name": actual["item_name"], "query": requested.item_name,
                            "requested": requested.count, "taken": 0})
        names = {target["item_name"] for target in targets}
        if len(names) != len(targets):
            return None
        taken = dict.fromkeys(names, 0)
        baseline = running = None
        pending: set[int] = set()
        identities: set[str] = set()
        for step in steps:
            identity, name, raw = step["request_id"], step["tool"], step["result"]
            if (not isinstance(identity, str) or not 1 <= len(identity) <= 180 or identity in identities
                    or name not in WithdrawItems.required_tools or not isinstance(raw, dict)):
                return None
            identities.add(identity)
            data, node_error = raw.get("data") or {}, raw.get("error") or {}
            if raw.get("success") is not True:
                if (step.get("status") not in {"failed", "rejected"} or node_error.get("code") not in {
                        "INSUFFICIENT_ITEMS", "NO_SPACE", "OUT_OF_RANGE", "CHUNK_UNAVAILABLE",
                        "NO_LINE_OF_SIGHT", "CONTAINER_CHANGED", "WRONG_BLOCK"}):
                    return None
                continue
            status = data.get("status", "completed")
            if node_error or step.get("status") != status:
                return None
            if status == "pending":
                movement_id = data["movement"]["taskId"]
                if type(movement_id) is not int or name not in {"goto_position", "get_movement_task"}:
                    return None
                pending.add(movement_id)
                continue
            if status != "completed":
                return None
            if name == "get_movement_task":
                movement_id = step["arguments"]["task_id"]
                if movement_id not in pending or data["movement"]["taskId"] != movement_id:
                    return None
                pending.remove(movement_id)
            if name != "transfer_item":
                continue
            args = step["arguments"]
            item, moved = args["item_name"], data["inventoryDelta"]
            if (args.get("direction") != "withdraw" or item not in names or data.get("item") != item
                    or not isinstance(args.get("expected_container_id"), str) or not args["expected_container_id"]
                    or type(args.get("count")) is not int or type(moved) is not int or not 1 <= moved <= args["count"]
                    or any(type(data.get(key)) is not int for key in (
                        "containerDelta", "moved", "inventoryBefore", "inventoryAfter", "containerBefore", "containerAfter"))
                    or data["moved"] != moved or data["containerDelta"] != -moved
                    or data["inventoryAfter"] - data["inventoryBefore"] != moved
                    or data["containerAfter"] - data["containerBefore"] != -moved
                    or data["containerAfter"] < 0):
                return None
            before = {name: count for name, count in _counts(step["before"], details["dimension"]).items() if count}
            if data["inventoryBefore"] != before.get(item, 0) or running is not None and before != running:
                return None
            if baseline is None:
                baseline = before
                if any(baseline.get(request["item_name"], 0) != request["initial"] for request in requests):
                    return None
            taken[item] += moved
            running = dict(before)
            running[item] = running.get(item, 0) + moved
        if pending:
            return None
        for target in targets:
            target["taken"] = taken[target["item_name"]]
            if target["taken"] > target["requested"] or complete and target["taken"] != target["requested"]:
                return None
        if complete and (envelope.get("verification") or {}).get("verified") is not True:
            return None
        receipt = {"dimension": details["dimension"], "targets": targets, "before": baseline, "after": running}
        return receipt if len(json.dumps(receipt, ensure_ascii=False)) <= 6500 else None
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        return None


def start_progress(receipt: dict, operation_id: str) -> dict | None:
    if (not receipt or receipt["before"] is None or not any(target["taken"] for target in receipt["targets"])
            or all(target["taken"] == target["requested"] for target in receipt["targets"])):
        return None
    entry = {"withdrawal_progress": {"version": 1, "dimension": receipt["dimension"],
             "targets": copy.deepcopy(receipt["targets"]), "baseline_inventory": dict(receipt["before"]),
             "last_operation_id": operation_id, "revision": 1}}
    try:
        return progress_value(entry).model_dump()
    except ProgressError:
        return None


def remaining_arguments(value: WithdrawalProgress, arguments: dict, canonical: list[str]) -> dict:
    params = WithdrawParameters.model_validate(arguments)
    if len(canonical) != len(params.items) or len(set(canonical)) != len(canonical):
        raise ProgressError("WITHDRAW_TARGET_CHANGED")
    targets = {target.item_name: target for target in value.targets}
    items = []
    for request, name in zip(params.items, canonical):
        target = targets.get(name)
        if target is None:
            raise ProgressError("WITHDRAW_TARGET_CHANGED")
        remaining = target.requested - target.taken
        if remaining == 0:
            continue
        if request.count == target.requested:
            amount = remaining
        elif request.count <= remaining:
            amount = request.count
        else:
            raise ProgressError("WITHDRAW_COUNT_EXCEEDS_REMAINING")
        items.append({"item_name": name, "count": amount})
    if not items:
        raise ProgressError("WITHDRAW_ALREADY_OBTAINED")
    return {**params.model_dump(), "items": items}


def advance_progress(value: WithdrawalProgress, receipt: dict, operation_id: str) -> dict:
    if value.last_operation_id == operation_id:
        return value.model_dump()
    if (not receipt or receipt["dimension"] != value.dimension
            or receipt["before"] is not None and receipt["before"] != expected_inventory(value)):
        raise ProgressError("WITHDRAW_PROGRESS_UNVERIFIABLE")
    updated = value.model_copy(deep=True)
    targets = {target.item_name: target for target in updated.targets}
    for batch in receipt["targets"]:
        target = targets.get(batch["item_name"])
        if target is None or batch["taken"] > target.requested - target.taken:
            raise ProgressError("WITHDRAW_PROGRESS_UNVERIFIABLE")
        target.taken += batch["taken"]
    updated.last_operation_id = operation_id
    updated.revision += 1
    return progress_value({"withdrawal_progress": updated.model_dump()}).model_dump()
