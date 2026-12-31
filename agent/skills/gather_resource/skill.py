import asyncio
import math

from app.execution.manager import ExecutionError, inventory_counts

from ..base import Skill
from ..explore_and_find import distance, player, position
from ..models import SkillCheck, SkillVerification
from ..runtime import SkillRuntime
from ..scouting import MAX_WAYPOINTS, scout
from . import metadata
from .metadata import GatherParameters


class GatherResource(Skill):
    name = metadata.NAME
    description = metadata.DESCRIPTION
    parameters = GatherParameters
    preconditions = metadata.PRECONDITIONS
    success_criteria = metadata.SUCCESS_CRITERIA
    required_tools = metadata.REQUIRED_TOOLS

    async def execute(self, runtime: SkillRuntime, parameters: GatherParameters) -> dict:
        return await _Gather(runtime, parameters).run()

    def verify(self, parameters, data, before, after):
        _, dimension = player(after)
        count = inventory_counts(after).get(data["item_name"], 0)
        return SkillVerification(checks=[
            SkillCheck(criterion="inventory_target_reached", passed=count >= parameters.count,
                       observed={"item": data["item_name"], "count": count, "required_total": parameters.count}),
            SkillCheck(criterion="same_dimension", passed=dimension == data["dimension"] == before.get("player", {}).get("dimension"),
                       observed=dimension)
        ])


class _Gather:
    def __init__(self, runtime: SkillRuntime, parameters: GatherParameters):
        self.runtime, self.p = runtime, parameters
        self.serial = 0
        self.attempted: set[tuple] = set()
        self.unreachable: set[tuple] = set()
        self.avoid: list[tuple] = []
        self.data = {"stage": "resolving", "query": parameters.resource, "item_name": None,
                     "count_mode": "total", "requested_total": parameters.count, "initial_count": None,
                     "current_count": None, "collected": 0, "remaining": parameters.count,
                     "origin": None, "search_center": None, "dimension": None, "sources": [], "sources_truncated": False,
                     "scans": 0, "search_radius": parameters.search_radius, "coverage_complete": False,
                     "candidates_truncated": False,
                     "attempt_count": 0, "blocks_mined": 0, "attempts": [], "tool_name": None}
        self.data.update(clear_enabled=parameters.allow_clearing, clear_budget=parameters.max_clear_blocks,
                         cleared_blocks=0, clear_attempts=[])

    def progress(self, stage: str) -> None:
        self.data["stage"] = stage
        self.runtime.report_progress(self.data)

    async def call(self, name: str, args: dict) -> dict:
        self.serial += 1
        result = await self.runtime.call(name, args, operation_id=f"gather_{self.serial}", wait_seconds=75)
        return result["data"]

    async def snapshot(self) -> dict:
        world = await self.runtime.snapshot()
        _, dimension = player(world)
        if self.data["dimension"] is not None and dimension != self.data["dimension"]:
            raise ExecutionError("DIMENSION_CHANGED")
        inventory_counts(world)  # 不把不可用背包当作空背包。
        return world

    async def update_count(self) -> int:
        count = inventory_counts(await self.snapshot()).get(self.data["item_name"], 0)
        self.data.update(current_count=count, remaining=max(0, self.p.count - count),
                         collected=max(0, count - self.data["initial_count"]))
        return count

    async def resolve(self, query: str, kind: str) -> str:
        result = await self.call("resolve_resource", {"query": query.strip(), "kind": kind})
        candidates = result.get("candidates") or []
        if not candidates or result.get("ambiguous") is not False:
            self.data["candidates"] = candidates[:8]
            self.progress("clarification_required")
            raise ExecutionError("RESOURCE_AMBIGUOUS" if candidates else "RESOURCE_UNKNOWN")
        if candidates[0].get("kind") != kind or not isinstance(candidates[0].get("name"), str):
            raise ExecutionError("INVALID_RESOURCE_RESULT")
        return candidates[0]["name"]

    def excluded(self, point: dict) -> bool:
        return any(math.dist(tuple(point[k] for k in "xyz"), old) <= 3 for old in self.avoid)

    async def find(self) -> list[dict]:
        own, _ = player(await self.snapshot())
        # 采集成功并移动到新位置后，下一轮以当前位置重新划定有限搜索范围；
        # origin 仅用于记录任务起点，不能把大批量采集锁死在起点附近。
        self.data["search_center"] = own
        candidates = []
        for source in self.data["sources"]:
            result = await self.call("find_block", {"block_name": source, "radius": self.p.search_radius, "max_results": 16})
            self.data["scans"] += 1
            self.data["candidates_truncated"] = self.data["candidates_truncated"] or bool(result.get("truncated"))
            for entry in result.get("blocks", []):
                point = position(entry.get("position"))
                key = tuple(point[a] for a in ("x", "y", "z"))
                if entry.get("name") != source or key in self.attempted or self.excluded(point):
                    continue
                exposed = entry.get("visible") is True and entry.get("diggable") is True
                if not exposed and any(math.dist(key, old) <= 2 for old in self.unreachable):
                    continue
                if distance(self.data["search_center"], point) <= self.p.search_radius and distance(own, point) <= self.p.search_radius:
                    candidates.append({"name": source, "position": point, "exposed": exposed})
        candidates.sort(key=lambda item: (not item["exposed"], distance(own, item["position"])))
        self.progress("searching")
        return candidates

    async def is_support(self, target: dict) -> bool:
        own, _ = player(await self.snapshot())
        return (math.floor(own["x"]) == target["x"] and math.floor(own["z"]) == target["z"]
                and math.floor(own["y"]) - 1 == target["y"])

    async def inspect(self, target: dict) -> dict | None:
        try:
            return await self.call("inspect_block", {"position": target})
        except ExecutionError as error:
            if error.uncertain or error.code not in {"OUT_OF_RANGE", "CHUNK_UNAVAILABLE"}:
                raise
            return None

    async def approach(self, target: dict, name: str) -> dict | None:
        own, _ = player(await self.snapshot())
        if distance(own, target) <= 4.5:
            block = await self.inspect(target)
            if block and block.get("name") != name:
                return None
            if block and block.get("visible") is True and block.get("diggable") is True:
                return block
        self.progress("approaching")
        try:
            result = await self.call("find_interaction_positions", {"position": target, "radius": 3, "max_results": 6})
        except ExecutionError as error:
            if error.uncertain or error.code not in {"OUT_OF_RANGE", "CHUNK_UNAVAILABLE"}:
                raise
            return None
        candidates = [item for item in result.get("candidates", []) if item.get("pathStatus") != "no_path"]
        if not candidates:
            self.unreachable.add(tuple(target[a] for a in "xyz"))
            return None
        candidates.sort(key=lambda item: (item.get("pathStatus") != "route_found",
                                          distance(position(item["position"]), target),
                                          distance(position(item["position"]), own)))
        failed_routes = 0
        for candidate in candidates[:3]:
            point = position(candidate["position"])
            goal = {a: math.floor(point[a]) for a in ("x", "y", "z")}
            if self.excluded(goal) or distance(goal, self.data["search_center"]) > self.p.search_radius:
                continue
            try:
                await self.call("goto_position", {**goal, "wait_seconds": 3, "arrival_range": 0})
            except ExecutionError as error:
                if error.uncertain or error.code not in {"NAVIGATION_FAILED", "MOVEMENT_REJECTED", "STEP_FAILED", "TARGET_OCCUPIED"}:
                    raise
                failed_routes += 1
                if failed_routes >= 2:
                    self.unreachable.add(tuple(target[a] for a in "xyz"))
                    return None
                continue
            # GoalNear 到达不保证可以挖；重新检查实际方块、视线和脚下支撑。
            if await self.is_support(target):
                continue
            block = await self.inspect(target)
            if block and block.get("name") != name:
                return None
            if block and block.get("visible") is True and block.get("diggable") is True:
                return block
        return None

    async def pickup(self, previous: int, *, optional_drop: bool = False) -> None:
        self.progress("picking_up")
        if optional_drop:
            await asyncio.sleep(0.18)
        # 掉落实体可能晚于方块更新到达；只有“无实体”可短暂重查，未知执行结果不重试。
        for attempt in range(5):
            if await self.update_count() > previous:
                return
            entity_id = None
            entity_position = None
            try:
                nearby = await self.call("nearby_entities", {})
                if optional_drop and (nearby.get("available") is not True or nearby.get("truncated")
                                      or not isinstance(nearby.get("items"), list)):
                    raise ExecutionError("PICKUP_NOT_CONFIRMED", uncertain=True)
                for item in nearby.get("items", []):
                    if item.get("itemName") == self.data["item_name"]:
                        entity_id, entity_position = item.get("id"), item.get("position")
                        break
            except ExecutionError as error:
                if optional_drop or error.uncertain or error.code != "EXECUTION_FAILED":
                    raise
            if optional_drop and attempt == 0 and entity_id is None:
                # 方块已确认移除，正常的空掉落允许继续。见过实体后仍按原合同核验拾取。
                await self.update_count()
                return
            if not optional_drop and self.p.allow_clearing and entity_position and self.data["clear_budget"] > 0:
                await self.clear_path(entity_position, "pickup")
            try:
                args = {"item_name": self.data["item_name"], "radius": 8}
                if entity_id is not None:
                    args["entity_id"] = entity_id
                await self.call("collect_item", args)
            except ExecutionError as error:
                if error.uncertain or error.code != "ITEM_ENTITY_MISSING":
                    raise
                # 实体消失可能来自自动拾取，下一轮先读库存，不能盲重发旧 ID。
                if attempt < 4:
                    await asyncio.sleep(0.25)
                continue
            if await self.update_count() > previous:
                return
            break
        # 最后再读一次，覆盖无实体错误与被动拾取同时到达的情况。
        if await self.update_count() <= previous:
            self.progress("pickup_unconfirmed")
            raise ExecutionError("PICKUP_NOT_CONFIRMED", uncertain=True)

    async def clear_path(self, target: dict, reason: str) -> bool:
        if not self.p.allow_clearing or self.data["clear_budget"] <= 0:
            return False
        self.progress("clearing_path")
        try:
            result = await self.call("clear_path", {"position": {
                "x": math.floor(target["x"]), "y": math.floor(target["y"]), "z": math.floor(target["z"])
            }, "max_blocks": min(2, self.data["clear_budget"]), "max_distance": 8})
        except ExecutionError as error:
            if error.uncertain or error.code not in {"PATH_OUT_OF_RANGE", "PATH_BLOCK_OUT_OF_REACH", "PATH_BLOCK_NOT_SAFE", "PATH_CLEAR_UNCONFIRMED", "NO_LINE_OF_SIGHT"}:
                raise
            self.data["clear_attempts"].append({"reason": reason, "status": "blocked", "error": error.code})
            self.progress("clearing_blocked")
            return False
        cleared = int(result.get("cleared", 0)) if isinstance(result.get("cleared", 0), int) else 0
        self.data["clear_budget"] -= cleared
        self.data["cleared_blocks"] += cleared
        self.data["clear_attempts"].append({"reason": reason, "status": "completed", "cleared": cleared,
                                             "remainingBlocked": result.get("remainingBlocked")})
        self.runtime.report_progress(self.data)
        return cleared > 0

    async def run(self) -> dict:
        world = await self.snapshot()
        self.data["origin"], self.data["dimension"] = player(world)
        self.data["search_center"] = self.data["origin"]
        self.progress("resolving")
        self.data["item_name"] = await self.resolve(self.p.resource, "item")
        self.data["initial_count"] = inventory_counts(world).get(self.data["item_name"], 0)
        if await self.update_count() >= self.p.count:
            self.progress("verifying")
            return self.data
        args = {"item_name": self.data["item_name"], "max_results": 16}
        if self.p.block_name:
            args["block_name"] = await self.resolve(self.p.block_name, "block")
        sources = await self.call("inspect_mining_sources", args)
        self.data["sources"] = [source["name"] for source in sources.get("sources", [])][:4]
        self.data["sources_truncated"] = bool(sources.get("truncated")) or len(sources.get("sources", [])) > 4
        if not self.data["sources"]:
            self.progress("source_unavailable")
            raise ExecutionError("MINING_SOURCE_UNKNOWN" if sources.get("available") is not True else "MINING_SOURCE_MISMATCH")
        if self.p.tool_name:
            self.data["tool_name"] = await self.resolve(self.p.tool_name, "item")
        optional = {s["name"] for s in sources["sources"][:4] if s.get("optionalDrop") is True}
        limit = 64 if optional and "max_blocks" not in self.p.model_fields_set else self.p.max_blocks
        saved = (self.runtime.continuation() or {}).get("data", {})
        if saved.get("avoid_positions"):
            if not optional or optional != set(self.data["sources"]):
                raise ExecutionError("MINING_SOURCE_MISMATCH")
            self.avoid = [tuple(p[k] for k in "xyz") for p in saved["avoid_positions"]]
            limit = saved["remaining_attempts"]
        self.data["attempt_limit"] = limit
        targets = []
        # 换视野不消耗可尝试的方块数量，工具调用和路点预算仍然独立有界。
        for _ in range(limit + (MAX_WAYPOINTS if optional and self.p.explore else 0)):
            if self.data["attempt_count"] >= limit:
                break
            if await self.update_count() >= self.p.count:
                self.progress("verifying")
                return self.data
            if targets:
                # 只复用概率来源的坐标。换站后就近选下一株，仍由 approach
                # 复查名称、视线、可挖性和距离，超出交互范围要重新搜索。
                own, _ = player(await self.snapshot())
                targets = [t for t in targets
                           if distance(own, t["position"]) <= min(4.5, self.p.search_radius)]
                targets.sort(key=lambda t: distance(own, t["position"]))
            if not targets:
                targets = await self.find()
            if not targets and optional and self.p.explore and len(self.data.get("waypoints", [])) < MAX_WAYPOINTS:
                await scout(self, self.data["origin"], block=sorted(optional)[0],
                            attempted=self.attempted, excluded=self.excluded)
                continue
            if not targets:
                break
            target = targets.pop(0)
            point, name = target["position"], target["name"]
            targets = [t for t in targets if t["name"] in optional] if name in optional else []
            self.attempted.add(tuple(point[a] for a in ("x", "y", "z")))
            entry = {"position": point, "block_name": name, "status": "running", "error": None}
            self.data["attempt_count"] += 1
            self.data["attempts"] = [*self.data["attempts"], entry][-16:]
            if await self.is_support(point):
                entry.update(status="skipped", error="UNSAFE_TARGET")
                self.progress("target_skipped")
                continue
            reached = await self.approach(point, name)
            if not reached and name not in optional and tuple(point[a] for a in "xyz") not in self.unreachable and await self.clear_path(point, "target"):
                reached = await self.approach(point, name)
            if not reached or await self.is_support(point):
                entry.update(status="skipped", error="TARGET_UNREACHABLE_OR_CHANGED")
                self.progress("target_skipped")
                continue
            previous = await self.update_count()
            if previous >= self.p.count:
                self.progress("verifying")
                return self.data
            self.progress("mining")
            try:
                result = await self.call("mine_block", {"block_name": name, "position": point,
                    **({"tool_name": self.data["tool_name"]} if self.data["tool_name"] else {})})
            except ExecutionError as error:
                if error.uncertain or error.code not in {"UNSAFE_TARGET", "NO_LINE_OF_SIGHT", "OUT_OF_RANGE", "BLOCK_CHANGED", "NOT_DIGGABLE", "CHUNK_UNAVAILABLE", "PROTECTED_BLOCK"}:
                    raise
                if name not in optional and error.code == "NO_LINE_OF_SIGHT" and await self.clear_path(point, "target_line_of_sight"):
                    if not await self.approach(point, name) or await self.is_support(point):
                        entry.update(status="skipped", error="TARGET_UNREACHABLE_OR_CHANGED")
                        self.progress("target_skipped")
                        continue
                    try:
                        result = await self.call("mine_block", {"block_name": name, "position": point,
                            **({"tool_name": self.data["tool_name"]} if self.data["tool_name"] else {})})
                    except ExecutionError as retry_error:
                        if retry_error.uncertain or retry_error.code not in {"NO_LINE_OF_SIGHT", "OUT_OF_RANGE", "BLOCK_CHANGED", "NOT_DIGGABLE"}:
                            raise
                        entry.update(status="skipped", error=retry_error.code)
                        self.progress("target_skipped")
                        continue
                else:
                    entry.update(status="skipped", error=error.code)
                    self.progress("target_skipped")
                    continue
            if result.get("blockRemoved") is not True:
                raise ExecutionError("MINING_NOT_CONFIRMED", uncertain=True)
            self.data["blocks_mined"] += 1
            entry["status"] = "mined"
            await self.pickup(previous, optional_drop=name in optional)
            if name in optional and self.data["current_count"] <= previous:
                entry.update(status="no_drop_observed")
                self.progress("no_drop_observed")
                continue
            entry.update(status="collected", inventory_after=self.data["current_count"])
            self.progress("collected")
        if await self.update_count() < self.p.count:
            self.progress("insufficient")
            raise ExecutionError("RESOURCE_INSUFFICIENT" if self.attempted else "RESOURCE_NOT_FOUND")
        self.progress("verifying")
        return self.data
