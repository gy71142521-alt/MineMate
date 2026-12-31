"""Bounded task-level operation ledger; records evidence, never authorizes replay."""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from .skill_confirmation import craft_supply_probe
from .smelt_confirmation import smelt_load_probe, settled_smelt_load
from .withdrawal_progress import withdrawal_receipt, start_progress, has_withdrawal_progress
from .deposit_progress import deposit_receipt, start_progress as start_deposit_progress, has_deposit_progress
from . import source_haul_progress
from . import work_recovery


MAX_ARGUMENTS_CHARS = 1200
MAX_EVIDENCE_CHARS = 900
MAX_LEDGER_ENTRIES = 32


def begin_operation(operation_id: str, kind: str, name: str, arguments: dict,
                    *, call_id: str | None = None) -> dict:
    """Create a durable pre-dispatch marker with bounded parameter evidence."""
    encoded = json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    entry: dict[str, Any] = {
        "operation_id": operation_id,
        "call_id": call_id,
        "kind": kind,
        "name": name,
        "status": "dispatching",
        "arguments_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "arguments_chars": len(encoded),
        "arguments_truncated": len(encoded) > MAX_ARGUMENTS_CHARS,
    }
    if len(encoded) <= MAX_ARGUMENTS_CHARS:
        entry["arguments"] = copy.deepcopy(arguments)
    return entry


def settle_operation(entry: dict, status: str, result: dict, *, execution_id: str | None = None,
                     building_supplies: bool = False) -> dict:
    if status not in {"submitted", "completed", "failed", "rejected", "unknown"}:
        raise ValueError("invalid ledger status")
    updated = copy.deepcopy(entry)
    updated["status"] = status
    if execution_id:
        updated["execution_id"] = execution_id
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    error = result.get("error") if isinstance(result.get("error"), dict) else {}
    updated["evidence"] = {
        "success": result.get("success") is True,
        "status": data.get("status"),
        "error_code": error.get("code"),
        "verification": compact_verification(data.get("verification")),
        "result_sha256": hashlib.sha256(json.dumps(
            result, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        ).encode("utf-8")).hexdigest(),
    }
    observed = {key: data[key] for key in (
        "verified", "pickupVerified", "actualIncrease", "requestedIncrease", "placed", "count",
        "itemName", "status", "deliveryConfirmed")
        if key in data and type(data[key]) in (str, int, float, bool)}
    if observed:
        updated["evidence"]["observed"] = observed
    if (entry.get("kind") == "tool" and entry.get("name") == "place_block" and status == "completed"
            and isinstance(entry.get("arguments"), dict)
            and isinstance(data.get("position"), dict) and isinstance(data.get("actualBlock"), str)
            and data.get("actualBlock") == entry["arguments"].get("block_name")
            and data.get("position") == entry["arguments"].get("position")):
        updated["world_effect"] = {"position": copy.deepcopy(data["position"]), "name": data["actualBlock"]}
    steps = data.get("steps")
    if isinstance(steps, list):
        request_ids = [step.get("request_id") for step in steps[:32]
                       if isinstance(step, dict) and isinstance(step.get("request_id"), str)]
        if request_ids:
            updated["node_request_ids"] = request_ids
    if entry.get("kind") == "skill" and entry.get("name") == "withdraw_items" and status in {"failed", "completed"}:
        receipt = withdrawal_receipt(result, entry.get("arguments"))
        if receipt is not None:
            updated["withdrawal_receipt"] = receipt
            if status == "failed" and not entry.get("withdrawal_root_id"):
                progress = start_progress(receipt, entry["operation_id"])
                if progress is not None:
                    updated["withdrawal_progress"] = progress
    if entry.get("kind") == "skill" and entry.get("name") == "deposit_items" and status in {"failed", "completed"}:
        receipt = deposit_receipt(result, entry.get("arguments"),
            receiving=isinstance(entry.get("arguments"), dict) and entry["arguments"].get("mode", "receive") == "receive")
        if receipt is not None:
            updated["deposit_receipt"] = receipt
            if status == "failed" and not entry.get("deposit_root_id"):
                progress = start_deposit_progress(receipt, entry["operation_id"])
                if progress is not None:
                    updated["deposit_progress"] = progress
        if not entry.get("source_haul_root_id"):
            receipt = source_haul_progress.receipt(result, entry.get("arguments"))
            if receipt is not None:
                updated["source_haul_receipt"] = receipt
                if status == "failed":
                    progress = source_haul_progress.start_progress(receipt, entry["operation_id"])
                    if progress is not None:
                        updated["source_haul_progress"] = progress
    if status == "unknown":
        updated["evidence"]["requires_inspection"] = True
        if entry.get("kind") == "skill" and entry.get("name") == "craft_item":
            probe = craft_supply_probe(result)
            if probe is not None:
                updated["recovery_probe"] = probe
        elif entry.get("kind") == "skill" and entry.get("name") == "smelt_item":
            probe = smelt_load_probe(result, entry.get("arguments"))
            if probe is not None:
                updated["recovery_probe"] = probe
    if (entry.get("kind") == "skill" and entry.get("name") in work_recovery.WORK_SKILLS
            and status in {"failed", "completed"} and not entry.get("work_root_id")):
        contract = work_recovery.capture(result, entry.get("arguments"))
        empty = (status == "failed" and contract is not None and work_recovery.empty_material_search(result, contract))
        if empty:
            updated["evidence"]["empty_material_search"] = True
        if contract is not None and not (empty and building_supplies and not contract["arguments"].get("block_name")
                                         and not contract["arguments"].get("explore")):
            updated["work_progress"] = contract
        if ((contract is not None and contract["state"] == "inspect") or
                contract is None and work_recovery.spatial_partial_without_proof(result)):
            updated["status"] = "unknown"
            updated["evidence"]["requires_inspection"] = True
    return updated


def compact_verification(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    checks = value.get("checks")
    compact = {"verified": value.get("verified") is True}
    if isinstance(checks, list):
        compact["checks"] = [
            {key: check[key] for key in ("criterion", "passed", "observed") if key in check}
            for check in checks[:8] if isinstance(check, dict)
        ]
    encoded = json.dumps(compact, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(encoded) > MAX_EVIDENCE_CHARS:
        return {"verified": compact["verified"], "checks_truncated": True}
    return compact


def upsert(ledger: list[dict], entry: dict) -> list[dict]:
    result = copy.deepcopy(ledger)
    for index, current in enumerate(result):
        if current.get("operation_id") == entry.get("operation_id"):
            result[index] = copy.deepcopy(entry)
            break
    else:
        result.append(copy.deepcopy(entry))
    if len(result) <= MAX_LEDGER_ENTRIES:
        return result
    unsettled = [item for item in result if item.get("status") in {"dispatching", "submitted", "unknown"}
                 or settled_smelt_load(item) or has_withdrawal_progress(item) or has_deposit_progress(item)
                 or source_haul_progress.has_progress(item) or work_recovery.active(item)
                 or item.get("world_effect") and item.get("world_retired") is not True]
    settled = [item for item in result if item not in unsettled]
    omitted_unsettled = len(unsettled) >= MAX_LEDGER_ENTRIES
    kept = unsettled[-(MAX_LEDGER_ENTRIES - 1 if omitted_unsettled else MAX_LEDGER_ENTRIES):]
    kept = settled[-max(0, MAX_LEDGER_ENTRIES - len(kept) - int(omitted_unsettled)):] + kept
    if omitted_unsettled:
        kept.append({"operation_id": "ledger-truncated", "kind": "system", "name": "ledger_truncated",
                     "status": "unknown", "arguments_truncated": True,
                     "evidence": {"requires_inspection": True, "reason": "unsettled_entries_exceeded_capacity"}})
    return kept[-MAX_LEDGER_ENTRIES:]


def checkpoint_entries(ledger: list[dict]) -> list[dict]:
    """Keep recent operations and all unsettled markers in the task checkpoint."""
    if len(ledger) <= MAX_LEDGER_ENTRIES:
        return copy.deepcopy(ledger)
    bounded: list[dict] = []
    for entry in ledger:
        bounded = upsert(bounded, entry)
    return bounded


def unresolved(ledger: list[dict]) -> list[dict]:
    return [copy.deepcopy(entry) for entry in ledger
            if entry.get("status") in {"dispatching", "submitted", "unknown"}]


def summarize_for_resume(ledger: list[dict]) -> list[dict]:
    return [{key: entry[key] for key in (
        "operation_id", "call_id", "kind", "name", "status", "arguments", "arguments_sha256",
        "arguments_truncated", "execution_id", "evidence") if key in entry}
        for entry in ledger[-MAX_LEDGER_ENTRIES:]]


def reconcile_craft(entry: dict, confirmation: dict, *, preserve_skill_failure: bool = False) -> dict:
    """Resolve only the exact Node craft request covered by strict snapshot proof."""
    updated = copy.deepcopy(entry)
    request_ids = updated.get("node_request_ids", [])
    if confirmation.get("request_id") not in request_ids:
        return updated
    updated["status"] = "completed"
    updated["evidence"] = {
        **(updated.get("evidence") if isinstance(updated.get("evidence"), dict) else {}),
        "verified": True,
        "reconciled_by": "craft_inventory_delta",
        "item_name": confirmation.get("item_name"),
        "before_count": confirmation.get("before_count"),
        "current_count": confirmation.get("current_count"),
        "expected": confirmation.get("expected"),
        "request_id": confirmation.get("request_id"),
    }
    updated["evidence"].pop("requires_inspection", None)
    if preserve_skill_failure and entry.get("kind") == "skill":
        # The craft effect is settled; the original failed Skill is not turned
        # into a successful verification or a completed plan step.
        updated["status"] = "failed"
        updated["evidence"].update(effects_settled=True, skill_completed=False)
    return updated


def reconcile_placed_block(entry: dict, actual: dict) -> dict:
    """Settle a placement only when a fresh exact-coordinate read matches."""
    arguments = entry.get("arguments")
    if (entry.get("kind") != "tool" or entry.get("name") != "place_block"
            or not isinstance(arguments, dict) or not isinstance(arguments.get("position"), dict)
            or actual.get("position") != arguments["position"]
            or actual.get("name") != arguments.get("block_name")):
        return copy.deepcopy(entry)
    updated = copy.deepcopy(entry)
    updated["status"] = "completed"
    updated["world_effect"] = {"position": copy.deepcopy(actual["position"]), "name": actual["name"]}
    updated["evidence"] = {"verified": True, "reconciled_by": "inspect_block",
                           "position": copy.deepcopy(actual["position"]),
                           "actual_block": actual["name"]}
    return updated


def reconcile_furnace_load(entry: dict, current: dict) -> dict:
    """Verify an uncertain furnace insertion from a persisted pre-read and fresh read."""
    args = entry.get("arguments")
    before = entry.get("pre_state")
    if not isinstance(args, dict) or not isinstance(before, dict) or not isinstance(current, dict):
        return copy.deepcopy(entry)
    if args.get("position") is None or current.get("type") != "furnace":
        return copy.deepcopy(entry)
    item_name = args.get("item_name") if entry.get("name") == "furnace_add_input" else args.get("fuel_name")
    requested = args.get("count", 1)
    if not isinstance(item_name, str) or type(requested) is not int or requested < 1:
        return copy.deepcopy(entry)
    slot_name = "input" if entry.get("name") == "furnace_add_input" else "fuel"
    old, now = before.get(slot_name), current.get(slot_name)
    old_count = old.get("count", 0) if isinstance(old, dict) and old.get("name") == item_name else 0
    new_count = now.get("count", 0) if isinstance(now, dict) and now.get("name") == item_name else 0
    # If smelting or fuel consumption changed the slot while offline, this
    # strict delta is inconclusive and the operation remains blocked.
    if new_count - old_count != requested:
        return copy.deepcopy(entry)
    updated = copy.deepcopy(entry)
    updated["status"] = "completed"
    updated["evidence"] = {"verified": True, "reconciled_by": "open_furnace_slot_delta",
                           "slot": slot_name, "item_name": item_name,
                           "before_count": old_count, "current_count": new_count,
                           "requested": requested}
    return updated


def reconcile_container_transfer(entry: dict, current_container: dict, current_inventory: dict) -> dict:
    """Settle an uncertain transfer only from exact, identity-bound opposite deltas."""
    args = entry.get("arguments")
    before = entry.get("pre_state")
    if (entry.get("kind") != "tool" or entry.get("name") != "transfer_item"
            or not isinstance(args, dict) or not isinstance(before, dict)
            or not isinstance(current_container, dict) or not isinstance(current_inventory, dict)):
        return copy.deepcopy(entry)
    if args.get("allow_partial") is True:
        return copy.deepcopy(entry)
    item_name, direction, requested = args.get("item_name"), args.get("direction"), args.get("count")
    if (not isinstance(item_name, str) or direction not in {"deposit", "withdraw"}
            or type(requested) is not int or requested < 1
            or before.get("containerId") != current_container.get("containerId")
            or current_container.get("inventoryObserved") is not True
            or current_inventory.get("available") is not True):
        return copy.deepcopy(entry)

    def count(items: Any) -> int | None:
        if not isinstance(items, list):
            return None
        total = 0
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                return None
            if item["name"] == item_name:
                value = item.get("count")
                if type(value) is not int or value < 0:
                    return None
                total += value
        return total

    old_container = count(before.get("containerItems"))
    new_container = count(current_container.get("items"))
    old_inventory = count(before.get("inventoryItems"))
    new_inventory = count(current_inventory.get("items"))
    if None in {old_container, new_container, old_inventory, new_inventory}:
        return copy.deepcopy(entry)
    container_delta, inventory_delta = new_container - old_container, new_inventory - old_inventory
    expected = requested if direction == "withdraw" else -requested
    if container_delta != -expected or inventory_delta != expected:
        return copy.deepcopy(entry)
    updated = copy.deepcopy(entry)
    updated["status"] = "completed"
    updated["evidence"] = {"verified": True, "reconciled_by": "container_inventory_opposite_delta",
                           "container_id": current_container["containerId"], "item_name": item_name,
                           "direction": direction, "requested": requested,
                           "container_delta": container_delta, "inventory_delta": inventory_delta}
    updated["evidence"].pop("requires_inspection", None)
    return updated
