"""Bounded recovery contracts for inventory goals and fixed world scopes.

These are observations and remaining-work constraints, never request replays.
Unsettled effects and outstanding scaffolds are deliberately not resumed.
"""
from __future__ import annotations

import copy
import json
from typing import Literal

from pydantic import Field

from ..execution.manager import ExecutionError
from .checks import Access
from .checkpoints import _counts
from .lifecycle import unknown_effects
from .models import PlanDecision, StrictModel
from .withdrawal_progress import ProgressError

WORK_SKILLS = frozenset({"gather_resource", "mine_vein", "chop_tree"})
WORLD_TOOLS = frozenset({"mine_block", "clear_path", "mine_route_block", "mine_vein_block",
                         "excavate_region_batch", "terrain_step", "jump_place", "place_block"})


class WorkProgress(StrictModel):
    kind: Literal["work_recovery"] = "work_recovery"
    version: Literal[1] = 1
    skill: Literal["gather_resource", "mine_vein", "chop_tree"]
    state: Literal["partial", "completed", "inspect"]
    reason: str = Field(max_length=100)
    item_name: str = Field(min_length=1, max_length=64)
    arguments: dict
    before: dict
    after: dict
    data: dict = Field(default_factory=dict)
    cells: list[dict] = Field(default_factory=list, max_length=128)


def parameters(skill: str, arguments: dict) -> dict:
    from skills.gather_resource.metadata import GatherParameters
    from skills.mine_vein.metadata import MineVeinParameters
    from skills.chop_tree.metadata import ChopTreeParameters
    classes = {"gather_resource": GatherParameters, "mine_vein": MineVeinParameters, "chop_tree": ChopTreeParameters}
    return classes[skill].model_validate(arguments).model_dump()


def active(entry: dict) -> bool:
    return "work_progress" in entry and entry.get("work_retired") is not True


def value(entry: dict) -> WorkProgress:
    try:
        result = WorkProgress.model_validate(entry["work_progress"])
        dimension = result.before["player"]["dimension"]
        _counts(result.before, dimension)
        _counts(result.after, dimension)
        if (parameters(result.skill, result.arguments) != result.arguments
                or len(json.dumps(result.model_dump(), ensure_ascii=False)) > 8200
                or len({key(c["position"]) for c in result.cells}) != len(result.cells)):
            raise ValueError("invalid work contract")
        for cell in result.cells:
            key(cell["position"])
            if not isinstance(cell["name"], str):
                raise ValueError("invalid work cell")
        if result.skill == "gather_resource" and result.data:
            remaining = result.data["remaining_attempts"]
            avoid = result.data["avoid_positions"]
            if (result.state != "partial" or not result.arguments["explore"]
                    or type(remaining) is not int or not 1 <= remaining < 64
                    or not isinstance(avoid, list) or not 1 <= len(avoid) <= 16
                    or len({key(p) for p in avoid}) != len(avoid)):
                raise ValueError("invalid gathering detour")
        if result.state == "partial" and result.skill != "gather_resource":
            if not result.data or any(s.get("recovered") is not True for s in result.data.get("scaffolds", [])):
                raise ValueError("missing spatial progress")
        if result.state != "inspect" and result.skill == "mine_vein" and result.arguments["strategy"] == "region":
            if result.data.get("discovery_complete") is not True:
                raise ValueError("incomplete original region")
        return result
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        raise ProgressError("WORK_PROGRESS_INVALID") from None


def key(position: dict) -> tuple:
    if not isinstance(position, dict) or set(position) != set("xyz") or any(
            type(position[a]) not in (int, float) or position[a] != int(position[a]) for a in "xyz"):
        raise ValueError("invalid block position")
    return tuple(int(position[a]) for a in "xyz")


def check_inventory(progress: WorkProgress, snapshot: dict) -> None:
    try:
        dimension = progress.before["player"]["dimension"]
        if _counts(snapshot, dimension) != _counts(progress.after, dimension):
            raise ValueError("inventory changed")
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        raise ProgressError("WORK_INVENTORY_CHANGED") from None


def settled_steps(steps: list) -> bool:
    pending, identities = set(), set()
    for step in steps:
        identity, name, result = step.get("request_id"), step.get("tool"), step.get("result")
        if not isinstance(identity, str) or identity in identities or not isinstance(result, dict) or unknown_effects(result):
            return False
        identities.add(identity)
        data = result.get("data") or {}
        status = step.get("status")
        if status not in {"pending", "completed", "failed", "rejected"}:
            return False
        if status == "pending" or name == "get_movement_task":
            movement = data.get("movement") or {}
            task = movement.get("taskId")
            if (type(task) is not int or result.get("success") is not True or result.get("error")
                    or data.get("status") != status):
                return False
            if (status == "pending" and movement.get("status") not in (None, "running", "pending")
                    and not (name == "goto_position" and movement.get("status") == "goto")):
                return False
            if name == "goto_position":
                if task in pending:
                    return False
                pending.add(task)
                continue
            requested = (step.get("arguments") or {}).get("task_id")
            if name != "get_movement_task" or type(requested) is not int or requested != task or task not in pending:
                return False
            # 同一任务明确受阻也已结束。失败、取消、在途和读取失败不能混用。
            if status == "failed":
                if movement.get("status") != "failed":
                    return False
            elif status == "completed":
                if movement.get("status") not in (None, "arrived"):
                    return False
            elif status != "pending":
                return False
            if status != "pending":
                pending.remove(task)
    return not pending


def empty_material_search(result: dict, contract: dict) -> bool:
    """只认查无材料的完整只读回执。已有采集进度不走这里。"""
    try:
        envelope = result["data"]
        details, steps = envelope["data"], envelope["steps"]
        args = contract["arguments"]
        if (contract["skill"] != "gather_resource" or contract["state"] != "partial"
                or result["success"] is not False or result["error"]["code"] != "RESOURCE_NOT_FOUND"
                or args.get("tool_name")
                or details["attempt_count"] != 0 or details["blocks_mined"] != 0
                or details["collected"] != 0 or details["sources_truncated"]
                or not details["sources"] or envelope["calls"] != len(steps)):
            return False
        dimension = contract["before"]["player"]["dimension"]
        if _counts(contract["before"], dimension) != _counts(contract["after"], dimension):
            return False
        expected = ["resolve_resource"]
        if args.get("block_name"):
            if (steps[1]["arguments"] != {"query": args["block_name"], "kind": "block"}
                    or steps[2]["arguments"].get("block_name") != args["block_name"]
                    or details["sources"] != [args["block_name"]]):
                return False
            expected.append("resolve_resource")
        expected.append("inspect_mining_sources")
        first_search = len(expected)
        expected.extend(["find_block"] * len(details["sources"]))
        if [s["tool"] for s in steps] != expected:
            return False
        for s in steps:
            receipt = s["result"]
            if (s["status"] != "completed" or receipt["success"] is not True or receipt.get("error")
                    or receipt["data"]["status"] != "completed"):
                return False
        return all(s["arguments"]["block_name"] == source and s["result"]["data"]["blocks"] == []
                   and s["result"]["data"]["truncated"] is False
                   for s, source in zip(steps[first_search:], details["sources"], strict=True))
    except (ExecutionError, KeyError, IndexError, TypeError, ValueError, AttributeError):
        return False


def reconcile_log_searches(ledger: list[dict], tree: dict, plan: PlanDecision | None) -> None:
    """仅处理制作计划中临时选的找料方式。保持独立数量要求和实际进度。"""
    if (not plan or plan.outcome.required_skill != "craft_item" or not plan.outcome.verify_inventory
            or not any(s.skill == "chop_tree" for s in plan.steps)
            or any(s.skill == "gather_resource" for s in plan.steps)
            or tree.get("status") != "completed" or tree.get("name") != "chop_tree" or not active(tree)):
        return
    completed = value(tree)
    item = completed.item_name
    if (completed.state != "completed" or completed.skill != "chop_tree"
            or any(c.item == item for c in plan.outcome.verify_inventory)
            or any(s.verify_inventory and s.verify_inventory.item == item for s in plan.steps)):
        return
    dimension = completed.before["player"]["dimension"]
    if _counts(completed.after, dimension).get(item, 0) <= _counts(completed.before, dimension).get(item, 0):
        return
    for entry in ledger:
        if (entry.get("status") != "failed" or not active(entry)
                or not (entry.get("evidence") or {}).get("empty_material_search")):
            continue
        old = value(entry)
        if (old.state == "partial" and old.skill == "gather_resource" and old.item_name == item
                and old.after["player"]["dimension"] == dimension):
            entry["work_retired"] = True
            entry["evidence"]["superseded_by"] = tree["operation_id"]


def _cells(skill: str, details: dict, steps: list, previous: WorkProgress | None) -> list[dict]:
    if skill == "gather_resource":
        return []
    bounds = details["tree"]["bounds"] if skill == "chop_tree" else details["bounds"]
    def inside(p):
        return all(bounds["min"][a] <= p[a] <= bounds["max"][a] for a in "xyz")
    if previous is not None:
        cells = {key(c["position"]): copy.deepcopy(c) for c in previous.cells}
    elif skill == "chop_tree":
        cells = {key(c["position"]): copy.deepcopy(c) for c in details["tree"]["trunk"]}
    else:
        read = next(s["result"]["data"] for s in steps if s["tool"] == "inspect_excavation_region"
                    and s["result"].get("success") is True and (s["result"].get("data") or {}).get("bounds") == bounds
                    and isinstance((s["result"].get("data") or {}).get("remaining"), list)
                    and (s["result"].get("data") or {}).get("complete") is True)
        cells = {key(c["position"]): copy.deepcopy(c) for c in read["remaining"]}
    for step in steps:
        raw = step["result"]
        if raw.get("success") is not True or step["status"] != "completed":
            continue
        data, args = raw.get("data") or {}, step.get("arguments") or {}
        dug = data.get("dugBlocks", [])
        if step["tool"] in {"mine_block", "mine_route_block", "mine_vein_block"} and data.get("blockRemoved") is True:
            dug = [*dug, {"position": args["position"]}]
        for block in dug:
            if inside(block["position"]):
                cells.pop(key(block["position"]), None)
        for block in data.get("placedBlocks", []):
            if inside(block["position"]):
                cells[key(block["position"])] = copy.deepcopy(block)
    return list(cells.values())


def _optional_gather_detour(result: dict, args: dict, before: dict, after: dict, limit: int) -> dict:
    """一次采集达到调用上限时，保存已排除的站位，续做仍消耗原方块预算。"""
    envelope = result["data"]
    details = envelope["data"]
    item = args["resource"]
    dimension = before["player"]["dimension"]
    if ((result.get("error") or {}).get("code") != "CALL_LIMIT" or not args["explore"]
            or not _counts(before, dimension).get(item, 0) < _counts(after, dimension).get(item, 0) < args["count"]
            or details.get("cleared_blocks") != 0 or details.get("waypoints")):
        return {}
    used = details.get("attempt_count")
    if type(used) is not int or not 0 < used < limit <= 64 or details.get("attempt_limit") != limit:
        return {}
    sources = next((step["result"]["data"].get("sources") for step in envelope["steps"]
                    if step["tool"] == "inspect_mining_sources" and step["status"] == "completed"
                    and step["result"].get("success") and step["arguments"].get("item_name") == item), None)
    if not sources or not all(source.get("optionalDrop") is True for source in sources):
        return {}
    access = Access()
    access.observe_skill("gather_resource", result)
    if not 1 <= len(access.blocked) <= 16 or access.drops or access.failed_items:
        return {}
    return {"avoid_positions": [dict(zip("xyz", p)) for p in sorted(access.blocked)],
            "remaining_attempts": limit - used}


def can_detour(entry: dict | None, blocked: set[tuple]) -> bool:
    if not entry or entry.get("name") != "gather_resource" or not blocked:
        return False
    progress = value(entry)
    return (progress.state == "partial" and progress.arguments["explore"]
            and blocked <= {key(p) for p in progress.data.get("avoid_positions", [])})


def capture(result: dict, arguments: dict, previous: WorkProgress | None = None) -> dict | None:
    """Project trusted Skill receipts; missing evidence retains an inspection gate."""
    try:
        envelope = result["data"]
        skill, details = envelope["skill"], envelope.get("data") or {}
        if skill not in WORK_SKILLS or envelope.get("status") not in {"failed", "completed"} or unknown_effects(result):
            return None
        args = parameters(skill, arguments)
        item = details.get("item_name")
        if not isinstance(item, str) or not item:
            return None
        verified = result.get("success") is True and (envelope.get("verification") or {}).get("verified") is True
        observations = envelope.get("verification") if verified else details.get("recovery_observation")
        if not isinstance(observations, dict):
            return None
        before, after = observations["before"], observations["after"]
        dimension = before["player"]["dimension"]
        _counts(before, dimension)
        _counts(after, dimension)
        if previous is not None:
            before = previous.before
        steps = envelope.get("steps") or []
        if not isinstance(steps, list) or len(steps) > 192 or not settled_steps(steps):
            return None
        state, reason = ("completed", "verified") if verified else ("partial", "remaining_work")
        saved = copy.deepcopy(details)
        saved.pop("recovery_observation", None)
        if skill == "gather_resource":
            args["resource"] = item
            saved = {}
            if not verified and previous is None:
                saved = _optional_gather_detour(result, args, before, after, arguments.get("max_blocks", 64))
        elif skill == "chop_tree":
            args.update(root_position=details["tree"]["root"], block_name=details["tree"]["blockName"])
        else:
            if args["strategy"] != "region":
                if verified:
                    return None  # Legacy success is preserved; no frontier continuation.
                state = "inspect"
                reason = "PROSPECT_ROUTE_REQUIRES_INSPECTION" if args["strategy"] == "prospect" else "ADJACENT_FRONTIER_NOT_RESUMABLE"
            args["resource"] = item
            if details.get("seed"):
                args["seed_position"] = details["seed"]["position"]
        if any(s.get("recovered") is not True for s in details.get("scaffolds", [])):
            state, reason = "inspect", "SCAFFOLDS_REQUIRE_INSPECTION"
        cells = _cells(skill, details, steps, previous) if state != "inspect" else []
        contract = {"kind": "work_recovery", "version": 1, "skill": skill, "state": state, "reason": reason,
                    "item_name": item, "arguments": args, "before": before, "after": after,
                    "data": saved if state != "inspect" else {}, "cells": cells}
        return value({"work_progress": contract}).model_dump()
    except (ExecutionError, ProgressError, KeyError, StopIteration, TypeError, ValueError, AttributeError):
        return None


def continuation_arguments(progress: WorkProgress, arguments: dict) -> dict:
    if progress.state != "partial":
        raise ProgressError("WORK_ALREADY_CONFIRMED" if progress.state == "completed" else "WORK_INSPECTION_REQUIRED")
    actual = parameters(progress.skill, arguments)
    expected = progress.arguments
    if progress.skill == "chop_tree":
        actual["root_position"] = actual["root_position"] or expected["root_position"]
        actual["block_name"] = actual["block_name"] or expected["block_name"]
    elif progress.skill == "mine_vein":
        actual["seed_position"] = actual["seed_position"] or expected["seed_position"]
    if actual != expected:
        raise ProgressError("WORK_TARGET_CHANGED")
    return copy.deepcopy(expected)


def check_scope(progress: WorkProgress, observed: dict) -> None:
    try:
        if progress.skill == "chop_tree":
            tree = progress.data["tree"]
            if (observed.get("root") != tree["root"] or observed.get("height") != tree["height"]
                    or observed.get("ground") != tree["ground"]):
                raise ValueError("tree changed")
        elif observed.get("bounds") != progress.data["bounds"]:
            raise ValueError("region changed")
        if (observed.get("complete") is not True or observed.get("truncated") is True
                or not isinstance(observed.get("remaining"), list)
                or len(observed["remaining"]) > 128
                or len({key(c["position"]) for c in observed["remaining"]}) != len(observed["remaining"])
                or {key(c["position"]): c["name"] for c in observed["remaining"]}
                    != {key(c["position"]): c["name"] for c in progress.cells}):
            raise ValueError("work scope changed")
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ProgressError("WORK_SCOPE_CHANGED") from None


def spatial_partial_without_proof(result: dict) -> bool:
    """A failed world-changing Skill cannot silently restart with a fresh target."""
    envelope = result.get("data") or {}
    return (envelope.get("skill") in WORK_SKILLS and result.get("success") is not True
            and any(step.get("tool") in WORLD_TOOLS and (step.get("result") or {}).get("success") is True
                    for step in envelope.get("steps") or [] if isinstance(step, dict)))


def verify_completed(progress: WorkProgress, snapshot: dict, observed: dict | None = None) -> bool:
    if progress.state != "completed":
        return False
    try:
        dimension = progress.before["player"]["dimension"]
        current = _counts(snapshot, dimension)
        if progress.skill == "gather_resource":
            return current.get(progress.item_name, 0) >= progress.arguments["count"]
        check_scope(progress, observed)
        from skills.mine_vein import MineVein, MineVeinParameters
        from skills.chop_tree import ChopTree, ChopTreeParameters
        data = copy.deepcopy(progress.data)
        if progress.skill == "chop_tree":
            data["tree_check"] = observed
            verification = ChopTree().verify(ChopTreeParameters.model_validate(progress.arguments), data, progress.before, snapshot)
        else:
            data["region_check"] = {"solid_count": observed["solidCount"], "target_count": observed["targetCount"],
                                    "removed_verified": len(data["mined"])}
            verification = MineVein().verify(MineVeinParameters.model_validate(progress.arguments), data, progress.before, snapshot)
        return bool(verification.checks) and all(c.passed for c in verification.checks)
    except (ExecutionError, ProgressError, KeyError, TypeError, ValueError, AttributeError):
        return False
