import asyncio
import copy
import json
from pathlib import Path
import subprocess
import unittest

import httpx

from app.config import Settings
from app.execution.manager import TaskManager
from app.llm_client import LLMError
from app.tool_client import ToolClient
from skills import SkillManager, SkillRequest
from skills.catalog import create_skill_registry
from skills.chop_tree import ChopTree, ChopTreeParameters
from test_gather_resource import GatheringNode


class TreeNode(GatheringNode):
    def __init__(self, catalog, height=10):
        super().__init__(catalog)
        self.location = {"x": 0.5, "y": 64, "z": 0.5}
        self.root = {"x": 3, "y": 64, "z": 0}
        self.trunk = [{"name": "oak_log", "position": {**self.root, "y": 64 + i}} for i in range(height)]
        self.blocks = copy.deepcopy(self.trunk)
        self.scaffolds = []
        self.auto_pickup = True
        self.log_in_leaves = False
        self.tree_error = None
        self.crown = None
        self.changed_scaffold = self.changed_ground = self.missing_drop = self.uncertain_up = False
        self.up_calls = 0

    def handle(self, request):
        response = super().handle(request)
        if request.url.path != "/api/tools/execute":
            return response
        payload = json.loads(request.content)
        name, args = payload["tool"], payload["arguments"]
        result = response.json()["data"]
        if not result["success"]:
            return response
        data = result["data"]

        def add_log():
            if self.auto_pickup:
                self.inventory["oak_log"] = self.inventory.get("oak_log", 0) + 1
            else:
                self.pending_drop += 1

        if name == "inspect_scout_route" and self.tree_error == "TREE_NOT_FOUND":
            self.tree_error = None
            data["waypoint"] = {"x": 1, "y": 64, "z": 0}
        if name == "inspect_tree":
            ground = {"name": "dirt", "position": {**self.root, "y": 63}}
            if "height" in args:
                data.update(root=self.root, blockName="oak_log", height=len(self.trunk),
                            remaining=copy.deepcopy(self.blocks + self.scaffolds), complete=True,
                            ground={**ground, "name": "stone"} if self.changed_ground else ground)
            elif self.tree_error:
                result.update(success=False, data=None, error={"code": self.tree_error, "message": "controlled"})
            else:
                data.update(root=self.root, blockName="oak_log", itemName="oak_log", height=len(self.trunk),
                    trunk=copy.deepcopy(self.trunk), bounds={"min": self.root, "max": self.trunk[-1]["position"]},
                    ground=ground, complete=True, shape="single_column")
                if self.crown is not None:
                    data.update(crown={"leaves": self.crown}, approach={
                        **self.root, "y": self.root["y"] + len(self.trunk) + len(self.crown)})
        elif name == "excavate_region_batch":
            target = args["entry_position"]
            cells = [target, {**target, "y": target["y"] + 1}]
            dug = [e for e in self.blocks if e["position"] in cells]
            for e in dug:
                self.blocks.remove(e)
                add_log()
            self.location = {"x": target["x"] + 0.5, "y": target["y"], "z": target["z"] + 0.5}
            data.update(entryReached=True, dugBlocks=copy.deepcopy(dug), placedBlocks=[], steps=1, error=None)
        elif name == "terrain_step":
            p = {a: int(self.location[a]) for a in ("x", "y", "z")}
            if args["direction"] == "up":
                self.up_calls += 1
                if self.inventory.get("oak_log", 0) < 1:
                    result.update(success=False, data=None, error={"code": "ITEM_MISSING", "message": "controlled"})
                else:
                    self.inventory["oak_log"] -= 1
                    block = {"name": "oak_log", "position": p}
                    self.scaffolds.append(block)
                    self.location["y"] += 1
                    data.update(dugBlocks=[], placedBlocks=[copy.deepcopy(block)], steps=0,
                                status="uncertain" if self.uncertain_up else "completed")
            elif self.crown is not None:
                p["y"] -= 1
                b = next(cell for cell in self.crown + self.blocks if cell["position"] == p)
                if b in self.blocks:
                    self.blocks.remove(b)
                    add_log()
                self.location["y"] -= 1
                data.update(dugBlocks=[b], placedBlocks=[])
            else:
                p["y"] -= 1
                block = next(e for e in self.scaffolds if e["position"] == p)
                self.scaffolds.remove(block)
                self.location["y"] -= 1
                add_log()
                data.update(dugBlocks=[copy.deepcopy(block)], placedBlocks=[], steps=0)
        elif name == "inspect_block":
            if self.crown is not None:
                match = next((b for b in self.crown + self.blocks if b["position"] == args["position"]), None)
                data["name"] = match["name"] if match else "stone" if self.changed_ground else "dirt"
            scaffold = next((e for e in self.scaffolds if e["position"] == args["position"]), None)
            if scaffold:
                data["name"] = "chest" if self.changed_scaffold else scaffold["name"]
        elif name == "nearby_entities":
            data.update(available=True, items=[] if self.missing_drop or not self.pending_drop else [{
                "id": 900, "itemName": "oak_log", "itemCount": self.pending_drop, "valid": True,
                "position": {"x": 3.5, "y": 68 if self.log_in_leaves else 64, "z": 0.5}}])
        elif name == "clear_path" and self.log_in_leaves:
            assert args.get("log_entity_id") == 900 and args["max_blocks"] == 1
            data.update(cleared=1, clearedBlocks=[{"name": "oak_leaves", "position": {"x": 3, "y": 67, "z": 0}}])
            self.log_in_leaves = False
        self.receipts[payload["requestId"]]["result"] = copy.deepcopy(result)
        return httpx.Response(200, json={"success": True, "data": result, "error": None})


class ChopTreeTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.root_dir = Path(__file__).resolve().parents[2]
        program = "const {EventEmitter}=require('node:events');const {createToolSystem}=require('./src/tools');const r=createToolSystem(new EventEmitter());console.log(JSON.stringify(r.list()));r.dispose();"
        cls.catalog = json.loads(subprocess.check_output(["node", "-e", program], cwd=cls.root_dir / "minecraft-bot", text=True, encoding="utf-8"))

    async def asyncSetUp(self):
        self.node = TreeNode(self.catalog)
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.block_enter = False

        async def handle(request):
            if self.block_enter and request.url.path == "/api/tools/execute" and json.loads(request.content)["tool"] == "excavate_region_batch":
                self.entered.set()
                await self.release.wait()
            return self.node.handle(request)

        client = ToolClient(Settings("http://node", 1, "127.0.0.1", 8000), httpx.MockTransport(handle))
        self.executor = TaskManager(client, poll_interval=0.001)
        self.manager = SkillManager(create_skill_registry(), self.executor)

    async def asyncTearDown(self):
        await self.executor.close()

    def request(self, arguments=None, **extra):
        return SkillRequest.model_validate({"player": "Steve", "request_id": "tree1", "skill": "chop_tree",
                                           "arguments": arguments or {}, "max_tool_calls": 192, **extra})

    async def finish(self, arguments=None, **extra):
        result = await self.manager.submit(self.request(arguments, **extra))
        return await asyncio.wait_for(self.manager.wait_view(result["execution_id"], "Steve"), 5)

    def names(self):
        return [n for n, _ in self.node.calls]

    def on_crown(self) -> None:
        self.node.crown = [{"name": "oak_leaves", "position": {**self.node.root, "y": 74}}]
        self.node.location.update(x=3.5, y=75)

    async def test_from_crown_checks_each_remaining_support_and_charges_leaf_only(self):
        self.on_crown()
        result = await self.finish({"max_clear_blocks": 1})
        self.assertTrue(result["success"], result.get("error"))
        self.assertEqual(result["data"]["cleared_blocks"], 1)
        self.assertEqual(result["data"]["current_count"], 10)
        self.assertEqual(self.node.up_calls, 0)
        steps = [a for n, a in self.node.calls if n == "terrain_step"]
        self.assertEqual([a["target_block"] for a in steps], ["oak_leaves"] + ["oak_log"] * 10)
        self.assertTrue(all(a["direction"] == "down" and a["max_clear_blocks"] == 0 for a in steps))

    async def test_from_crown_without_clear_budget_stops_before_removal(self):
        self.on_crown()
        result = await self.finish({"max_clear_blocks": 0})
        self.assertEqual(result["error"]["code"], "TREE_CLEAR_LIMIT")
        self.assertNotIn("terrain_step", self.names())

    async def test_from_crown_checks_soil_before_last_log(self):
        self.on_crown()
        self.node.changed_ground = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "TREE_CHANGED")
        self.assertEqual(self.node.blocks, [self.node.trunk[0]])

    async def test_tall_tree_uses_own_logs_in_rounds_of_three_and_recovers_to_original_soil(self):
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["current_count"], 10)
        self.assertEqual(result["data"]["climbs"], 6)
        self.assertEqual(result["data"]["climb_rounds"], 2)
        self.assertTrue(all(s["recovered"] for s in result["data"]["scaffolds"]))
        self.assertEqual(self.node.scaffolds + self.node.blocks, [])
        directions = [a["direction"] for n, a in self.node.calls if n == "terrain_step"]
        self.assertEqual(directions, ["up"] * 6 + ["down"] * 6)
        self.assertTrue(all(a.get("scaffold_block") == "oak_log" for n, a in self.node.calls if n == "terrain_step" and a["direction"] == "up"))
        self.assertTrue(result["verification"]["verified"])

    async def test_explicit_exploration_takes_one_waypoint_and_rechecks_tree(self):
        self.node.tree_error = "TREE_NOT_FOUND"
        self.node.location["x"] = -18.5
        result = await self.finish({"explore": True})
        self.assertTrue(result["success"], result)
        names = self.names()
        self.assertEqual(names[:4], ["inspect_tree", "inspect_scout_route", "goto_position", "get_movement_task"])
        self.assertLess(names.index("inspect_tree", 4), names.index("excavate_region_batch"))
        self.assertEqual(names.count("goto_position"), 1)

    async def test_fixed_tree_cannot_be_replaced_by_exploration(self):
        self.node.tree_error = "TREE_NOT_FOUND"
        result = await self.finish({"explore": True, "root_position": self.node.root})
        self.assertFalse(result["success"])
        self.assertNotIn("goto_position", self.names())

    async def test_canopy_approach_navigates_and_rechecks_before_entering(self):
        self.node.location["y"] += 6
        result = await self.finish()
        self.assertTrue(result["success"], result)
        names = self.names()
        self.assertLess(names.index("goto_position"), names.index("inspect_block"))
        self.assertLess(names.index("inspect_block"), names.index("excavate_region_batch"))
        self.assertTrue(next(args for n, args in self.node.calls if n == "goto_position")["canopy_descent"])

    async def test_no_stand_on_steep_terrain_never_excavates_blindly(self):
        self.node.location["y"] += 6
        self.node.no_stands = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "TREE_NO_SAFE_APPROACH")
        self.assertNotIn("excavate_region_batch", self.names())

    async def test_short_tree_needs_no_scaffold_and_existing_inventory_is_not_goal_credit(self):
        self.node.trunk = self.node.trunk[:4]
        self.node.blocks = copy.deepcopy(self.node.trunk)
        self.node.inventory["oak_log"] = 8
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.inventory["oak_log"], 12)
        self.assertNotIn("terrain_step", self.names())

    async def test_tool_and_source_failures_are_real_and_not_retried(self):
        self.node.mine_error = "TOOL_MISSING"
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "TOOL_MISSING")
        self.assertEqual(self.names().count("mine_block"), 1)
        self.assertNotIn("terrain_step", self.names())

    async def test_source_mismatch_prevents_any_tree_changes(self):
        self.node.source_mismatch = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "MINING_SOURCE_MISMATCH")
        self.assertNotIn("excavate_region_batch", self.names())

    async def test_fake_collection_cannot_supply_scaffolds(self):
        self.node.auto_pickup = False
        self.node.fake_collect = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "LOG_PICKUP_NOT_CONFIRMED")
        self.assertNotIn("terrain_step", self.names())

    async def test_branch_or_height_limit_refused_before_world_changes(self):
        for i, error in enumerate(["UNSUPPORTED_TREE_SHAPE", "TREE_HEIGHT_LIMIT"]):
            self.node.tree_error = error
            result = await self.finish(request_id=f"shape{i}")
            self.assertEqual(result["error"]["code"], error)
        self.assertNotIn("excavate_region_batch", self.names())

    async def test_missing_logs_cannot_be_invented_for_jump_placement(self):
        self.node.auto_pickup = False
        self.node.missing_drop = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "LOG_PICKUP_NOT_CONFIRMED")
        self.assertNotIn("terrain_step", self.names())

    async def test_logs_landing_on_leaves_recheck_before_and_after_clearing(self):
        self.node.trunk = self.node.trunk[:4]
        self.node.blocks = copy.deepcopy(self.node.trunk)
        self.node.auto_pickup = False
        self.node.log_in_leaves = True
        result = await self.finish({"max_clear_blocks": 1})
        self.assertTrue(result["success"], result.get("error"))
        self.assertEqual(result["data"]["cleared_blocks"], 1)
        calls = [s for s in self.names() if s in ("nearby_entities", "clear_path", "collect_item")]
        self.assertEqual(calls, ["nearby_entities", "nearby_entities", "clear_path", "nearby_entities", "collect_item"])

    async def test_collecting_drops_can_supply_first_three_scaffolds(self):
        self.node.auto_pickup = False
        # 上方材料在真实游戏通常被动入包；此测试在首轮手动拾取后恢复该行为。
        old = self.node.handle
        def handle(request):
            response = old(request)
            if request.url.path == "/api/tools/execute" and json.loads(request.content)["tool"] == "collect_item":
                self.node.auto_pickup = True
            return response
        self.node.handle = handle
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertLess(self.names().index("collect_item"), self.names().index("terrain_step"))

    async def test_fake_collection_or_uncertain_dig_does_not_continue(self):
        self.node.uncertain_mining = True
        result = await self.finish()
        self.assertEqual(result["status"], "uncertain")
        self.assertNotIn("terrain_step", self.names())

    async def test_changed_scaffold_is_not_dug_and_outstanding_positions_are_retained(self):
        self.node.changed_scaffold = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "TREE_SCAFFOLD_CHANGED")
        self.assertFalse(all(s["recovered"] for s in result["data"]["scaffolds"]))
        self.assertNotIn("down", [a["direction"] for n, a in self.node.calls if n == "terrain_step"])

    async def test_uncertain_placement_never_retries_or_starts_cleanup(self):
        self.node.uncertain_up = True
        result = await self.finish()
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(self.node.up_calls, 1)

    async def test_climb_budget_zero_stops_instead_of_infinite_mining(self):
        result = await self.finish({"max_climbs": 0})
        self.assertEqual(result["error"]["code"], "TREE_CLIMB_LIMIT")
        self.assertNotIn("terrain_step", self.names())

    async def test_final_verification_rejects_fake_inventory_or_changed_soil(self):
        before = self.node.world()
        result = await self.finish()
        after = self.node.world()
        after["inventory"] = []
        checks = ChopTree().verify(ChopTreeParameters(), result["data"], before, after).checks
        self.assertFalse(checks[1].passed)
        result["data"]["tree_check"]["ground"]["name"] = "stone"
        checks = ChopTree().verify(ChopTreeParameters(), result["data"], before, self.node.world()).checks
        self.assertFalse(checks[3].passed)

    async def test_cancel_timeout_and_disconnect_release_shared_lease(self):
        self.block_enter = True
        result = await self.finish(timeout_seconds=0.05)
        self.assertEqual(result["error"]["code"], "TASK_TIMEOUT")
        self.assertFalse(self.node.leased)
        submitted = await self.manager.submit(self.request(request_id="cancel"))
        await asyncio.wait_for(self.entered.wait(), 2)
        result = await self.manager.cancel(submitted["execution_id"], "Steve")
        self.assertEqual(result["status"], "cancelled")
        self.assertFalse(self.node.leased)
        self.assertNotIn("terrain_step", self.names())
        self.node.offline = True
        result = await self.finish(request_id="offline")
        self.assertEqual(result["error"]["code"], "BOT_NOT_READY")

    async def test_strict_parameters_call_limit_and_duplicate_request(self):
        for args in [{"max_height": 33}, {"max_climbs": True}, {"place_delay_ms": 299},
                     {"root_position": {"x": "3", "y": 64, "z": 0}}, {"shell": "run"}]:
            with self.assertRaises(LLMError):
                await self.manager.submit(self.request(args))
        result = await self.finish(max_tool_calls=1)
        self.assertEqual(result["error"]["code"], "CALL_LIMIT")
        result = await self.finish(request_id="once")
        count = len(self.node.calls)
        replay = await self.manager.submit(self.request(request_id="once"))
        self.assertEqual(replay["execution_id"], result["execution_id"])
        self.assertEqual(count, len(self.node.calls))

    async def physics_tree(self, *, trench=False):
        script = (Path(__file__).parent / "fixtures/tree_http.js").read_text(encoding="utf-8")
        process = await asyncio.create_subprocess_exec("node", "-e", script, *(('--', '--trench') if trench else ()), cwd=self.root_dir / "minecraft-bot",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        executor = None
        try:
            port = int(await asyncio.wait_for(process.stdout.readline(), 5))
            client = ToolClient(Settings(f"http://127.0.0.1:{port}", 2, "127.0.0.1", 8000))
            executor = TaskManager(client, poll_interval=0.001)
            manager = SkillManager(create_skill_registry(), executor)
            result = await manager.submit(self.request())
            result = await asyncio.wait_for(manager.wait_view(result["execution_id"], "Steve"), 40)
            self.assertTrue(result["success"], result)
            self.assertEqual(result["data"]["tree_check"]["ground"]["name"], "dirt")
            self.assertEqual(result["data"]["tree_check"]["remaining"], [])
            self.assertTrue(all(e["recovered"] for e in result["data"]["scaffolds"]))
            self.assertTrue(result["verification"]["verified"])
            return result
        finally:
            if executor:
                await executor.close()
            process.terminate()
            await process.communicate()

    async def test_real_node_http_and_physics_chop_tall_tree_from_empty_inventory(self):
        result = await self.physics_tree()
        self.assertEqual(result["data"]["current_count"], 10)
        self.assertEqual(result["data"]["climb_rounds"], 2)
        self.assertEqual(result["data"]["climbs"], 6)

    async def test_real_node_http_temp_trench_reaches_birch_and_preserves_soil(self):
        result = await self.physics_tree(trench=True)
        self.assertEqual(result["data"]["tree"]["root"], {"x": -3, "y": -60, "z": 89})
        self.assertEqual(result["data"]["current_count"], 6)
        self.assertEqual(result["data"]["climbs"], 0)
        self.assertEqual(result["data"]["cleared_blocks"], 0)
        self.assertFalse(any(s["tool"] == "terrain_step" for s in result["steps"]))
