"""有界区域矿脉采集：批次、拾取、垫块回收及独立复查均经现有工具。"""
import asyncio
import math
import copy

from app.execution.manager import ExecutionError, inventory_counts
from ..explore_and_find import distance, player, position
from ..models import SkillCheck, SkillVerification
from .skill import _MineVein, key


def contains(bounds: dict, point: dict, margin: float = 0) -> bool:
    return all(bounds["min"][a] - margin <= point[a] <= bounds["max"][a] + margin for a in ("x", "y", "z"))


def verify_region(parameters, data: dict, before: dict, after: dict) -> SkillVerification:
    """执行结果文字不参与验收；库存取执行器最后一次独立快照。"""
    _, dimension = player(after)
    count = inventory_counts(after).get(data["item_name"], 0)
    initial = inventory_counts(before).get(data["item_name"], 0)
    mined = data.get("mined", [])
    enough = (count >= parameters.count if parameters.mode == "quantity" else
              bool(mined) and count - initial >= len(mined) and data.get("drops_verified") is True)
    check = data.get("region_check") or {}
    already = parameters.mode == "quantity" and initial >= parameters.count and not mined
    arrival = data.get("entry_evidence") or {}
    target, actual = arrival.get("target"), arrival.get("actual")
    entry_valid = (data.get("entry_reached") is True and isinstance(target, dict) and isinstance(actual, dict)
                   and target == data.get("entry_position") and contains(data["bounds"], target)
                   and all(math.floor(actual[a]) == target[a] for a in ("x", "y", "z"))
                   and abs(actual["y"] - target["y"]) < 0.15
                   and math.hypot(actual["x"] - target["x"] - 0.5, actual["z"] - target["z"] - 0.5) <= 0.2)
    scope = already or (data.get("discovery_complete") is True and bool(mined)
                       and entry_valid
                       and check.get("removed_verified") == len(mined)
                       and (parameters.mode != "whole_vein" or check.get("solid_count") == 0))
    scaffolds = data.get("scaffolds", [])
    recovered = all(s.get("recovered") is True for s in scaffolds) and data.get("cleanup_verified") is True
    return SkillVerification(checks=[
        SkillCheck(criterion="goal_reached", passed=bool(enough),
                   observed={"mode": parameters.mode, "count": count, "initial": initial, "mined": len(mined)}),
        SkillCheck(criterion="same_dimension", passed=dimension == data.get("dimension") == before.get("player", {}).get("dimension"), observed=dimension),
        SkillCheck(criterion="scaffolds_recovered", passed=recovered, observed=scaffolds),
        SkillCheck(criterion="mining_scope_verified", passed=bool(scope), observed=check),
    ])


class RegionVein(_MineVein):
    def __init__(self, runtime, parameters):
        super().__init__(runtime, parameters)
        self.data.update(strategy="region", mode=parameters.mode, batches=0, batch_history=[],
                         scaffolds=[], placed_count=0, cleanup_verified=False, drops_verified=False,
                         entry_position=None, entry_reached=False, entry_batches=0, entry_evidence=None,
                         discovery_complete=False, region_check=None,
                         completion_scope="inventory_target" if parameters.mode == "quantity" else "identified_region")

    async def update_count(self) -> int:
        count = inventory_counts(await self.snapshot()).get(self.data["item_name"], 0)
        self.data.update(current_count=count, remaining=max(0, self.p.count - count) if self.p.count is not None else None,
                         collected=max(0, count - self.data["initial_count"]))
        return count

    def goal_reached(self) -> bool:
        return self.p.mode == "quantity" and self.data["current_count"] >= self.p.count

    def fail(self, code: str, *, uncertain: bool = False) -> None:
        self.data["failure"] = code
        self.progress("incomplete")
        raise ExecutionError(code, uncertain=uncertain)

    def options(self) -> dict:
        return {"target_block": self.data["seed"]["name"],
                "max_target_blocks": max(0, self.p.max_blocks - len(self.data["mined"])),
                "max_clear_blocks": max(0, self.data["clear_budget"]) if self.p.allow_clearing else 0,
                "max_place_blocks": max(0, self.p.max_scaffolds - self.data["placed_count"]),
                "scaffold_block": self.p.scaffold_block, "place_delay_ms": self.p.place_delay_ms,
                **({"tool_name": self.data["tool_name"]} if self.data["tool_name"] else {})}

    def record_batch(self, result: dict, phase: str = "excavate") -> None:
        """先保存真实副作用，再判断批次内部error，失败时仍能看到部分进度。"""
        self.data["entry_batches" if phase == "enter" else "batches"] += 1
        for entry in result.get("dugBlocks", []):
            if entry.get("name") == self.data["seed"]["name"]:
                if not contains(self.data["bounds"], entry["position"]):
                    self.fail("ORE_OUTSIDE_IDENTIFIED_REGION", uncertain=True)
                self.data["mined"].append({"name": entry["name"], "position": position(entry["position"])})
                self.data["blocks_mined"] += 1
            else:
                self.data["clear_budget"] -= 1
                self.data["cleared_blocks"] += 1
        for entry in result.get("placedBlocks", []):
            self.data["placed_count"] += 1
            self.data["cleanup_verified"] = False
            existing = next((s for s in self.data["scaffolds"] if s["position"] == entry["position"]), None)
            if existing:
                existing.update(name=entry["name"], recovered=False)
                existing.pop("removal", None)
            else:
                self.data["scaffolds"].append({"name": entry["name"], "position": position(entry["position"]), "recovered": False})
        self.data["route_steps"] += result.get("steps", 0)
        self.data["batch_history"] = [*self.data["batch_history"], {
            "phase": phase, "dug": len(result.get("dugBlocks", [])), "placed": len(result.get("placedBlocks", [])),
            "remaining": result.get("remaining"), "done": result.get("done"), "error": result.get("error"),
            "sequence": result.get("sequence")}][-8:]
        self.progress("entry_batch_settled" if phase == "enter" else "batch_settled")

    async def identify_region(self) -> dict:
        """区域模式按已加载方块识别，不使用旧六邻接的可见/暴露筛选。"""
        self.progress("identifying_region")
        candidates = []
        for source in self.data["sources"]:
            if self.p.seed_position:
                blocks = [{"name": source, "position": self.p.seed_position.model_dump()}]
            else:
                result = await self.call("find_block", {"block_name": source, "radius": self.p.search_radius, "max_results": 16})
                self.data["candidates_truncated"] |= bool(result.get("truncated"))
                blocks = result.get("blocks", [])
            for block in blocks:
                point = position(block.get("position"))
                if block.get("name") == source and distance(point, self.data["origin"]) <= self.p.search_radius:
                    candidates.append({"name": source, "position": point})
        candidates.sort(key=lambda e: distance(self.data["origin"], e["position"]))
        for candidate in candidates[:16]:
            try:
                result = await self.call("inspect_excavation_region", {"position": candidate["position"],
                    "block_name": candidate["name"], "radius": self.p.vein_radius, "max_volume": self.p.max_volume})
            except ExecutionError as error:
                if error.uncertain or error.code != "BLOCK_CHANGED":
                    raise
                continue
            self.data["seed"] = candidate
            return result
        self.fail("ORE_SEED_NOT_FOUND")

    async def enter_region(self) -> None:
        bounds = self.data["bounds"]
        own, _ = player(await self.snapshot())
        target = self.p.entry_position.model_dump() if self.p.entry_position else self.data["entry_position"] or {
            a: min(bounds["max"][a], max(bounds["min"][a], math.floor(own[a]))) for a in ("x", "y", "z")}
        self.data["entry_position"] = target
        if not contains(bounds, target):
            self.fail("INVALID_ENTRY_POSITION")
        self.progress("entering_region")
        # 进入阶段有界续接，清障/矿石/垫块与后续开挖共享总预算。
        for _ in range(self.p.max_route_steps):
            remaining_steps = self.p.max_route_steps - self.data["route_steps"]
            if remaining_steps <= 0:
                self.fail("MINING_STEP_LIMIT")
            result = await self.call("excavate_region_batch", {"bounds": bounds, "phase": "enter",
                "entry_position": target, "max_blocks": self.p.batch_size,
                "max_steps": min(16, remaining_steps), **self.options()})
            self.record_batch(result, "enter")
            error = (result.get("error") or {}).get("code")
            if error and error not in {"BATCH_BLOCK_LIMIT", "BATCH_STEP_LIMIT"}:
                if self.p.mode == "quantity" and result.get("dugBlocks"):
                    await self.pickup_batch()
                self.fail(error)
            if result.get("entryReached") is True:
                actual, _ = player(await self.snapshot())
                feet = {a: math.floor(actual[a]) for a in ("x", "y", "z")}
                if feet != target or abs(actual["y"] - target["y"]) >= 0.15 or math.hypot(actual["x"] - target["x"] - 0.5,
                                               actual["z"] - target["z"] - 0.5) > 0.2:
                    self.fail("REGION_ENTRY_UNCONFIRMED")
                self.data.update(entry_reached=True, entry_evidence={"target": target, "actual": actual})
                self.progress("region_entered")
                if self.p.mode == "quantity" and self.data["mined"]:
                    await self.pickup_batch()
                return
            if not result.get("steps") and not result.get("dugBlocks"):
                self.fail("NO_PROGRESS")
        self.fail("MINING_STEP_LIMIT")

    async def live_drops(self) -> list[dict]:
        own, _ = player(await self.snapshot())
        result = await self.call("nearby_entities", {})
        if result.get("available") is False or result.get("truncated") is True:
            self.fail("DROP_SCAN_INCOMPLETE")
        drops = [e for e in result.get("items", []) if e.get("itemName") == self.data["item_name"]
                 and e.get("valid") is not False and isinstance(e.get("id"), int)
                 and contains(self.data["bounds"], position(e.get("position")), 3)]
        drops.sort(key=lambda e: distance(own, position(e["position"])))
        return drops

    async def pickup_batch(self) -> None:
        self.progress("picking_up")
        # 一批最多8块；允许合并、ID变化和短暂延迟，但消失本身不是拾取证据。
        required = self.data["initial_count"] + len(self.data["mined"])
        for attempt in range(16):
            count = await self.update_count()
            drops = await self.live_drops()
            if not drops and count >= required:
                self.data["drops_verified"] = True
                return
            if not drops:
                if attempt >= 4:
                    self.fail("PICKUP_NOT_CONFIRMED", uncertain=True)
                await asyncio.sleep(0.25)
                continue
            drop = drops[0]
            target = position(drop["position"])
            # 高处矿石挖完后先回收自身垫柱，不能要求旧寻路穿过自己的实心垫块。
            own, _ = player(await self.snapshot())
            if target["y"] < own["y"] and any(not s["recovered"] for s in self.data["scaffolds"]):
                await self.recover_scaffolds()
                continue
            # 先开通路径再调用拾取，避免让collect_item在不可达位置等待至uncertain。
            if not await self.reach(target, "pickup", entity_id=drop["id"]):
                # 导航期间掉落实体可能合并或被动拾取；先核对新ID和库存。
                refreshed = await self.live_drops()
                if not any(e["id"] == drop["id"] for e in refreshed):
                    continue
                self.data["last_pickup_target"] = target
                self.fail("DROP_UNREACHABLE")
            refreshed = await self.live_drops()
            if not any(e["id"] == drop["id"] for e in refreshed):
                continue
            try:
                previous = await self.update_count()
                await self.call("collect_item", {"item_name": self.data["item_name"], "entity_id": drop["id"], "radius": 8})
                if await self.update_count() <= previous:
                    self.fail("PICKUP_NOT_CONFIRMED", uncertain=True)
            except ExecutionError as error:
                if error.uncertain or error.code not in {"ITEM_ENTITY_MISSING", "OUT_OF_RANGE"}:
                    raise
        self.fail("PICKUP_STEP_LIMIT")

    async def fixed_read(self, bounds: dict) -> dict:
        result = await self.call("inspect_excavation_region", {"bounds": bounds, "block_name": self.data["seed"]["name"]})
        if result.get("complete") is not True or not isinstance(result.get("remaining"), list):
            self.fail("INVALID_REGION_RECHECK", uncertain=True)
        if result.get("bounds") != bounds or result.get("solidCount") != len(result["remaining"]):
            self.fail("INVALID_REGION_RECHECK", uncertain=True)
        return result

    async def recover_scaffolds(self) -> None:
        self.progress("recovering_scaffolds")
        for scaffold in reversed(self.data["scaffolds"]):
            if scaffold["recovered"]:
                continue
            point = scaffold["position"]
            single = {"min": point, "max": point}
            result = await self.fixed_read(single)
            if not result["remaining"]:
                scaffold.update(recovered=True, removal="already_air")
                continue
            if result["remaining"][0]["name"] != scaffold["name"]:
                self.fail("SCAFFOLD_CHANGED")
            own, _ = player(await self.snapshot())
            feet = {a: math.floor(own[a]) for a in own}
            if feet["x"] == point["x"] and feet["z"] == point["z"] and feet["y"] == point["y"] + 1:
                # 只移除记账的这一格垫块；Node仍核验下一格支撑和落地。
                await self.call("terrain_step", {"direction": "down", "max_clear_blocks": 1,
                                                 "max_place_blocks": 0,
                    **({"tool_name": self.data["tool_name"]} if self.data["tool_name"] else {})})
            else:
                inspected = await self.inspect(point)
                if not inspected or inspected.get("visible") is not True or own["y"] > point["y"]:
                    candidates = await self.call("find_interaction_positions", {"position": point, "radius": 3, "max_results": 6})
                    reached = False
                    for candidate in candidates.get("candidates", [])[:3]:
                        stand = position(candidate["position"])
                        if stand["y"] > point["y"]:
                            continue
                        try:
                            await self.call("goto_position", {**{a: math.floor(stand[a]) for a in stand}, "arrival_range": 0, "wait_seconds": 3})
                        except ExecutionError as error:
                            if error.uncertain or error.code not in {"NAVIGATION_FAILED", "MOVEMENT_REJECTED"}:
                                raise
                            continue
                        own, _ = player(await self.snapshot())
                        inspected = await self.inspect(point)
                        if own["y"] <= point["y"] and inspected and inspected.get("visible") is True:
                            reached = True
                            break
                    if not reached:
                        self.fail("SCAFFOLD_UNREACHABLE")
                await self.call("mine_block", {"position": point, "block_name": scaffold["name"],
                    **({"tool_name": self.data["tool_name"]} if self.data["tool_name"] else {})})
            if (await self.fixed_read(single))["remaining"]:
                self.fail("SCAFFOLD_REMOVAL_UNCONFIRMED", uncertain=True)
            scaffold.update(recovered=True, removal="verified_air")
            self.progress("scaffold_recovered")
        self.data["cleanup_verified"] = True

    async def run(self) -> dict:
        try:
            return await self.run_region()
        except ExecutionError as error:
            # 不确定/取消后禁止擅自继续回收；保留位置供人工或新任务检查。
            self.data["failure"] = error.code
            self.progress("incomplete")
            raise

    async def prepare_resources(self) -> dict | None:
        world = await self.snapshot()
        self.data["origin"], self.data["dimension"] = player(world)
        self.data["search_center"] = self.data["origin"]
        self.data["clear_budget"] = self.p.max_clear_blocks if self.p.allow_clearing else 0
        self.data["item_name"] = await self.resolve(self.p.resource, "item")
        self.data["initial_count"] = inventory_counts(world).get(self.data["item_name"], 0)
        await self.update_count()
        if self.goal_reached():
            self.data["cleanup_verified"] = True
            self.progress("verifying")
            return self.data
        args = {"item_name": self.data["item_name"], "max_results": 16}
        if self.p.block_name:
            args["block_name"] = await self.resolve(self.p.block_name, "block")
        sources = await self.call("inspect_mining_sources", args)
        self.data["sources"] = [s["name"] for s in sources.get("sources", [])][:4]
        self.data["sources_truncated"] = bool(sources.get("truncated")) or len(sources.get("sources", [])) > 4
        if not self.data["sources"]:
            self.fail("MINING_SOURCE_UNKNOWN" if sources.get("available") is not True else "MINING_SOURCE_MISMATCH")
        if self.p.tool_name:
            self.data["tool_name"] = await self.resolve(self.p.tool_name, "item")
        return None

    async def prepare_region(self) -> dict | None:
        ready = await self.prepare_resources()
        if ready is not None:
            return ready
        region = await self.identify_region()
        self.data.update(bounds=region.get("bounds"), discovery_complete=region.get("complete") is True,
                         region_volume=region.get("volume"), identified_targets=region.get("targetCount"),
                         discovery_reason=region.get("reason"))
        self.progress("region_identified")
        if not self.data["discovery_complete"]:
            self.fail("REGION_DISCOVERY_INCOMPLETE")
        if self.p.mode == "whole_vein" and (region["targetCount"] > self.p.max_blocks or
                region["solidCount"] - region["targetCount"] > self.data["clear_budget"]):
            self.fail("REGION_BUDGET_INSUFFICIENT")
        initial = await self.fixed_read(self.data["bounds"])
        if initial["solidCount"] != region["solidCount"] or initial["targetCount"] != region["targetCount"]:
            self.fail("REGION_CHANGED")

    async def run_region(self) -> dict:
        continuation = self.runtime.continuation()
        if continuation and continuation.get("kind") == "work_recovery":
            from app.orchestration import work_recovery
            self.data.update(copy.deepcopy(continuation["data"]))
            checked = await self.fixed_read(self.data["bounds"])
            try:
                work_recovery.check_scope(work_recovery.value({"work_progress": continuation}), checked)
            except work_recovery.ProgressError as error:
                self.fail(error.code)
        else:
            ready = await self.prepare_region()
            if ready is not None:
                return ready
        await self.enter_region()
        for _ in range(max(0, self.p.max_batches - self.data["batches"])):
            await self.update_count()
            if self.goal_reached():
                break
            if self.data["route_steps"] >= self.p.max_route_steps:
                self.fail("MINING_STEP_LIMIT")
            options = self.options()
            if options["max_target_blocks"] == 0 and self.p.mode == "quantity":
                self.fail("TARGET_BLOCK_LIMIT")
            # 库存接近目标时缩小批次；通道方块仍占用本批数量。
            size = min(self.p.batch_size, max(1, self.p.count - self.data["current_count"])) if self.p.count else self.p.batch_size
            # 拾取可能走出区域；重新进入原入口后才允许开始下一批。
            own, _ = player(await self.snapshot())
            if not contains(self.data["bounds"], {a: math.floor(own[a]) for a in own}):
                await self.enter_region()
                options = self.options()
            if self.data["route_steps"] >= self.p.max_route_steps:
                self.fail("MINING_STEP_LIMIT")
            result = await self.call("excavate_region_batch", {"bounds": self.data["bounds"], "phase": "excavate",
                "max_blocks": size, "max_steps": min(16, self.p.max_route_steps - self.data["route_steps"]), **options})
            self.record_batch(result)
            if result.get("dugBlocks") and self.p.mode == "quantity":
                await self.pickup_batch()
            error = (result.get("error") or {}).get("code")
            # 普通批次上限允许续接；真正失败在保留/拾取已挖物品后停止。
            if error and error not in {"BATCH_BLOCK_LIMIT", "BATCH_STEP_LIMIT"}:
                self.fail(error)
            if result.get("done") is True:
                self.data["vein_exhausted"] = True
                break
            if self.goal_reached():
                break
            if not result.get("dugBlocks") and not result.get("steps"):
                self.fail("NO_PROGRESS")
        else:
            self.fail("EXCAVATION_BATCH_LIMIT")
        await self.recover_scaffolds()
        if self.data["mined"]:
            await self.pickup_batch()
        checked = await self.fixed_read(self.data["bounds"])
        remaining = {key(e["position"]) for e in checked["remaining"]}
        self.data["region_check"] = {"solid_count": checked["solidCount"], "target_count": checked["targetCount"],
            "removed_verified": sum(key(e["position"]) not in remaining for e in self.data["mined"])}
        await self.update_count()
        if self.p.mode == "quantity" and not self.goal_reached():
            self.fail("VEIN_INSUFFICIENT")
        if self.p.mode == "whole_vein" and checked["solidCount"] != 0:
            self.fail("REGION_NOT_CLEARED")
        self.progress("verifying")
        return self.data
