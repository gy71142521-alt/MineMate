"""Bounded source identity and confirmed cargo accounting for container hauling."""
from __future__ import annotations

import copy
import json
from typing import Annotated, Literal

from pydantic import Field
from skills.deposit_items import DepositItems, DepositParameters
from skills.register_containers.metadata import ContainerPosition

from ..execution.manager import ExecutionError
from .checkpoints import _counts
from .deposit_progress import _container_items, _evidence_counts, deposit_receipt
from .models import StrictModel
from .withdrawal_progress import ProgressError


class HaulTarget(StrictModel):
    item_name: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=64)
    requested: int = Field(ge=1, le=4096)
    acquired: int = Field(ge=0, le=4096)
    deposited: int = Field(ge=0, le=4096)


class HaulOrigin(StrictModel):
    x: float | int = Field(ge=-29999984, le=29999984)
    y: float | int = Field(ge=-2048, le=2047)
    z: float | int = Field(ge=-29999984, le=29999984)


class SourceHaulProgress(StrictModel):
    version: Literal[1] = 1
    world_id: str = Field(min_length=1, max_length=180)
    dimension: str = Field(min_length=1, max_length=100)
    origin: HaulOrigin
    source_id: str = Field(min_length=1, max_length=180)
    source_positions: list[ContainerPosition] = Field(min_length=1, max_length=2)
    source_initial: dict[str, Annotated[int, Field(ge=0)]] = Field(max_length=54)
    baseline_inventory: dict[str, Annotated[int, Field(ge=0)]] = Field(max_length=128)
    targets: list[HaulTarget] = Field(min_length=1, max_length=8)
    evidence: list[dict] = Field(max_length=8)
    last_operation_id: str = Field(min_length=1, max_length=180)
    revision: int = Field(ge=1)


def has_progress(entry: dict) -> bool:
    return (entry.get("kind") == "skill" and entry.get("name") == "deposit_items"
            and "source_haul_progress" in entry and entry.get("source_haul_retired") is not True)


def progress_value(entry: dict) -> SourceHaulProgress:
    try:
        value = SourceHaulProgress.model_validate(entry["source_haul_progress"])
        proofs = _evidence_counts(value.evidence)
        names = {target.item_name for target in value.targets}
        if (len(names) != len(value.targets) or set(proofs) - names
                or len({(p.x, p.y, p.z) for p in value.source_positions}) != len(value.source_positions)
                or any(not 0 <= t.deposited <= t.acquired <= t.requested <= value.source_initial.get(t.item_name, 0)
                       or t.deposited != proofs.get(t.item_name, 0) for t in value.targets)
                or len(json.dumps(value.model_dump(), ensure_ascii=False)) > 7000):
            raise ValueError("invalid cargo progress")
        return value
    except (KeyError, TypeError, ValueError):
        raise ProgressError("HAUL_PROGRESS_INVALID") from None


def inventory_expected(value: SourceHaulProgress) -> dict[str, int]:
    counts = dict(value.baseline_inventory)
    for target in value.targets:
        counts[target.item_name] = counts.get(target.item_name, 0) + target.acquired - target.deposited
    return {name: count for name, count in counts.items() if count}


def source_expected(value: SourceHaulProgress) -> dict[str, int]:
    counts = dict(value.source_initial)
    for target in value.targets:
        counts[target.item_name] -= target.acquired
    return {name: count for name, count in counts.items() if count}


def check_inventory(value: SourceHaulProgress, snapshot: dict) -> None:
    try:
        if {name: count for name, count in _counts(snapshot, value.dimension).items() if count} != inventory_expected(value):
            raise ProgressError("HAUL_INVENTORY_CHANGED")
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        raise ProgressError("HAUL_INVENTORY_CHANGED") from None


def check_source(value: SourceHaulProgress, observed: dict) -> None:
    try:
        positions = [position.model_dump() for position in value.source_positions]
        if (observed.get("containerId") != value.source_id or observed.get("positions") != positions
                or observed.get("status", "completed") != "completed"
                or _container_items(observed, value.dimension, positions[0]) != source_expected(value)):
            raise ProgressError("HAUL_SOURCE_CHANGED")
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ProgressError("HAUL_SOURCE_CHANGED") from None


def summary(value: SourceHaulProgress) -> list[dict]:
    return [{"item_name": t.item_name, "requested": t.requested, "acquired": t.acquired,
             "deposited": t.deposited, "held": t.acquired - t.deposited,
             "uncollected": t.requested - t.acquired, "remaining": t.requested - t.deposited} for t in value.targets]


def receipt(result: dict, arguments: dict, continuation: dict | None = None) -> dict | None:
    return deposit_receipt(result, arguments, hauling=True, continuation=continuation)


def start_progress(observation: dict, operation_id: str) -> dict | None:
    try:
        if not observation or all(t["requested"] == t["deposited"] for t in observation["targets"]):
            return None
        value = {"version": 1, **{key: copy.deepcopy(observation[key]) for key in (
            "world_id", "dimension", "origin", "source_id", "source_positions", "source_initial", "targets", "evidence")},
            "baseline_inventory": copy.deepcopy(observation["before"]), "last_operation_id": operation_id, "revision": 1}
        return progress_value({"source_haul_progress": value}).model_dump()
    except (KeyError, TypeError, ProgressError):
        return None


def continuation_arguments(value: SourceHaulProgress, arguments: dict, canonical: list[str]) -> dict:
    params = DepositParameters.model_validate(arguments)
    if params.mode != "container":
        raise ProgressError("HAUL_MODE_CHANGED")
    positions = [position.model_dump() for position in value.source_positions]
    if params.source_position is not None and params.source_position.model_dump() not in positions:
        raise ProgressError("HAUL_SOURCE_CHANGED")
    targets = {t.item_name: t for t in value.targets}
    if params.items:
        if len(canonical) != len(params.items) or len(set(canonical)) != len(canonical) or set(canonical) != set(targets):
            raise ProgressError("HAUL_TARGET_CHANGED")
        for requested, name in zip(params.items, canonical):
            target = targets[name]
            if requested.count not in {target.requested, target.requested - target.deposited}:
                raise ProgressError("HAUL_COUNT_CHANGED")
    if all(t.deposited == t.requested for t in value.targets):
        raise ProgressError("HAUL_ALREADY_STORED")
    # Keep original quantities: the private context seeds acquired/deposited so
    # the existing transport loop calculates only the uncollected portion.
    return {**params.model_dump(), "source_selection": None, "source_position": positions[0],
            "items": [{"item_name": t.item_name, "count": t.requested} for t in value.targets]}


def advance_progress(value: SourceHaulProgress, observation: dict, operation_id: str) -> dict:
    if value.last_operation_id == operation_id:
        return value.model_dump()
    if (not observation or observation["source_id"] != value.source_id
            or observation["source_positions"] != [p.model_dump() for p in value.source_positions]
            or observation["source_initial"] != value.source_initial or observation["before"] != value.baseline_inventory
            or observation["dimension"] != value.dimension or observation["world_id"] != value.world_id):
        raise ProgressError("HAUL_PROGRESS_UNVERIFIABLE")
    updated = value.model_dump()
    new_targets = {t["item_name"]: t for t in observation["targets"]}
    if set(new_targets) != {t.item_name for t in value.targets}:
        raise ProgressError("HAUL_TARGET_CHANGED")
    for target in value.targets:
        new = new_targets[target.item_name]
        if (new["requested"] != target.requested or new["acquired"] < target.acquired
                or new["deposited"] < target.deposited):
            raise ProgressError("HAUL_PROGRESS_UNVERIFIABLE")
        new["query"] = target.query
    updated.update(targets=list(new_targets.values()), evidence=copy.deepcopy(observation["evidence"]),
                   last_operation_id=operation_id, revision=value.revision + 1)
    return progress_value({"source_haul_progress": updated}).model_dump()


def verify_completed_progress(value: SourceHaulProgress, snapshot: dict) -> bool:
    if any(t.deposited != t.requested for t in value.targets):
        return False
    try:
        check_inventory(value, snapshot)
        parameters = DepositParameters(mode="container", source_position=value.source_positions[0],
            items=[{"item_name": t.item_name, "count": t.requested} for t in value.targets])
        data = {"dimension": value.dimension, "retained": value.baseline_inventory, "evidence": value.evidence,
            "requests": [{"item_name": t.item_name, "requested": t.requested, "deposited": t.deposited} for t in value.targets],
            "transfers": [{"item_name": t.item_name, "direction": "deposit", "count": t.deposited} for t in value.targets]}
        verification = DepositItems(None, "").verify(parameters, data, {"player": {"dimension": value.dimension}}, snapshot)
        return ({c.criterion for c in verification.checks} == set(DepositItems.success_criteria)
                and all(c.passed for c in verification.checks))
    except (ProgressError, ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        return False
