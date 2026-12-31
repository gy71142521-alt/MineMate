"""按树根→向上砍→每轮跳搭三格→回收原木垫柱的确定性流程。"""
import asyncio
import math
import copy

from app.execution.manager import ExecutionError, inventory_counts
from ..base import Skill
from ..explore_and_find import distance, player, position
from ..models import SkillCheck, SkillVerification
from . import metadata


def at(point: dict, target: dict) -> bool:
    return (all(math.floor(point[a]) == target[a] for a in target)
            and abs(point["y"] - target["y"]) < 0.15
            and math.hypot(point["x"] - target["x"] - 0.5, point["z"] - target["z"] - 0.5) <= 0.2)


class ChopTree(Skill):
    name = metadata.NAME
    description = metadata.DESCRIPTION
    parameters = metadata.ChopTreeParameters
    preconditions = metadata.PRECONDITIONS
    success_criteria = metadata.SUCCESS_CRITERIA
    required_tools = metadata.REQUIRED_TOOLS

    async def execute(self, runtime, parameters) -> dict:
        return await _ChopTree(runtime, parameters).run()

    def verify(self, parameters, data: dict, before: dict, after: dict) -> SkillVerification:
        own, dimension = player(after)
        gained = inventory_counts(after).get(data["item_name"], 0) - inventory_counts(before).get(data["item_name"], 0)
        check = data.get("tree_check") or {}
        return SkillVerification(checks=[
            SkillCheck(criterion="trunk_cleared", passed=len(data["mined"]) == data["tree"]["height"]
                       and check.get("remaining") == [] and check.get("complete") is True
                       and check.get("root") == data["tree"]["root"] and check.get("height") == data["tree"]["height"], observed=check),
            SkillCheck(criterion="logs_collected", passed=gained >= data["tree"]["height"],
                       observed={"item": data["item_name"], "gained": gained, "required": data["tree"]["height"]}),
            SkillCheck(criterion="scaffolds_recovered", passed=all(e.get("recovered") is True for e in data["scaffolds"]),
                       observed=data["scaffolds"]),
            SkillCheck(criterion="returned_to_ground", passed=at(own, data["tree"]["root"])
                       and check.get("ground") == data["tree"]["ground"], observed={"position": own, "ground": check.get("ground")}),
            SkillCheck(criterion="same_dimension", passed=dimension == data["dimension"] == before.get("player", {}).get("dimension"), observed=dimension),
        ])


class _ChopTree:
    def __init__(self, runtime, parameters):
        self.runtime, self.p, self.serial = runtime, parameters, 0
        self.data = {"stage": "inspecting_tree", "tree": None, "item_name": None, "dimension": None,
                     "initial_count": 0, "current_count": 0, "mined": [], "scaffolds": [],
                     "clear_budget": parameters.max_clear_blocks, "cleared_blocks": 0, "route_steps": 0,
                     "climbs": 0, "climb_rounds": 0, "tree_check": None}

    def progress(self, stage: str) -> None:
        self.data["stage"] = stage
        self.runtime.report_progress(self.data)

    def fail(self, code: str, *, uncertain: bool = False) -> None:
        raise ExecutionError(code, uncertain=uncertain)

    async def call(self, tool: str, arguments: dict) -> dict:
        self.serial += 1
        return (await self.runtime.call(tool, arguments, operation_id=f"tree_{self.serial}", wait_seconds=75))["data"]

    async def world(self) -> dict:
        world = await self.runtime.snapshot()
        _, dimension = player(world)
        if self.data["dimension"] is not None and dimension != self.data["dimension"]:
            self.fail("DIMENSION_CHANGED")
        counts = inventory_counts(world)
        self.data["current_count"] = counts.get(self.data["item_name"], 0)
        return world

    async def resolve(self, query: str, kind: str) -> str:
        result = await self.call("resolve_resource", {"query": query, "kind": kind})
        candidates = result.get("candidates") or []
        if result.get("ambiguous") is not False or not candidates:
            self.fail("RESOURCE_AMBIGUOUS" if candidates else "RESOURCE_UNKNOWN")
        return candidates[0]["name"]

    def record(self, result: dict) -> None:
        tree = self.data["tree"]
        for block in result.get("dugBlocks", []):
            if block["name"] == self.data["item_name"]:
                scaffold = next((e for e in self.data["scaffolds"] if not e["recovered"] and e["position"] == block["position"]), None)
                if scaffold:
                    scaffold["recovered"] = True
                elif any(block["position"] == e["position"] for e in tree["trunk"]) and not any(block["position"] == e["position"] for e in self.data["mined"]):
                    self.data["mined"].append(block)
                else:
                    self.fail("TREE_CHANGED", uncertain=True)
            else:
                self.data["cleared_blocks"] += 1
                self.data["clear_budget"] -= 1
        for block in result.get("placedBlocks", []):
            self.data["scaffolds"].append({**block, "recovered": False})
            self.data["climbs"] += 1
        self.data["route_steps"] += result.get("steps", 0)
        self.progress(self.data["stage"])

    async def approach(self, tree: dict, origin: dict) -> None:
        root = tree["root"]
        stand = tree.get("approach")
        if stand and not self.runtime.continuation():
            if not all(math.floor(origin[k]) == stand[k] for k in "xyz"):
                self.progress("approaching_tree")
                options = {"canopy_descent": True} if tree.get("crown") or origin["y"] > stand["y"] else {}
                await self.call("goto_position", {**stand, **options, "arrival_range": 0, "wait_seconds": 8})
                self.data["route_steps"] += 1
                own, _ = player(await self.world())
                if not all(math.floor(own[k]) == stand[k] for k in "xyz"):
                    self.fail("TREE_APPROACH_UNCONFIRMED")
            # 树叶可能遮住树根。再次检查整棵树，后续逐步清叶并逐块核对视线。
            check = await self.call("inspect_tree", {"root_position": root, "block_name": tree["blockName"],
                                                     "max_height": self.p.max_height})
            if check.get("trunk") != tree["trunk"] or check.get("ground") != tree["ground"]:
                self.fail("TREE_CHANGED")
            return
        if distance(origin, root) <= 4 and abs(origin["y"] - root["y"]) <= 1:
            return
        self.progress("approaching_tree")
        options = {"canopy_descent": True} if origin["y"] > root["y"] + 1 else {}
        stands = await self.call("find_interaction_positions", {
            "position": root, "radius": 3, "max_results": 16, **options})
        candidates = [c for c in stands.get("candidates", []) if c.get("pathStatus") != "no_path"
                      and c["position"]["y"] == root["y"]]
        # 优先同层、与树根相邻的落脚格，远途先绕行，最后几步才进入逐格控制。
        candidates.sort(key=lambda c: (c.get("pathStatus") != "route_found",
                                       c.get("interactionDistance", distance(c["position"], root))))
        for candidate in candidates[:2]:
            if self.data["route_steps"] + 1 >= self.p.max_route_steps:
                self.fail("TREE_ROUTE_LIMIT")
            goal = {k: math.floor(candidate["position"][k]) for k in "xyz"}
            self.data["route_steps"] += 1
            try:
                await self.call("goto_position", {**goal, **options, "arrival_range": 0, "wait_seconds": 8})
            except ExecutionError as error:
                if error.uncertain or error.code not in {"NAVIGATION_FAILED", "TARGET_OCCUPIED"}:
                    raise
                continue
            own, _ = player(await self.world())
            if not all(math.floor(own[k]) == goal[k] for k in "xyz"):
                self.fail("TREE_APPROACH_UNCONFIRMED")
            checked = await self.call("inspect_block", {"position": root})
            if checked.get("name") != tree["blockName"]:
                self.fail("TREE_CHANGED")
            if checked.get("visible") is True:
                return
        if candidates or abs(origin["y"] - root["y"]) > 1:
            self.fail("TREE_NO_SAFE_APPROACH")

    async def descend_trunk(self, tree: dict) -> None:
        leaves = tree["crown"]["leaves"]
        if len(leaves) > self.data["clear_budget"]:
            self.fail("TREE_CLEAR_LIMIT")
        column = [*leaves, *reversed(tree["trunk"])]
        if self.data["route_steps"] + len(column) > self.p.max_route_steps:
            self.fail("TREE_ROUTE_LIMIT")
        self.progress("descending_trunk")
        for block, support in zip(column, [*column[1:], tree["ground"]]):
            point = block["position"]
            own, _ = player(await self.world())
            if any(math.floor(own[k]) != point[k] + (k == "y") for k in "xyz"):
                self.fail("TREE_APPROACH_UNCONFIRMED")
            for cell in (block, support):
                observed = await self.call("inspect_block", {"position": cell["position"]})
                if observed.get("name") != cell["name"]:
                    self.fail("TREE_CHANGED")
            result = await self.call("terrain_step", {
                "direction": "down", "target_block": block["name"], "max_target_blocks": 1,
                "max_clear_blocks": 0, "max_place_blocks": 0, **self.tool()})
            if result.get("dugBlocks") != [block] or result.get("placedBlocks") != []:
                self.fail("TREE_DIG_UNCONFIRMED", uncertain=True)
            self.record({**result, "steps": 1})
            if not at(player(await self.world())[0], point):
                self.fail("TREE_DESCENT_UNCONFIRMED")

    async def enter(self, target: dict) -> None:
        self.progress("entering_root")
        centering_attempts = 0
        for _ in range(self.p.max_route_steps):
            left = self.p.max_route_steps - self.data["route_steps"]
            if left <= 0:
                self.fail("TREE_ROUTE_LIMIT")
            args = {"bounds": self.data["tree"]["bounds"], "phase": "enter", "entry_position": target,
                    "max_blocks": 4, "max_steps": min(16, left), "target_block": self.data["item_name"],
                    "max_target_blocks": self.data["tree"]["height"] - len(self.data["mined"]),
                    "max_clear_blocks": max(0, self.data["clear_budget"]), "max_place_blocks": 0, **self.tool()}
            result = await self.call("excavate_region_batch", args)
            self.record(result)
            error = (result.get("error") or {}).get("code")
            if error and error not in {"BATCH_BLOCK_LIMIT", "BATCH_STEP_LIMIT"}:
                self.fail(error)
            if result.get("entryReached") is True:
                own, _ = player(await self.world())
                if not at(own, target):
                    # HTTP往返期间仍有物理帧；边界处残余惯性可能把0.2容差推过。
                    # 只在仍处同一脚部格时复用原控制器有界居中，不放宽验收容差。
                    if centering_attempts < 3 and all(math.floor(own[a]) == target[a] for a in target):
                        centering_attempts += 1
                        self.progress("centering_root")
                        continue
                    self.fail("TREE_ENTRY_UNCONFIRMED")
                return
            if not result.get("steps") and not result.get("dugBlocks"):
                self.fail("NO_PROGRESS")
        self.fail("TREE_ROUTE_LIMIT")

    def tool(self) -> dict:
        return {"tool_name": self.data["tool_name"]} if self.data.get("tool_name") else {}

    async def collect(self, required: int, *, allow_move: bool) -> None:
        self.progress("picking_up_logs")
        waiting = None
        for attempt in range(16):
            world = await self.world()
            if self.data["current_count"] >= required:
                return
            own, _ = player(world)
            nearby = await self.call("nearby_entities", {})
            drops = [e for e in nearby.get("items", []) if e.get("itemName") == self.data["item_name"]
                     and e.get("valid") is not False and isinstance(e.get("id"), int)
                     and distance(position(e.get("position")), self.data["tree"]["root"] if allow_move else own) <= 8]
            if not allow_move:
                drops = [e for e in drops if math.hypot(e["position"]["x"] - own["x"], e["position"]["z"] - own["z"]) < 0.4
                         and abs(e["position"]["y"] - own["y"]) < 0.5]
            drops.sort(key=lambda e: distance(own, e["position"]))
            if not drops:
                if attempt >= 5:
                    self.fail("LOG_PICKUP_NOT_CONFIRMED", uncertain=True)
                await asyncio.sleep(0.2)
                continue
            target = drops[0]
            raised = target["position"]["y"] - own["y"] > 1.5
            if raised:
                # 正在下落的原木常自行入包。落稳后再核对实体和承托叶，逐层清理。
                point = {k: math.floor(target["position"][k]) for k in "xyz"}
                if waiting != (target["id"], point):
                    waiting = (target["id"], point)
                    await asyncio.sleep(0.45)
                    continue
                if allow_move and self.data["clear_budget"] > 0:
                    result = await self.call("clear_path", {"position": point, "log_entity_id": target["id"],
                                                             "max_blocks": 1, "max_distance": 8})
                    if result.get("cleared") == 1:
                        self.data["cleared_blocks"] += 1
                        self.data["clear_budget"] -= 1
                        waiting = None
                        await asyncio.sleep(0.25)
                        continue
            elif allow_move and self.data["clear_budget"] > 0 and distance(own, target["position"]) > 1.5:
                result = await self.call("clear_path", {"position": {a: math.floor(target["position"][a]) for a in ("x", "y", "z")},
                    "max_blocks": min(2, self.data["clear_budget"]), "max_distance": 8})
                cleared = result.get("cleared", 0)
                self.data["cleared_blocks"] += cleared
                self.data["clear_budget"] -= cleared
            previous = self.data["current_count"]
            try:
                await self.call("collect_item", {"item_name": self.data["item_name"], "entity_id": target["id"], "radius": 8})
            except ExecutionError as error:
                if error.uncertain or error.code not in {"ITEM_ENTITY_MISSING", "OUT_OF_RANGE"}:
                    raise
                continue
            await self.world()
            if self.data["current_count"] <= previous:
                self.fail("LOG_PICKUP_NOT_CONFIRMED", uncertain=True)
        self.fail("TREE_PICKUP_LIMIT")

    async def climb_three(self) -> None:
        if self.data["climbs"] + 3 > self.p.max_climbs:
            self.fail("TREE_CLIMB_LIMIT")
        own, _ = player(await self.world())
        floor = {a: math.floor(own[a]) for a in ("x", "y", "z")}
        await self.collect(3, allow_move=floor["y"] == self.data["tree"]["root"]["y"])
        await self.enter(floor)
        self.progress("climbing_three_logs")
        for _ in range(3):
            result = await self.call("terrain_step", {"direction": "up", "scaffold_block": self.data["item_name"],
                "place_delay_ms": self.p.place_delay_ms, "max_clear_blocks": max(0, self.data["clear_budget"]),
                "max_place_blocks": 1, **self.tool()})
            self.record(result)
        self.data["climb_rounds"] += 1

    async def recover(self) -> None:
        self.progress("recovering_log_pillar")
        for scaffold in reversed(self.data["scaffolds"]):
            if scaffold["recovered"]:
                continue
            own, _ = player(await self.world())
            p = scaffold["position"]
            if not at(own, {**p, "y": p["y"] + 1}):
                self.fail("TREE_PILLAR_POSITION_CHANGED")
            block = await self.call("inspect_block", {"position": p})
            if block.get("name") != scaffold["name"]:
                self.fail("TREE_SCAFFOLD_CHANGED")
            result = await self.call("terrain_step", {"direction": "down", "max_clear_blocks": 1, "max_place_blocks": 0, **self.tool()})
            self.record(result)
            if (await self.call("inspect_block", {"position": p})).get("name") not in {"air", "cave_air", "void_air"}:
                self.fail("TREE_RECOVERY_UNCONFIRMED", uncertain=True)

    async def run(self) -> dict:
        try:
            return await self.execute()
        except ExecutionError as error:
            self.data["failure"] = error.code
            self.progress("incomplete")
            raise

    async def execute(self) -> dict:
        world = await self.world()
        _, self.data["dimension"] = player(world)
        continuation = self.runtime.continuation()
        if continuation and continuation.get("kind") == "work_recovery":
            from app.orchestration import work_recovery
            self.data.update(copy.deepcopy(continuation["data"]))
            tree = self.data["tree"]
            checked = await self.call("inspect_tree", {"root_position": tree["root"], "block_name": tree["blockName"], "height": tree["height"]})
            try:
                work_recovery.check_scope(work_recovery.value({"work_progress": continuation}), checked)
            except work_recovery.ProgressError as error:
                self.fail(error.code)
        else:
            args = {"radius": self.p.search_radius, "max_height": self.p.max_height}
            if self.p.root_position:
                args["root_position"] = self.p.root_position.model_dump()
            if self.p.block_name:
                args["block_name"] = await self.resolve(self.p.block_name, "block")
            from ..scouting import MAX_WAYPOINTS, scout
            origin, _ = player(world)
            for leg in range(MAX_WAYPOINTS + 1):
                try:
                    tree = await self.call("inspect_tree", args)
                    break
                except ExecutionError as error:
                    if (error.uncertain or error.code != "TREE_NOT_FOUND" or self.p.root_position
                            or not self.p.explore or leg == MAX_WAYPOINTS or self.data["route_steps"] >= self.p.max_route_steps):
                        raise
                    await scout(self, origin, trees=True, block=args.get("block_name"))
                    self.data["route_steps"] += 1
                    world = await self.world()
            if tree.get("complete") is not True or tree.get("shape") != "single_column" or not tree.get("trunk"):
                self.fail("INVALID_TREE_RESULT")
            self.data.update(tree=tree, item_name=tree["itemName"], initial_count=inventory_counts(world).get(tree["itemName"], 0))
        source = await self.call("inspect_mining_sources", {"item_name": tree["itemName"], "block_name": tree["blockName"], "max_results": 16})
        if not any(e.get("name") == tree["blockName"] for e in source.get("sources", [])):
            self.fail("MINING_SOURCE_MISMATCH")
        if self.p.tool_name:
            self.data["tool_name"] = await self.resolve(self.p.tool_name, "item")
        await self.approach(tree, player(world)[0])
        if tree.get("crown") and not continuation:
            await self.descend_trunk(tree)
        await self.enter(tree["root"])
        for _ in range(tree["height"] + self.p.max_climbs):
            remaining = [b for b in tree["trunk"] if not any(b["position"] == e["position"] for e in self.data["mined"])]
            if not remaining:
                break
            target = remaining[0]
            own, _ = player(await self.world())
            if distance({**own, "y": own["y"] + 1.5}, {**target["position"], "x": target["position"]["x"] + 0.5,
                         "y": target["position"]["y"] + 0.5, "z": target["position"]["z"] + 0.5}) > 4.5:
                await self.climb_three()
                continue
            self.progress("chopping_upwards")
            result = await self.call("mine_block", {"position": target["position"], "block_name": target["name"], **self.tool()})
            if result.get("blockRemoved") is not True:
                self.fail("TREE_DIG_UNCONFIRMED", uncertain=True)
            self.record({"dugBlocks": [target]})
        else:
            self.fail("TREE_STEP_LIMIT")
        await self.recover()
        await self.collect(self.data["initial_count"] + tree["height"], allow_move=True)
        await self.enter(tree["root"])
        self.progress("verifying")
        check = await self.call("inspect_tree", {"root_position": tree["root"], "block_name": tree["blockName"], "height": tree["height"]})
        self.data["tree_check"] = check
        await self.world()
        return self.data
