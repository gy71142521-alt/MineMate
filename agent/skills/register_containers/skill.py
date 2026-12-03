import math

from app.containers import ContainerStore
from app.execution.manager import ExecutionError, inventory_counts

from ..base import Skill
from ..explore_and_find import player, position, distance
from ..models import SkillCheck, SkillVerification
from ..runtime import SkillRuntime
from . import metadata


class RegisterContainers(Skill):
    name, description = metadata.NAME, metadata.DESCRIPTION
    parameters = metadata.RegisterParameters
    preconditions, success_criteria = metadata.PRECONDITIONS, metadata.SUCCESS_CRITERIA
    required_tools = metadata.REQUIRED_TOOLS

    def __init__(self, store: ContainerStore, world_id: str):
        self.store, self.world_id = store, world_id

    async def execute(self, runtime: SkillRuntime, parameters: metadata.RegisterParameters) -> dict:
        return await _Register(runtime, parameters, self.store, self.world_id).run()

    def verify(self, parameters: metadata.RegisterParameters, data: dict, before: dict, after: dict) -> SkillVerification:
        _, dimension = player(after)
        records = self.store.list(self.world_id, dimension)
        saved = {r["container_id"]: r for r in records}
        observed = data["observed"]
        verified = all(saved.get(r["container_id"]) == r for r in observed)
        return SkillVerification(checks=[
            SkillCheck(criterion="observations_recorded", passed=verified and not data["errors"] and
                       (parameters.action == "list" or bool(observed)), observed={"records": len(observed), "errors": data["errors"]}),
            SkillCheck(criterion="inventory_unchanged", passed=inventory_counts(before) == inventory_counts(after), observed="counts_before_after"),
            SkillCheck(criterion="same_dimension", passed=dimension == data["dimension"] == before["player"]["dimension"], observed=dimension),
        ])


class _Register:
    def __init__(self, runtime: SkillRuntime, parameters: metadata.RegisterParameters, store: ContainerStore, world_id: str):
        self.runtime, self.p, self.store, self.world_id = runtime, parameters, store, world_id
        self.serial = 0
        self.data = {"stage": "starting", "action": self.p.action, "world_id": world_id, "dimension": None,
                     "origin": None, "observed": [], "records": [], "updates": [], "errors": [], "truncated": False,
                     "inventory_current": False, "coverage_complete": False}

    def progress(self, stage: str) -> None:
        self.data["stage"] = stage
        self.runtime.report_progress(self.data)

    def mark(self, ident: str, state: str) -> None:
        record = self.store.mark(self.world_id, self.data["dimension"], ident, state)
        # 进度只放状态变更摘要，不重复复制完整记录，保持共享16KiB结果上限。
        self.data["updates"].append({k: record[k] for k in ("container_id", "state", "last_checked")})

    async def call(self, name: str, args: dict) -> dict:
        self.serial += 1
        return (await self.runtime.call(name, args, operation_id=f"containers_{self.serial}", wait_seconds=60))["data"]

    async def own(self) -> dict:
        own, dimension = player(await self.runtime.snapshot())
        if dimension != self.data["dimension"]:
            raise ExecutionError("DIMENSION_CHANGED")
        return own

    async def ready(self, target: dict) -> bool:
        own = await self.own()
        if distance({**own, "y": own["y"] + 1.5}, {a: target[a] + 0.5 for a in ("x", "y", "z")}) > 4.5:
            return False
        inspected = await self.call("inspect_block", {"position": target})
        return inspected.get("name") in {"chest", "trapped_chest", "barrel"} and inspected.get("visible") is True

    async def approach(self, target: dict) -> bool:
        if await self.ready(target):
            return True
        self.progress("approaching")
        if distance(await self.own(), target) > 16:
            # 同一批两端容器之间可能超过站位工具16格范围；先返回已知安全起点，
            # 仍使用原导航，不把容器实心坐标直接当脚部目标。
            origin = {a: math.floor(self.data["origin"][a]) for a in ("x", "y", "z")}
            await self.call("goto_position", {**origin, "wait_seconds": 0, "arrival_range": 0})
        candidates = await self.call("find_interaction_positions", {"position": target, "radius": 3, "max_results": 4})
        for entry in candidates.get("candidates", [])[:3]:
            point = position(entry.get("position"))
            if distance(point, self.data["origin"]) > self.p.search_radius + 3:
                continue
            try:
                await self.call("goto_position", {**{a: math.floor(point[a]) for a in ("x", "y", "z")}, "wait_seconds": 0, "arrival_range": 0})
                if await self.ready(target):
                    return True
            except ExecutionError as error:
                if error.uncertain or error.code not in {"NAVIGATION_FAILED", "MOVEMENT_REJECTED", "STEP_FAILED", "OUT_OF_RANGE"}:
                    raise
        return False

    def validate_observation(self, observation: dict, identity: dict) -> None:
        c = observation.get("classification", {})
        items = observation.get("items")
        slots = c.get("slotCounts", {})
        if (observation.get("inventoryObserved") is not True or observation.get("containerId") != identity["containerId"]
                or observation.get("dimension") != self.data["dimension"] or observation.get("pairingComplete") is not True
                or observation.get("positions") != identity["positions"] or observation.get("capacity") not in {27, 54}
                or not isinstance(items, list) or len(items) > observation["capacity"]
                or c.get("occupiedSlots") != len(items) or not isinstance(c.get("categories"), list)
                or not isinstance(slots, dict) or any(type(n) is not int or n < 0 for n in slots.values()) or sum(slots.values()) != len(items)
                or not isinstance(observation.get("observedAt"), (int, float))):
            raise ExecutionError("INVALID_CONTAINER_OBSERVATION")
        categories = c["categories"]
        if c.get("inferredCategory") not in [*categories, "mixed", "unclassified"]:
            raise ExecutionError("INVALID_CONTAINER_OBSERVATION")
        if self.p.category is not None and self.p.category not in [*categories, "auto"]:
            raise ExecutionError("INVALID_CONTAINER_CATEGORY")

    async def run(self) -> dict:
        self.data["origin"], self.data["dimension"] = player(await self.runtime.snapshot())
        dimension = self.data["dimension"]
        known = self.store.list(self.world_id, dimension)
        if self.p.action == "list":
            self.data["records"] = known[:self.p.max_containers]
            self.data["truncated"] = len(known) > self.p.max_containers
            self.progress("history_only")
            return self.data
        self.progress("discovering")
        args = {"position": self.p.position.model_dump()} if self.p.position else {"radius": self.p.search_radius, "max_results": self.p.max_containers}
        if self.p.position and distance(self.p.position.model_dump(), self.data["origin"]) > self.p.search_radius:
            raise ExecutionError("OUT_OF_RANGE")
        discovery = await self.call("inspect_containers", args)
        targets = discovery.get("containers", [])
        self.data["truncated"] = bool(discovery.get("truncated"))
        # 已登记但本次未发现的容器要逐个直接复查。扫描截断/区块未加载不等于容器消失。
        existing = {r["containerId"] for r in targets}
        known_candidates = [record for record in known if record["container_id"] not in existing
            and distance(record["position"], self.data["origin"]) <= self.p.search_radius
            and (not self.p.position or self.p.position.model_dump() in record["positions"])]
        if len(known_candidates) > self.p.max_containers:
            self.data["truncated"] = True
        for record in known_candidates[:self.p.max_containers]:
            if len(targets) >= self.p.max_containers:
                break
            if record["container_id"] in existing or distance(record["position"], self.data["origin"]) > self.p.search_radius:
                continue
            if self.p.position and self.p.position.model_dump() not in record["positions"]:
                continue
            try:
                checked = await self.call("inspect_containers", {"position": record["position"]})
            except ExecutionError as error:
                if error.uncertain or error.code != "CHUNK_UNAVAILABLE":
                    raise
                self.mark(record["container_id"], "unavailable")
                self.data["errors"].append({"container_id": record["container_id"], "code": error.code})
                self.progress("rechecking")
                continue
            if checked.get("exists") is False:
                self.mark(record["container_id"], "missing")
                self.progress("rechecking")
            else:
                for current in checked.get("containers", []):
                    if current["containerId"] not in existing:
                        targets.append(current)
                        existing.add(current["containerId"])
        if not targets:
            self.progress("not_found")
            raise ExecutionError("CONTAINER_NOT_FOUND")
        for identity in targets[:self.p.max_containers]:
            own = await self.own()
            parts = [position(p) for p in identity.get("positions", [])]
            if not parts:
                raise ExecutionError("INVALID_CONTAINER_OBSERVATION")
            target = min(parts, key=lambda p: distance(p, own))
            if min(distance(p, self.data["origin"]) for p in parts) > self.p.search_radius:
                raise ExecutionError("OUT_OF_RANGE")
            try:
                if identity.get("pairingComplete") is not True:
                    raise ExecutionError("CONTAINER_CHANGED")
                if not await self.approach(target):
                    raise ExecutionError("CONTAINER_UNREACHABLE")
                self.progress("observing")
                observation = await self.call("open_container", {"position": target})
                await self.own()  # 操作后验证维度/控制权，再写入结构化记忆。
                self.validate_observation(observation, identity)
                record = self.store.observe(self.world_id, dimension, observation, self.p.category)
                self.data["observed"].append(record)
            except ExecutionError as error:
                if error.uncertain or error.code not in {"CONTAINER_CHANGED", "CONTAINER_UNREACHABLE", "WRONG_BLOCK", "OUT_OF_RANGE", "CHUNK_UNAVAILABLE", "NO_LINE_OF_SIGHT"}:
                    raise
                self.data["errors"].append({"container_id": identity["containerId"], "code": error.code})
                if identity["containerId"] in {r["container_id"] for r in known}:
                    self.store.mark(self.world_id, dimension, identity["containerId"], "unavailable")
            self.progress("recorded")
        self.progress("verified" if not self.data["errors"] else "partial")
        if self.data["errors"]:
            raise ExecutionError("CONTAINER_REGISTRATION_PARTIAL")
        return self.data
