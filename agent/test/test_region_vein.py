"""区域Skill契约测试使用真实Node目录；世界/HTTP响应受控，不代表游戏验收。"""
import asyncio
import copy
import json
from pathlib import Path
import unittest

import httpx

from app.config import Settings
from app.execution.manager import TaskManager
from app.llm_client import LLMError
from app.tool_client import ToolClient
from skills import SkillManager, SkillRequest
from skills.catalog import create_skill_registry
from skills.mine_vein import MineVein, MineVeinParameters
import test_mine_vein as legacy


class RegionNode(legacy.VeinNode):
    def __init__(self, catalog):
        super().__init__(catalog)
        self.bounds = {"min": {"x": 2, "y": 64, "z": 0}, "max": {"x": 4, "y": 64, "z": 0}}
        self.fill = []
        self.discovery_complete = True
        self.batch_error = None
        self.fake_done = self.no_progress = self.scaffold = self.scaffold_changed = self.fail_recovery = False
        self.scaffold_placed = False
        self.repeat_scaffold = False
        self.batch_uncertain = False
        self.scaffold_blocks = []
        self.lie_entry = False

    def solids(self, bounds):
        return [copy.deepcopy(e) for e in self.blocks + self.fill + self.scaffold_blocks
                if all(bounds["min"][a] <= e["position"][a] <= bounds["max"][a] for a in ("x", "y", "z"))]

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
        if name == "inspect_excavation_region":
            if "bounds" in args:
                solids = self.solids(args["bounds"])
                data.update(bounds=args["bounds"], solidCount=len(solids), remaining=solids,
                            targetCount=sum(e["name"] == self.block_name for e in solids), complete=True)
            else:
                solids = self.solids(self.bounds)
                data.update(bounds=copy.deepcopy(self.bounds), volume=3, solidCount=len(solids),
                            targetCount=sum(e["name"] == self.block_name for e in solids),
                            complete=self.discovery_complete, reason=None if self.discovery_complete else "VOLUME_LIMIT")
        elif name == "excavate_region_batch" and args.get("phase") == "enter":
            target = args["entry_position"]
            cells = [target, {**target, "y": target["y"] + 1}]
            dug = [] if self.no_progress else [e for e in self.solids(self.bounds) if e["position"] in cells][:args["max_blocks"]]
            for entry in dug:
                self.blocks = [e for e in self.blocks if e["position"] != entry["position"]]
                self.fill = [e for e in self.fill if e["position"] != entry["position"]]
                if entry["name"] == self.block_name:
                    self.pending_drop += 1
            if self.auto_pickup:
                self.inventory[self.item_name] = self.inventory.get(self.item_name, 0) + self.pending_drop
                self.pending_drop = 0
            if not self.no_progress and not self.lie_entry:
                self.location = {"x": target["x"] + 0.5, "y": target["y"], "z": target["z"] + 0.5}
            data.update(dugBlocks=dug, placedBlocks=[], steps=0 if self.no_progress else 1,
                        remaining=len(self.solids(self.bounds)), done=not self.solids(self.bounds), error=self.batch_error,
                        phase="enter", entryReached=not self.no_progress, entryPosition=target)
            if self.batch_uncertain:
                data["status"] = "uncertain"
        elif name == "excavate_region_batch":
            dug, placed = [], []
            if not self.no_progress:
                for entry in self.solids(self.bounds)[:args["max_blocks"]]:
                    if self.fake_done:
                        break
                    dug.append(entry)
                    if not self.fake_removal:
                        self.blocks = [e for e in self.blocks if e["position"] != entry["position"]]
                        self.fill = [e for e in self.fill if e["position"] != entry["position"]]
                    if entry["name"] == self.block_name:
                        self.pending_drop += 1
            if self.auto_pickup:
                self.inventory[self.item_name] = self.inventory.get(self.item_name, 0) + self.pending_drop
                self.pending_drop = 0
            if self.scaffold and (not self.scaffold_placed or self.repeat_scaffold):
                self.scaffold_placed = True
                placed = [{"name": "cobblestone", "position": {"x": 0, "y": 64, "z": 0}}]
                self.scaffold_blocks = copy.deepcopy(placed)
                if self.scaffold_changed:
                    self.scaffold_blocks[0]["name"] = "chest"
                self.location = {"x": 0, "y": 65, "z": 0}
            data.update(dugBlocks=dug, placedBlocks=placed, steps=0, remaining=len(self.solids(self.bounds)),
                        done=self.fake_done or not self.solids(self.bounds), error=self.batch_error,
                        sequence={"cursor": 3 - len(self.solids(self.bounds))})
            if self.batch_uncertain:
                data["status"] = "uncertain"
        elif name == "terrain_step":
            if self.fail_recovery:
                result.update(success=False, data=None, error={"code": "NO_SUPPORT", "message": "controlled"})
            else:
                self.location["y"] -= 1
                self.scaffold_blocks = []
                data.update(dugBlocks=[{"name": "cobblestone", "position": {"x": 0, "y": 64, "z": 0}}], placedBlocks=[])
        self.receipts[payload["requestId"]]["result"] = copy.deepcopy(result)
        return httpx.Response(200, json={"success": True, "data": result, "error": None})


class RegionVeinTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        legacy.MineVeinTests.setUpClass()
        cls.catalog = legacy.MineVeinTests.catalog

    async def asyncSetUp(self):
        self.node = RegionNode(self.catalog)
        client = ToolClient(Settings("http://node", 1, "127.0.0.1", 8000), httpx.MockTransport(self.node.handle))
        self.executor = TaskManager(client, poll_interval=0.001)
        self.manager = SkillManager(create_skill_registry(), self.executor)

    async def asyncTearDown(self):
        await self.executor.close()

    def request(self, arguments=None, **extra):
        args = {"resource": "raw_iron", "count": 2, **(arguments or {})}
        if args.get("mode") == "whole_vein":
            args.pop("count", None)
        return SkillRequest.model_validate({"player": "Steve", "request_id": "region1", "skill": "mine_vein",
                                           "arguments": args, "max_tool_calls": 192, **extra})

    async def finish(self, arguments=None, **extra):
        result = await self.manager.submit(self.request(arguments, **extra))
        return await asyncio.wait_for(self.manager.wait_view(result["execution_id"], "Steve"), 4)

    def names(self):
        return [n for n, _ in self.node.calls]

    async def test_default_quantity_batches_collect_and_independent_verify(self):
        self.node.inventory["raw_iron"] = 1
        result = await self.finish({"count": 3, "batch_size": 1})
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["current_count"], 3)
        self.assertEqual(len(result["data"]["mined"]), 2)
        self.assertEqual(self.names().count("excavate_region_batch"), 2)
        self.assertNotIn("mine_vein_block", self.names())
        self.assertLess(self.names().index("collect_item"), [i for i, n in enumerate(self.names()) if n == "excavate_region_batch"][1])
        self.assertEqual(self.node.blocks[0]["position"]["x"], 4)
        self.assertEqual(result["data"]["region_check"]["removed_verified"], 2)

    async def test_whole_vein_ignores_existing_inventory_and_clears_identified_region(self):
        self.node.inventory["raw_iron"] = 9
        result = await self.finish({"mode": "whole_vein"})
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["current_count"], 12)
        self.assertEqual(result["data"]["region_check"]["solid_count"], 0)
        self.assertEqual(self.node.blocks[0]["position"]["x"], 10)

    async def test_inventory_already_sufficient_never_starts_region(self):
        self.node.inventory["raw_iron"] = 2
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertEqual(self.names(), ["resolve_resource"])

    async def test_default_region_clear_budget_is_64_and_higher_value_rejected(self):
        result = await self.finish()
        self.assertTrue(result["success"], result)
        first = next(a for n, a in self.node.calls if n == "excavate_region_batch")
        self.assertEqual(first["max_clear_blocks"], 64)
        with self.assertRaises(ValueError):
            MineVeinParameters(resource="raw_iron", count=1, max_clear_blocks=65)

    async def test_incomplete_discovery_or_insufficient_whole_budget_no_destruction(self):
        self.node.discovery_complete = False
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "REGION_DISCOVERY_INCOMPLETE")
        self.assertNotIn("excavate_region_batch", self.names())
        self.node.discovery_complete = True
        result = await self.finish({"mode": "whole_vein", "max_blocks": 2}, request_id="small")
        self.assertEqual(result["error"]["code"], "REGION_BUDGET_INSUFFICIENT")
        self.assertNotIn("excavate_region_batch", self.names())

    async def test_clear_and_scaffold_budgets_sent_to_node_before_actions(self):
        result = await self.finish({"allow_clearing": False, "max_scaffolds": 0})
        self.assertTrue(result["success"], result)
        args = next(a for n, a in self.node.calls if n == "excavate_region_batch")
        self.assertEqual((args["max_clear_blocks"], args["max_place_blocks"], args["place_delay_ms"]), (0, 0, 300))
        self.assertEqual(args["target_block"], "iron_ore")

    async def test_whole_vein_can_clear_last_filler_after_exact_ore_budget_used(self):
        self.node.bounds["max"]["y"] = 65
        self.node.fill = [{"name": "stone", "position": {"x": 3, "y": 65, "z": 0}}]
        result = await self.finish({"mode": "whole_vein", "max_blocks": 3, "max_clear_blocks": 1, "batch_size": 1})
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["cleared_blocks"], 1)
        self.assertEqual(result["data"]["clear_budget"], 0)
        self.assertEqual(result["data"]["region_check"]["solid_count"], 0)

    async def test_whole_vein_refuses_filler_without_clear_permission(self):
        self.node.bounds["max"]["y"] = 65
        self.node.fill = [{"name": "stone", "position": {"x": 3, "y": 65, "z": 0}}]
        result = await self.finish({"mode": "whole_vein", "allow_clearing": False})
        self.assertEqual(result["error"]["code"], "REGION_BUDGET_INSUFFICIENT")
        self.assertNotIn("excavate_region_batch", self.names())

    async def test_batch_inner_failure_preserves_progress_and_stops(self):
        self.node.batch_error = {"code": "PROTECTED_BLOCK", "message": "controlled"}
        result = await self.finish({"batch_size": 1})
        self.assertEqual(result["error"]["code"], "PROTECTED_BLOCK")
        self.assertEqual(len(result["data"]["mined"]), 1)
        self.assertEqual(result["data"]["current_count"], 1)
        self.assertEqual(self.names().count("excavate_region_batch"), 1)

    async def test_batch_completed_or_fake_done_cannot_claim_whole_goal(self):
        self.node.fake_done = True
        result = await self.finish({"mode": "whole_vein"})
        self.assertEqual(result["error"]["code"], "REGION_NOT_CLEARED")
        self.assertFalse(result["success"])

    async def test_missing_or_fake_drop_never_mines_next_batch(self):
        for i, flag in enumerate(["disappear_drop", "fake_collect"]):
            self.node.disappear_drop = self.node.fake_collect = False
            setattr(self.node, flag, True)
            before = sum(e["name"] == self.node.block_name for e in self.node.solids(self.node.bounds))
            result = await self.finish({"batch_size": 1}, request_id=f"drop{i}")
            self.assertFalse(result["success"], result)
            # 空入口允许一次进入调用；实际挖掘仍只能移除一块目标，不能继续挖下一矿石。
            after = sum(e["name"] == self.node.block_name for e in self.node.solids(self.node.bounds))
            self.assertEqual(before - after, 1)
            self.assertEqual(result["data"]["blocks_mined"], 1)

    async def test_unreachable_drop_does_not_call_collect(self):
        self.node.route_unreachable = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "DROP_UNREACHABLE")
        self.assertNotIn("collect_item", self.names())

    async def test_auto_pickup_and_merged_entity(self):
        self.node.merge_drop = True
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertEqual(next(a["entity_id"] for n, a in self.node.calls if n == "collect_item"), 901)

    async def test_only_recorded_scaffold_is_recovered_and_independently_read(self):
        self.node.auto_pickup = self.node.scaffold = True
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertEqual(self.names().count("terrain_step"), 1)
        self.assertTrue(result["data"]["scaffolds"][0]["recovered"])
        self.assertTrue(result["data"]["cleanup_verified"])

    async def test_changed_or_unsafe_scaffold_retains_outstanding_record(self):
        self.node.auto_pickup = self.node.scaffold = self.node.scaffold_changed = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "SCAFFOLD_CHANGED")
        self.assertNotIn("terrain_step", self.names())
        self.assertFalse(result["data"]["scaffolds"][0]["recovered"])

    async def test_cleanup_failure_is_not_reported_as_success(self):
        self.node.auto_pickup = self.node.scaffold = self.node.fail_recovery = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "NO_SUPPORT")
        self.assertFalse(result["data"]["cleanup_verified"])

    async def test_repeated_placement_at_same_position_is_counted_and_recovered_again(self):
        self.node.scaffold = self.node.repeat_scaffold = True
        result = await self.finish({"count": 3, "batch_size": 1, "max_scaffolds": 3})
        self.assertTrue(result["success"], result)
        # 首块已在进入阶段采下；剩余两批分别在同一位置搭块和回收。
        self.assertEqual(result["data"]["placed_count"], 2)
        self.assertEqual(self.names().count("terrain_step"), 2)
        self.assertEqual([a["max_place_blocks"] for n, a in self.node.calls
                          if n == "excavate_region_batch" and a.get("phase") == "excavate"], [3, 2])
        self.assertTrue(result["data"]["scaffolds"][0]["recovered"])

    async def test_goal_met_on_last_allowed_batch_does_not_fail_batch_limit(self):
        result = await self.finish({"count": 1, "batch_size": 1, "max_batches": 1})
        self.assertTrue(result["success"], result)

    async def test_failed_harvest_stops_with_original_error(self):
        original = self.node.handle
        def fail_batch(request):
            response = original(request)
            if request.url.path == "/api/tools/execute" and json.loads(request.content)["tool"] == "excavate_region_batch":
                body = response.json()
                body["data"].update(success=False, data=None, error={"code": "TOOL_MISSING", "message": "controlled"})
                return httpx.Response(200, json=body)
            return response
        # 使用独立执行器，避免给既有模拟器修改工具方法/改变原测试断言。
        client = ToolClient(Settings("http://node", 1, "127.0.0.1", 8000), httpx.MockTransport(fail_batch))
        executor = TaskManager(client, poll_interval=0.001)
        try:
            manager = SkillManager(create_skill_registry(), executor)
            result = await manager.submit(self.request())
            result = await manager.wait_view(result["execution_id"], "Steve")
            self.assertEqual(result["error"]["code"], "TOOL_MISSING")
            self.assertNotIn("collect_item", self.names())
        finally:
            await executor.close()

    async def test_uncertain_batch_prevents_pickup_cleanup_and_retry(self):
        self.node.batch_uncertain = self.node.scaffold = True
        result = await self.finish()
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(self.names().count("excavate_region_batch"), 1)
        self.assertNotIn("collect_item", self.names())
        self.assertNotIn("terrain_step", self.names())

    async def test_no_progress_and_batch_limit_are_bounded(self):
        self.node.no_progress = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "NO_PROGRESS")
        self.node.no_progress = False
        result = await self.finish({"count": 3, "batch_size": 1, "max_batches": 1}, request_id="limit")
        self.assertEqual(result["error"]["code"], "EXCAVATION_BATCH_LIMIT")

    async def test_timeout_cancel_disconnect_and_dedup(self):
        self.node.route_move = self.node.pending_forever = True
        result = await self.finish(timeout_seconds=0.05)
        self.assertEqual(result["error"]["code"], "TASK_TIMEOUT")
        self.assertFalse(self.node.leased)
        self.node.route_move = True
        submitted = await self.manager.submit(self.request(request_id="cancel"))
        await asyncio.sleep(0.02)
        result = await self.manager.cancel(submitted["execution_id"], "Steve")
        self.assertEqual(result["status"], "cancelled")
        self.node.offline = True
        result = await self.finish(request_id="offline")
        self.assertEqual(result["error"]["code"], "BOT_NOT_READY")
        self.node.offline = self.node.pending_forever = self.node.route_move = False
        result = await self.finish(request_id="once")
        count = len(self.node.calls)
        replay = await self.manager.submit(self.request(request_id="once"))
        self.assertEqual(replay["execution_id"], result["execution_id"])
        self.assertEqual(count, len(self.node.calls))

    async def test_parameter_validation_and_global_call_budget(self):
        for args in [{"count": True}, {"count": None}, {"mode": "whole_vein", "count": 2},
                     {"mode": "whole_vein", "strategy": "adjacent"}, {"max_volume": 129},
                     {"place_delay_ms": 299}, {"max_scaffolds": 17}]:
            with self.subTest(args=args), self.assertRaises((LLMError, ValueError)):
                MineVeinParameters.model_validate({"resource": "raw_iron", "count": 2, **args})
        result = await self.finish(max_tool_calls=1)
        self.assertEqual(result["error"]["code"], "CALL_LIMIT")

    async def test_final_verifier_rejects_inventory_or_region_or_scaffold_lies(self):
        before = self.node.world()
        result = await self.finish({"mode": "whole_vein"})
        self.assertTrue(result["success"], result)
        parameters = MineVeinParameters(resource="raw_iron", mode="whole_vein")
        for field in ["inventory", "region", "scaffold"]:
            data, after = copy.deepcopy(result["data"]), self.node.world()
            if field == "inventory":
                after["inventory"] = []
            elif field == "region":
                data["region_check"]["solid_count"] = 1
            else:
                data["scaffolds"] = [{"recovered": False}]
            self.assertFalse(all(c.passed for c in MineVein().verify(parameters, data, before, after).checks))

    async def test_hidden_seed_enters_nearest_cell_before_excavation_and_whole_pickup_is_last(self):
        self.node.exposed = False
        result = await self.finish({"mode": "whole_vein", "batch_size": 1})
        self.assertTrue(result["success"], result)
        actions = [(i, a) for i, (n, a) in enumerate(self.node.calls) if n == "excavate_region_batch"]
        self.assertEqual(actions[0][1]["phase"], "enter")
        self.assertEqual(actions[0][1]["entry_position"], {"x": 2, "y": 64, "z": 0})
        self.assertTrue(all(a["phase"] == "excavate" for _, a in actions[1:]))
        self.assertGreater(self.names().index("collect_item"), actions[-1][0])
        self.assertTrue(result["data"]["entry_reached"])
        self.assertNotIn("inspect_vein", self.names())

    async def test_reported_arrival_without_actual_inside_position_prevents_excavation(self):
        self.node.lie_entry = True
        result = await self.finish({"mode": "whole_vein"})
        self.assertEqual(result["error"]["code"], "REGION_ENTRY_UNCONFIRMED")
        self.assertEqual([a["phase"] for n, a in self.node.calls if n == "excavate_region_batch"], ["enter"])
        self.assertNotIn("collect_item", self.names())

    async def test_explicit_entry_outside_bounds_is_rejected_before_movement(self):
        result = await self.finish({"entry_position": {"x": 9, "y": 64, "z": 0}})
        self.assertEqual(result["error"]["code"], "INVALID_ENTRY_POSITION")
        self.assertNotIn("excavate_region_batch", self.names())

    async def test_explicit_inside_entry_is_honored_and_verifier_requires_arrival(self):
        before = self.node.world()
        point = {"x": 3, "y": 64, "z": 0}
        result = await self.finish({"mode": "whole_vein", "entry_position": point})
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["entry_evidence"]["target"], point)
        result["data"]["entry_reached"] = False
        checks = MineVein().verify(MineVeinParameters(resource="raw_iron", mode="whole_vein"), result["data"], before, self.node.world()).checks
        self.assertFalse(checks[-1].passed)
        result["data"]["entry_reached"] = True
        result["data"]["entry_evidence"]["actual"]["y"] += 0.5
        checks = MineVein().verify(MineVeinParameters(resource="raw_iron", mode="whole_vein"), result["data"], before, self.node.world()).checks
        self.assertFalse(checks[-1].passed)

    async def test_real_node_http_region_tools_and_skill_contract(self):
        root = Path(__file__).resolve().parents[2]
        script = (root / "agent/test/fixtures/vein_http.js").read_text(encoding="utf-8")
        process = await asyncio.create_subprocess_exec("node", "-e", script, "--", "--region",
            cwd=root / "minecraft-bot",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        executor = None
        try:
            port = int(await asyncio.wait_for(process.stdout.readline(), 5))
            client = ToolClient(Settings(f"http://127.0.0.1:{port}", 2, "127.0.0.1", 8000))
            executor = TaskManager(client, poll_interval=0.001)
            manager = SkillManager(create_skill_registry(), executor)
            result = await manager.submit(self.request({"mode": "whole_vein", "seed_position": {"x": 6, "y": 64, "z": 0}}))
            result = await asyncio.wait_for(manager.wait_view(result["execution_id"], "Steve"), 40)
            self.assertTrue(result["success"], result)
            self.assertEqual(result["data"]["current_count"], 2)
            self.assertEqual(result["data"]["region_check"]["solid_count"], 0)
            names = [s["tool"] for s in result["steps"]]
            self.assertIn("excavate_region_batch", names)
            self.assertIn("collect_item", names)
            self.assertTrue(result["verification"]["verified"])
        finally:
            if executor:
                await executor.close()
            process.terminate()
            await process.communicate()
