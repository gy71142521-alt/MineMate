"""Bounded evidence for a returned, unconfirmed material withdrawal inside crafting.

This never resumes a Skill program or marks it successful. Requests without a
terminal Node receipt (including timeouts and crashes) are deliberately excluded.
"""
from __future__ import annotations

import copy
import json

from ..execution.manager import ExecutionError
from .checkpoints import _counts


def _settled_prefix(steps: list[dict]) -> bool:
    pending: set[int] = set()
    for step in steps:
        raw = step.get("result")
        if (not isinstance(raw, dict) or raw.get("success") is not True
                or raw.get("error") is not None or step.get("tool") == "craft_item"):
            return False
        data = raw.get("data")
        if not isinstance(data, dict):
            return False
        status = data.get("status", "completed")
        if step.get("tool") == "goto_position" and status == "pending" and step.get("status") == "pending":
            identity = data.get("movement", {}).get("taskId")
            if type(identity) is not int:
                return False
            pending.add(identity)
        elif step.get("tool") == "get_movement_task" and status in {"pending", "completed"}:
            identity = (step.get("arguments") or {}).get("task_id")
            if type(identity) is not int or identity not in pending or step.get("status") != status:
                return False
            if status == "completed":
                if data.get("movement", {}).get("taskId") != identity:
                    return False
                pending.remove(identity)
        elif status != "completed" or step.get("status") != "completed":
            return False
    return not pending


def craft_supply_probe(result: dict) -> dict | None:
    """Project trusted raw execution evidence before event-size truncation."""
    try:
        data = result["data"]
        if (result.get("tool") != "execute_skill" or result.get("success") is not False
                or result["error"]["code"] != "UNCONFIRMED_RESULT"
                or data["skill"] != "craft_item" or data["status"] != "uncertain"
                or data["data"].get("craft_submitted") is not False):
            return None
        steps = data["steps"]
        if (not isinstance(steps, list) or not 1 <= len(steps) <= 192
                or any(not isinstance(step, dict) for step in steps)
                or not _settled_prefix(steps[:-1])):
            return None
        step = steps[-1]
        raw, args = step["result"], step["arguments"]
        if (step.get("tool") != "transfer_item" or step.get("status") != "uncertain"
                or raw.get("tool") != "transfer_item" or raw.get("success") is not True
                or raw.get("error") is not None or raw["data"].get("status") != "uncertain"
                or args.get("direction") != "withdraw"):
            return None
        values = raw["data"]
        requested, moved = args["count"], values["moved"]
        if (type(requested) is not int or type(moved) is not int or not 1 <= moved <= requested <= 4096
                or (args.get("allow_partial") is not True and moved != requested)
                or values.get("item") != args["item_name"]
                or not isinstance(args.get("expected_container_id"), str)
                or not 1 <= len(args["expected_container_id"]) <= 180
                or not isinstance(args.get("position"), dict) or set(args["position"]) != {"x", "y", "z"}
                or any(type(value) is not int for value in args["position"].values())):
            return None
        ids = [s["request_id"] for s in steps]
        if (any(not isinstance(identity, str) or not 1 <= len(identity) <= 180 for identity in ids)
                or len(set(ids)) != len(ids)):
            return None
        dimension = data["data"]["dimension"]
        if not isinstance(dimension, str) or not dimension:
            return None
        counts = _counts(step["before"], dimension)
        if (type(values.get("inventoryBefore")) is not int
                or values["inventoryBefore"] != counts.get(args["item_name"], 0)
                or type(values.get("containerBefore")) is not int or values["containerBefore"] < moved):
            return None
        probe = {"version": 1, "request_id": step["request_id"], "dimension": dimension,
                 "container_id": args["expected_container_id"], "position": copy.deepcopy(args["position"]),
                 "item_name": args["item_name"], "moved": moved, "requested": requested,
                 "inventory_before": counts, "container_before": values["containerBefore"]}
        return probe if len(json.dumps(probe, ensure_ascii=False)) <= 6000 else None
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        return None


def confirm_craft_supply(probe: dict, container: dict, snapshot: dict) -> dict | None:
    """Read-only exact withdrawal proof; unrelated inventory must also match."""
    try:
        if (probe["version"] != 1 or container.get("type") != "container"
                or container.get("status") != "completed" or container.get("inventoryObserved") is not True
                or container.get("pairingComplete") is not True
                or container.get("containerId") != probe["container_id"]
                or container.get("dimension") != probe["dimension"]
                or probe["position"] not in container.get("positions", [])
                or container.get("truncated") is True):
            return None
        name, moved, before = probe["item_name"], probe["moved"], probe["inventory_before"]
        if (not isinstance(name, str) or type(moved) is not int or not 1 <= moved <= 4096
                or not isinstance(before, dict) or len(before) > 128
                or any(not isinstance(k, str) or type(v) is not int or v < 0 for k, v in before.items())):
            return None
        after = _counts(snapshot, probe["dimension"])
        if any(after.get(item, 0) - before.get(item, 0) != (moved if item == name else 0)
               for item in before.keys() | after.keys() | {name}):
            return None
        items, capacity = container["items"], container["capacity"]
        if type(capacity) is not int or capacity not in {27, 54} or not isinstance(items, list) or len(items) > capacity:
            return None
        total, slots = 0, set()
        for item in items:
            slot, count = item["slot"], item["count"]
            if (not isinstance(item["name"], str) or type(count) is not int or count <= 0
                    or type(slot) is not int or not 0 <= slot < capacity or slot in slots):
                return None
            slots.add(slot)
            if item["name"] == name:
                total += count
        if type(probe["container_before"]) is not int or probe["container_before"] - total != moved:
            return None
        return {"reconciled_by": "skill_supply_opposite_delta", "effects_settled": True,
                "request_id": probe["request_id"], "item_name": name, "moved": moved,
                "inventory_delta": moved, "container_delta": -moved, "skill_completed": False}
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        return None
