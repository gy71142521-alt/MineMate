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
from .checkpoints import _counts
from .lifecycle import unknown_effects
from .models import StrictModel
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
        if step.get("status") == "pending":
            if name not in {"goto_position", "get_movement_task"}:
                return False
            task = (data.get("movement") or {}).get("taskId")
            if type(task) is not int:
                return False
            pending.add(task)
        elif step.get("status") not in {"completed", "failed", "rejected"}:
            return False
        if name == "get_movement_task" and step.get("status") == "completed":
            task = (step.get("arguments") or {}).get("task_id")
            if task not in pending or (data.get("movement") or {}).get("taskId") != task:
                return False
            pending.remove(task)
    return not pending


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
        elif skill == "chop_tree":
            args.update(root_position=details["tree"]["root"], block_name=details["tree"]["blockName"])
        else:
            if args["strategy"] != "region":
                if verified:
                    return None  # Legacy success is preserved; no frontier continuation.
                state, reason = "inspect", "ADJACENT_FRONTIER_NOT_RESUMABLE"
            args["resource"] = item
            if details.get("seed"):
                args["seed_position"] = details["seed"]["position"]
        if any(s.get("recovered") is not True for s in details.get("scaffolds", [])):
            state, reason = "inspect", "SCAFFOLDS_REQUIRE_INSPECTION"
        cells = _cells(skill, details, steps, previous) if state != "inspect" else []
        contract = {"kind": "work_recovery", "version": 1, "skill": skill, "state": state, "reason": reason,
                    "item_name": item, "arguments": args, "before": before, "after": after,
                    "data": saved if state != "inspect" and skill != "gather_resource" else {}, "cells": cells}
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
