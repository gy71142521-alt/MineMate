"""Receipt-backed deposit accounting, with opt-in source-hauling validation."""
from __future__ import annotations

import copy
import json
from typing import Annotated, Literal

from pydantic import Field
from skills.deposit_items import DepositItems, DepositParameters

from ..execution.manager import ExecutionError
from .checkpoints import _counts
from .models import StrictModel
from .withdrawal_progress import ProgressError


class DepositTarget(StrictModel):
    item_name: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=64)
    requested: int = Field(ge=1, le=4096)
    deposited: int = Field(ge=0, le=4096)


class Reception(StrictModel):
    initial_inventory: dict[str, Annotated[int, Field(ge=0)]] = Field(max_length=128)
    end_reason: Literal["player_finished", "timeout"]


class DepositProgress(StrictModel):
    version: Literal[1] = 1
    dimension: str = Field(min_length=1, max_length=100)
    targets: list[DepositTarget] = Field(min_length=1, max_length=8)
    baseline_inventory: dict[str, Annotated[int, Field(ge=0)]] = Field(max_length=128)
    retained: dict[str, Annotated[int, Field(ge=0)]] = Field(max_length=128)
    evidence: list[dict] = Field(max_length=8)
    last_operation_id: str = Field(min_length=1, max_length=180)
    revision: int = Field(ge=1)
    reception: Reception | None = None


def has_deposit_progress(entry: dict) -> bool:
    return (entry.get("kind") == "skill" and entry.get("name") == "deposit_items"
            and "deposit_progress" in entry and entry.get("deposit_retired") is not True)


def _evidence_counts(evidence: list) -> dict[str, int]:
    result = {}
    for entry in evidence:
        name, count = entry["item_name"], entry["count"]
        if (not isinstance(name, str) or name in result or type(count) is not int or count <= 0
                or entry.get("verified") is not True
                or type(entry.get("before")) is not int or entry["before"] < 0
                or type(entry.get("after")) is not int or entry["after"] != entry["before"] + count):
            raise ValueError("invalid container evidence")
        result[name] = count
    return result


def progress_value(entry: dict) -> DepositProgress:
    try:
        value = DepositProgress.model_validate(entry["deposit_progress"])
        names = {target.item_name for target in value.targets}
        evidence = _evidence_counts(value.evidence)
        if value.reception is not None:
            original = value.reception.initial_inventory
            if (any(value.baseline_inventory.get(name, 0) < count for name, count in original.items())
                    or any(t.requested > value.baseline_inventory.get(t.item_name, 0) - original.get(t.item_name, 0)
                           for t in value.targets)):
                raise ValueError("invalid closed reception")
        if (len(names) != len(value.targets) or set(evidence) - names
                or any(target.deposited > target.requested
                       or target.deposited != evidence.get(target.item_name, 0)
                       or value.baseline_inventory.get(target.item_name, 0) < target.requested
                       for target in value.targets)
                or value.retained != {name: max(0, count - next((t.requested for t in value.targets if t.item_name == name), 0))
                                      for name, count in value.baseline_inventory.items()}
                or len(json.dumps(value.model_dump(), ensure_ascii=False)) > 6500):
            raise ValueError("invalid progress")
        return value
    except (KeyError, TypeError, ValueError):
        raise ProgressError("DEPOSIT_PROGRESS_INVALID") from None


def expected_inventory(value: DepositProgress) -> dict[str, int]:
    result = dict(value.baseline_inventory)
    for target in value.targets:
        result[target.item_name] -= target.deposited
    return {name: count for name, count in result.items() if count}


def check_inventory(value: DepositProgress, snapshot: dict) -> None:
    try:
        if {name: count for name, count in _counts(snapshot, value.dimension).items() if count} != expected_inventory(value):
            raise ProgressError("DEPOSIT_INVENTORY_CHANGED")
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        raise ProgressError("DEPOSIT_INVENTORY_CHANGED") from None


def summary(value: DepositProgress) -> list[dict]:
    return [{"item_name": target.item_name, "requested": target.requested, "deposited": target.deposited,
             "remaining": target.requested - target.deposited} for target in value.targets]


def _container_items(data: dict, dimension: str, position: dict | None) -> dict[str, int]:
    if (data.get("inventoryObserved") is not True or data.get("pairingComplete") is not True
            or data.get("dimension") != dimension or not isinstance(data.get("containerId"), str)
            or not data["containerId"] or data.get("truncated") is True
            or type(data.get("capacity")) is not int or data["capacity"] not in {27, 54}
            or position not in data.get("positions", []) or not isinstance(data.get("items"), list)
            or len(data["items"]) > data["capacity"]):
        raise ValueError("invalid container read")
    result, slots = {}, set()
    for item in data["items"]:
        name, count, slot = item["name"], item["count"], item["slot"]
        if (not isinstance(name, str) or type(count) is not int or count <= 0 or type(slot) is not int
                or not 0 <= slot < data["capacity"] or slot in slots):
            raise ValueError("invalid container item")
        slots.add(slot)
        result[name] = result.get(name, 0) + count
    return result


def deposit_receipt(result: dict, arguments: dict, *, hauling: bool = False, receiving: bool = False,
                    continuation: dict | None = None) -> dict | None:
    """Require both terminal transfers and subsequent real container re-reads."""
    try:
        parameters = DepositParameters.model_validate(arguments)
        if hauling and receiving or parameters.mode != ("container" if hauling else "receive" if receiving else "inventory"):
            return None
        envelope, error = result["data"], result.get("error") or {}
        completed = result.get("success") is True and envelope["status"] == "completed" and not error
        partial = result.get("success") is False and envelope["status"] == "failed" and error.get("code") == "DEPOSIT_INCOMPLETE"
        if result.get("tool") != "execute_skill" or envelope["skill"] != "deposit_items" or not (completed or partial):
            return None
        details, steps = envelope["data"], envelope["steps"]
        requests, baseline, retained = details["requests"], details["baseline"], details["retained"]
        receive_initial = baseline if receiving else None
        if receiving:
            if details.get("receive_end_reason") not in {"player_finished", "timeout"}:
                return None
            baseline = details["received_inventory"]
            if (not isinstance(receive_initial, dict) or len(receive_initial) > 128
                    or any(not isinstance(k, str) or type(v) is not int or v < 0 for k, v in receive_initial.items())
                    or not isinstance(baseline, dict)
                    or any(type(baseline.get(k, 0)) is not int or baseline.get(k, 0) < v for k, v in receive_initial.items())):
                return None
        dimension = details["dimension"]
        source_id = details.get("source_id") if hauling else None
        if (details.get("mode") != parameters.mode
                or hauling and (not isinstance(source_id, str) or not source_id)
                or not hauling and details.get("source_id") is not None
                or not isinstance(dimension, str) or not dimension or not isinstance(baseline, dict)
                or len(baseline) > 128 or any(not isinstance(k, str) or type(v) is not int or v < 0 for k, v in baseline.items())
                or not isinstance(requests, list) or not 1 <= len(requests) <= 8
                or parameters.items and len(requests) != len(parameters.items)
                or not isinstance(steps, list) or not 1 <= len(steps) <= 192):
            return None
        targets = []
        for index, actual in enumerate(requests):
            requested = parameters.items[index] if parameters.items else None
            if (not isinstance(actual.get("item_name"), str) or type(actual.get("requested")) is not int
                    or not 1 <= actual["requested"] <= 4096
                    or requested is not None and actual["requested"] != requested.count
                    or not hauling and baseline.get(actual["item_name"], 0) < actual["requested"]
                    or receiving and (actual["requested"] > baseline.get(actual["item_name"], 0) - receive_initial.get(actual["item_name"], 0)
                        or type(actual.get("acquired")) is not int or actual["acquired"] != actual["requested"]
                        or type(actual.get("available")) is not int
                        or actual["available"] != baseline.get(actual["item_name"], 0) - receive_initial.get(actual["item_name"], 0))):
                return None
            targets.append({"item_name": actual["item_name"], "query": requested.item_name if requested else actual["item_name"],
                            "requested": actual["requested"], "deposited": 0, **({"acquired": 0} if hauling else {})})
        names = {target["item_name"] for target in targets}
        if len(names) != len(targets) or retained != (receive_initial if receiving else baseline if hauling else {
                name: count - next((t["requested"] for t in targets if t["item_name"] == name), 0)
                for name, count in baseline.items()}):
            return None
        if receiving and not parameters.items and {t["item_name"]: t["requested"] for t in targets} != {
                name: count - receive_initial.get(name, 0) for name, count in baseline.items()
                if count > receive_initial.get(name, 0)}:
            return None
        initial = {target["item_name"]: target for target in (continuation or {}).get("targets", [])}
        if continuation and (continuation["source_id"] != source_id or continuation["baseline_inventory"] != baseline
                             or continuation["dimension"] != dimension or set(initial) != names):
            return None
        totals = {name: initial.get(name, {}).get("deposited", 0) for name in names}
        acquired = {name: initial.get(name, {}).get("acquired", 0) for name in names}
        running = {name: count for name, count in baseline.items() if count}
        if hauling:
            for name in names:
                running[name] = running.get(name, 0) + acquired[name] - totals[name]
            running = {name: count for name, count in running.items() if count}
        source_initial = copy.deepcopy((continuation or {}).get("source_initial"))
        source_positions = copy.deepcopy((continuation or {}).get("source_positions"))
        opened, dirty, identities, pending = {}, set(), set(), set()
        source_checked = False
        reception_announced = False
        for step in steps:
            name, raw, args, identity = step["tool"], step["result"], step["arguments"], step["request_id"]
            if (not isinstance(identity, str) or not 1 <= len(identity) <= 180 or identity in identities
                    or name not in DepositItems.required_tools or name == "announce_item_receipt" and not receiving or not isinstance(raw, dict)):
                return None
            identities.add(identity)
            data, node_error = raw.get("data") or {}, raw.get("error") or {}
            if raw.get("success") is not True:
                if (step["status"] not in {"failed", "rejected"} or node_error.get("code") not in {
                    "NO_SPACE", "INSUFFICIENT_ITEMS", "OUT_OF_RANGE", "CHUNK_UNAVAILABLE", "NO_LINE_OF_SIGHT",
                    "CONTAINER_CHANGED", "WRONG_BLOCK", "BLOCK_CHANGED"}):
                    return None
                continue
            status = data.get("status", "completed")
            if node_error or step["status"] != status:
                return None
            if status == "pending":
                identity = data["movement"]["taskId"]
                if name not in {"goto_position", "get_movement_task"} or type(identity) is not int:
                    return None
                if name == "get_movement_task" and identity not in pending:
                    return None
                pending.add(identity)
                continue
            if status != "completed":
                return None
            if receiving and name == "announce_item_receipt":
                if (reception_announced or any(totals.values()) or args.get("seconds") != parameters.receive_seconds
                        or _counts(step["before"], dimension) != receive_initial):
                    return None
                reception_announced = True
            if name == "get_movement_task":
                identity = args["task_id"]
                if identity not in pending or data["movement"]["taskId"] != identity:
                    return None
                pending.remove(identity)
            if name == "open_container":
                counts = _container_items(data, dimension, args.get("position"))
                container_id = data["containerId"]
                if hauling and container_id == source_id:
                    if source_initial is None:
                        source_initial, source_positions = dict(counts), copy.deepcopy(data["positions"])
                        if parameters.source_position is not None and parameters.source_position.model_dump() not in source_positions:
                            return None
                        if parameters.source_selection == "new" and (details.get("source_selection") or {}).get("selected_id") != source_id:
                            return None
                        if not parameters.items and {t["item_name"]: t["requested"] for t in targets} != source_initial:
                            return None
                    expected_source = dict(source_initial)
                    for item in names:
                        expected_source[item] = expected_source.get(item, 0) - acquired[item]
                    if (data["positions"] != source_positions
                            or {k: v for k, v in expected_source.items() if v} != counts):
                        return None
                    source_checked = True
                # Any deposit must be observed again before leaving the batch.
                if container_id in dirty and counts != opened[container_id]["counts"]:
                    return None
                dirty.discard(container_id)
                opened[container_id] = {"counts": counts, "positions": data["positions"]}
            if name != "transfer_item":
                continue
            if receiving and not reception_announced:
                return None
            item, container_id = args["item_name"], args.get("expected_container_id")
            if hauling and not source_checked:
                return None
            withdrawing = hauling and args.get("direction") == "withdraw" and container_id == source_id
            if (args.get("direction") != "deposit" and not withdrawing
                    or hauling and not withdrawing and container_id == source_id
                    or item not in names or data.get("item") != item
                    or container_id not in opened or args.get("position") not in opened[container_id]["positions"]
                    or not withdrawing and (type(args.get("retain_count")) is not int or args["retain_count"] != retained.get(item, 0))
                    or withdrawing and "retain_count" in args
                    or any(type(data.get(key)) is not int for key in (
                        "moved", "inventoryDelta", "containerDelta", "inventoryBefore", "inventoryAfter", "containerBefore", "containerAfter"))):
                return None
            moved, counts = data["moved"], opened[container_id]["counts"]
            delta = moved if withdrawing else -moved
            if (type(args.get("count")) is not int or not 1 <= moved <= args["count"]
                    or data["inventoryDelta"] != delta or data["containerDelta"] != -delta
                    or data["inventoryBefore"] != running.get(item, 0)
                    or data["inventoryAfter"] != running.get(item, 0) + delta
                    or data["containerBefore"] != counts.get(item, 0)
                    or data["containerAfter"] != counts.get(item, 0) - delta or data["containerAfter"] < 0
                    or data["inventoryAfter"] < retained.get(item, 0)
                    or {k: v for k, v in _counts(step["before"], dimension).items() if v} != running):
                return None
            running[item] = running.get(item, 0) + delta
            running = {name: count for name, count in running.items() if count}
            if withdrawing:
                acquired[item] += moved
            else:
                totals[item] += moved
                dirty.add(container_id)
            counts[item] = counts.get(item, 0) - delta
            counts = {k: v for k, v in counts.items() if v}
            opened[container_id]["counts"] = counts
            if hauling and any(totals[t["item_name"]] > acquired[t["item_name"]] or acquired[t["item_name"]] > t["requested"] for t in targets):
                return None
        if (dirty or pending or hauling and not source_checked or receiving and not reception_announced
                or {k: v for k, v in details["remaining_inventory"].items() if v} != running):
            return None
        proofs = _evidence_counts(details["evidence"])
        for target in targets:
            target["deposited"] = totals[target["item_name"]]
            if receiving:
                actual = next(r for r in requests if r["item_name"] == target["item_name"])
                if (any(type(actual.get(key)) is not int for key in ("deposited", "held", "remaining"))
                        or actual["deposited"] != target["deposited"]
                        or actual["held"] != target["requested"] - target["deposited"]
                        or actual["remaining"] != target["requested"] - target["deposited"]):
                    return None
            if hauling:
                target["acquired"] = acquired[target["item_name"]]
                actual = next(r for r in requests if r["item_name"] == target["item_name"])
                if (any(type(actual.get(key)) is not int for key in ("acquired", "deposited", "held", "remaining"))
                        or actual["acquired"] != target["acquired"] or actual["deposited"] != target["deposited"]
                        or actual["held"] != target["acquired"] - target["deposited"]
                        or actual["remaining"] != target["requested"] - target["deposited"]):
                    return None
            if (target["deposited"] > target["requested"] or target["deposited"] != proofs.get(target["item_name"], 0)
                    or completed and target["deposited"] != target["requested"]):
                return None
        if set(proofs) - names or completed and (envelope.get("verification") or {}).get("verified") is not True:
            return None
        receipt = {"dimension": dimension, "targets": targets, "before": baseline, "after": running,
                   "retained": retained, "evidence": copy.deepcopy(details["evidence"])}
        if hauling:
            receipt.update(source_id=source_id, source_initial=source_initial, source_positions=source_positions,
                           origin=details["origin"], world_id=details["world_id"])
        if receiving:
            # After the window closes, this is a fixed inventory authorization.
            # Surplus/new items outside that authorization remain protected too.
            receipt["retained"] = {name: count - next((t["requested"] for t in targets if t["item_name"] == name), 0)
                                   for name, count in baseline.items()}
            receipt["reception"] = {"initial_inventory": copy.deepcopy(receive_initial), "end_reason": details["receive_end_reason"]}
        return receipt if len(json.dumps(receipt, ensure_ascii=False)) <= 9000 else None
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        return None


def start_progress(receipt: dict, operation_id: str) -> dict | None:
    if (not receipt or not receipt.get("reception") and not any(target["deposited"] for target in receipt["targets"])
            or all(target["deposited"] == target["requested"] for target in receipt["targets"])):
        return None
    try:
        return progress_value({"deposit_progress": {"version": 1, "dimension": receipt["dimension"],
            "targets": receipt["targets"], "baseline_inventory": receipt["before"], "retained": receipt["retained"],
            "evidence": receipt["evidence"], "last_operation_id": operation_id, "revision": 1,
            "reception": receipt.get("reception")}}).model_dump()
    except ProgressError:
        return None


def remaining_arguments(value: DepositProgress, arguments: dict, canonical: list[str]) -> dict:
    params = DepositParameters.model_validate(arguments)
    if params.mode != "inventory" or len(canonical) != len(params.items) or len(set(canonical)) != len(canonical):
        raise ProgressError("DEPOSIT_TARGET_CHANGED")
    targets = {target.item_name: target for target in value.targets}
    items = []
    for requested, name in zip(params.items, canonical):
        target = targets.get(name)
        if target is None:
            raise ProgressError("DEPOSIT_TARGET_CHANGED")
        remaining = target.requested - target.deposited
        if remaining == 0:
            continue
        amount = remaining if requested.count == target.requested else requested.count
        if amount > remaining:
            raise ProgressError("DEPOSIT_COUNT_EXCEEDS_REMAINING")
        items.append({"item_name": name, "count": amount})
    if not items:
        raise ProgressError("DEPOSIT_ALREADY_STORED")
    return {**params.model_dump(), "items": items}


def advance_progress(value: DepositProgress, receipt: dict, operation_id: str) -> dict:
    if value.last_operation_id == operation_id:
        return value.model_dump()
    if (not receipt or receipt["dimension"] != value.dimension
            or {k: v for k, v in receipt["before"].items() if v} != expected_inventory(value)):
        raise ProgressError("DEPOSIT_PROGRESS_UNVERIFIABLE")
    updated = value.model_copy(deep=True)
    targets = {target.item_name: target for target in updated.targets}
    proofs = {entry["item_name"]: entry for entry in updated.evidence}
    for batch in receipt["targets"]:
        target = targets.get(batch["item_name"])
        if target is None or batch["deposited"] > target.requested - target.deposited:
            raise ProgressError("DEPOSIT_PROGRESS_UNVERIFIABLE")
        target.deposited += batch["deposited"]
    for entry in receipt["evidence"]:
        if entry["item_name"] not in proofs:
            proofs[entry["item_name"]] = copy.deepcopy(entry)
        else:
            for key in ("before", "after", "count"):
                proofs[entry["item_name"]][key] += entry[key]
    updated.evidence = list(proofs.values())
    updated.last_operation_id, updated.revision = operation_id, value.revision + 1
    return progress_value({"deposit_progress": updated.model_dump()}).model_dump()


def verify_completed_progress(value: DepositProgress, snapshot: dict) -> bool:
    if any(target.deposited != target.requested for target in value.targets):
        return False
    try:
        check_inventory(value, snapshot)
        params = DepositParameters(mode="inventory", items=[{"item_name": t.item_name, "count": t.requested} for t in value.targets])
        before = {"player": {"dimension": value.dimension}}
        data = {"dimension": value.dimension, "retained": value.retained, "evidence": value.evidence,
                "requests": [{"item_name": t.item_name, "requested": t.requested, "deposited": t.deposited} for t in value.targets],
                "transfers": [{"item_name": t.item_name, "direction": "deposit", "count": t.deposited} for t in value.targets]}
        verification = DepositItems(None, "").verify(params, data, before, snapshot)
        return ({check.criterion for check in verification.checks} == set(DepositItems.success_criteria)
                and all(check.passed for check in verification.checks))
    except (ProgressError, ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        return False
