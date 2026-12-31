"""定量浅层探采。只从可导航的入口向前、斜下推进，走原入口回地面。"""
import math

from app.execution.manager import ExecutionError, inventory_counts
from ..explore_and_find import distance, player
from ..models import SkillCheck, SkillVerification
from ..scouting import MAX_WAYPOINTS, scout
from .region import RegionVein
from .skill import key

OPPOSITE = {"north": "south", "south": "north", "east": "west", "west": "east"}


def feet(position: dict) -> dict:
    return {k: math.floor(position[k]) for k in "xyz"}


def verify_prospect(p, data: dict, before: dict, after: dict) -> SkillVerification:
    item = data["item_name"]
    count = inventory_counts(after).get(item, 0)
    initial = inventory_counts(before).get(item, 0)
    own, dimension = player(after)
    mined = data["mined"]
    removed = {key(b["position"]) for b in mined if b["name"] in data["sources"]}
    scope = (len(removed) == len(mined) <= p.max_blocks and data["cleared_blocks"] <= p.max_clear_blocks
             and data["route_steps"] <= p.max_route_steps and not data["placed_count"]
             and removed == {key(pos) for pos in data["checked_air"]})
    returned = not mined or (data["returned"] and feet(own) == data["last_entrance"])
    return SkillVerification(checks=[
        SkillCheck(criterion="goal_reached", passed=count >= p.count and (initial >= p.count or bool(mined)),
                   observed={"item": item, "before": initial, "after": count, "required": p.count}),
        SkillCheck(criterion="same_dimension", passed=player(before)[1] == data["dimension"] == dimension, observed=dimension),
        SkillCheck(criterion="scaffolds_recovered", passed=not data["placed_count"], observed=data["placed_count"]),
        SkillCheck(criterion="mining_scope_verified", passed=bool(scope and returned),
                   observed={"removed": len(removed), "returned": returned, "feet": feet(own)}),
    ])


class Prospect(RegionVein):
    async def reach(self, point: dict, purpose: str, name: str | None = None,
                    entity_id: int | None = None) -> bool:
        # 探采可能已远离第一次勘察的起点。只让 collect_item 就近接触
        # 本段真实掉落，不为捡物品挖新通道，不消耗预留的上行步数。
        own, _ = player(await self.snapshot())
        return purpose == "pickup" and entity_id is not None and distance(own, point) <= 4

    async def walk(self, target: dict, *, confirm_arrival: bool = False) -> None:
        own, _ = player(await self.snapshot())
        if confirm_arrival or feet(own) != target:
            await self.call("goto_position", {**target, "arrival_range": 0, "wait_seconds": 10})
            own, _ = player(await self.snapshot())
            if feet(own) != target:
                self.fail("PROSPECT_ARRIVAL_UNCONFIRMED")

    async def route(self, avoid: dict | None = None) -> tuple[str, dict] | None:
        self.progress("surveying")
        supported = False
        canopy = None
        for source in self.data["sources"]:
            survey = await self.call("inspect_prospect", {
                "block_name": source, "remaining": min(self.data["remaining"], self.p.max_blocks - len(self.data["mined"])),
                "clear_budget": self.data["clear_budget"],
                **({"radius": self.p.search_radius} if "search_radius" in self.p.model_fields_set else {}),
                **({"avoid": avoid} if avoid else {}),
                **({"tool_name": self.data["tool_name"]} if self.data["tool_name"] else {})})
            self.data["scans"] += 1
            supported |= survey.get("supported") is True
            if survey.get("exit"):
                return source, {"exit": survey["exit"]}
            if survey.get("route"):
                return source, survey["route"]
            if survey.get("canopy") and not self.data.get("canopy_cleared"):
                canopy = source, {"canopy": survey["canopy"]}
        if not supported:
            self.fail("PROSPECT_UNSUPPORTED")
        return canopy

    async def clear_canopy(self, path: dict) -> None:
        blocks = path["blocks"]
        if not 1 <= len(blocks) <= min(self.data["clear_budget"], 3):
            self.fail("MINING_CLEAR_LIMIT")
        self.progress("clearing_canopy")
        self.data["canopy_cleared"] = []
        for b in blocks:
            result = await self.call("mine_block", {"block_name": b["name"], "position": b["position"],
                                                    "canopy_exit": path["position"]})
            if not result.get("blockRemoved") or result.get("position") != b["position"]:
                self.fail("PROSPECT_UNCONFIRMED", uncertain=True)
            self.data["clear_budget"] -= 1
            self.data["cleared_blocks"] += 1
            self.data["canopy_cleared"].append(b)

    async def retrace(self, source: str, steps: list[dict]) -> None:
        if not 1 <= len(steps) <= self.p.max_route_steps - self.data["route_steps"]:
            self.fail("MINING_STEP_LIMIT")
        self.progress("returning_to_entrance")
        start = feet(player(await self.snapshot())[0])
        for i, step in enumerate(steps):
            try:
                result = await self.call("terrain_step", {
                    "direction": step["direction"], "mode": step["mode"], "prospect_from": start,
                    "target_block": source, "max_target_blocks": 0, "max_clear_blocks": 0, "max_place_blocks": 0})
            except ExecutionError as error:
                # 回程本步禁止挖放。确定移动失败且仍在本步两端时，仅允许一次
                # 普通无破坏导航到本级台阶。保留原失败记录和剩余回程预算。
                if (error.uncertain or error.code != "TERRAIN_MOVE_FAILED" or self.data.get("return_recovery")
                        or self.data["route_steps"] + len(steps) - i >= self.p.max_route_steps):
                    raise
                own, _ = player(await self.snapshot())
                if feet(own) not in (start, step["position"]):
                    raise
                self.data["return_recovery"] = {"from": start, "to": step["position"], "reason": error.code}
                self.data["route_steps"] += 1
                await self.walk(step["position"], confirm_arrival=True)
            else:
                if (result.get("dugBlocks") != [] or result.get("placedBlocks") != []
                        or feet(result["position"]) != step["position"]):
                    self.fail("PROSPECT_RETURN_UNCONFIRMED", uncertain=True)
            start = step["position"]
            self.data["route_steps"] += 1
        if feet(player(await self.snapshot())[0]) != start:
            self.fail("PROSPECT_RETURN_UNCONFIRMED")

    async def dig(self, source: str, route: dict) -> None:
        entry, steps = route["stand"], route["steps"]
        if not 1 <= len(steps) <= (self.p.max_route_steps - self.data["route_steps"]) // 2:
            self.fail("MINING_STEP_LIMIT")
        self.data.update(last_entrance=entry, returned=False)
        previous = await self.update_count()
        start = entry
        back = []
        mined_before = len(self.data["mined"])
        for step in steps:
            expected = step["blocks"]
            hits = sum(b["name"] == source for b in expected)
            clear = len(expected) - hits
            if (hits > min(self.data["remaining"], self.p.max_blocks - len(self.data["mined"]))
                    or clear > self.data["clear_budget"]):
                self.fail("PROSPECT_CHANGED")
            self.progress("digging_steps")
            result = await self.call("terrain_step", {
                "direction": step["direction"], "mode": step["mode"], "prospect_from": start,
                "target_block": source, "max_target_blocks": hits, "max_clear_blocks": clear, "max_place_blocks": 0,
                **({"tool_name": self.data["tool_name"]} if self.data["tool_name"] else {})})
            actual = result.get("dugBlocks")
            if actual != expected or result.get("placedBlocks") != [] or feet(result["position"]) != step["position"]:
                self.fail("PROSPECT_UNCONFIRMED", uncertain=True)
            self.data["route_steps"] += 1
            self.data["clear_budget"] -= clear
            self.data["cleared_blocks"] += clear
            back.append({"direction": OPPOSITE[step["direction"]], "position": start,
                         "mode": "ascend" if step["mode"] == "descend" else "flat"})
            start = step["position"]
            for block in actual:
                if block["name"] == source:
                    self.data["mined"].append(block)
                    self.data["blocks_mined"] += 1
                    point = block["position"]
                    check = await self.call("inspect_block", {"position": point})
                    if check.get("name") not in {"air", "cave_air", "void_air"}:
                        self.fail("PROSPECT_UNCONFIRMED", uncertain=True)
                    self.data["checked_air"].append(point)
        targets = [b["position"] for b in self.data["mined"][mined_before:]]
        if not targets:
            self.fail("PROSPECT_UNCONFIRMED")
        if await self.update_count() < previous + len(targets):
            self.data["bounds"] = {side: {k: fn(p[k] for p in targets) for k in "xyz"}
                                   for side, fn in (("min", min), ("max", max))}
            await self.pickup_batch()
            await self.walk(start)
        await self.retrace(source, back[::-1])
        self.data.update(returned=True, batches=self.data["batches"] + 1)

    async def run(self) -> dict:
        self.data.update(strategy="prospect", checked_air=[], last_entrance=None, returned=False)
        try:
            if await self.prepare_resources() is not None:
                return self.data
            avoid = None
            for _ in range(self.p.max_batches + MAX_WAYPOINTS + 2):
                await self.update_count()
                if self.goal_reached():
                    self.progress("verifying")
                    return self.data
                if len(self.data["mined"]) >= self.p.max_blocks or self.data["batches"] >= self.p.max_batches:
                    self.fail("TARGET_BLOCK_LIMIT")
                route = await self.route(avoid)
                if not route:
                    await scout(self, self.data["origin"])
                    await self.snapshot()
                    continue
                if route[1].get("canopy"):
                    await self.clear_canopy(route[1]["canopy"])
                    continue
                if route[1].get("exit"):
                    await self.retrace(route[0], route[1]["exit"])
                    continue
                self.progress("approaching_outcrop")
                try:
                    await self.walk(route[1]["stand"])
                except ExecutionError as error:
                    if error.uncertain or error.code not in {"NAVIGATION_FAILED", "TARGET_OCCUPIED"} or avoid:
                        raise
                    # 只在尚未触碰矿体时换入口一次。已开挖的路线不重放。
                    avoid = route[1]["stand"]
                    self.data["blocked_entrance"] = avoid
                    continue
                await self.dig(*route)
            self.fail("EXCAVATION_BATCH_LIMIT")
        except ExecutionError as error:
            self.data["failure"] = error.code
            self.progress("incomplete")
            raise
