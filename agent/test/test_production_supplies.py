"""真实工具 Schema + Mock HTTP：加工复用仓库、设施和缺料停止。"""

import asyncio
import copy
import json
import unittest
import httpx

from app.config import Settings
from app.containers import ContainerStore
from app.execution.manager import TaskManager
from app.intent import MessageRequest
from app.tool_client import ToolClient
from skills import SkillManager, SkillRequest
from skills.catalog import create_skill_registry
import test_craft_item as craft_fixture
import test_smelt_item as smelt_fixture
import test_runtime as runtime_fixture


BOX = {"x": 2, "y": 64, "z": 0}


class StockMixin:
    def stock_init(self):
        self.stock = {}
        self.transfer_lie = self.box_uncertain = self.block_placement = False
        self.box_id = "chest:2,64,0"

    def observation(self):
        return {"containerId": self.box_id, "blockName": "chest", "position": BOX,
                "positions": [BOX], "capacity": 27, "observedAt": 123,
                "classification": {"inferredCategory": "minerals", "occupiedSlots": len(self.stock),
                                   "slotCounts": {"minerals": len(self.stock)}},
                "items": [{"name": n, "count": c, "slot": i} for i, (n, c) in enumerate(self.stock.items())]}

    def handle(self, request):
        response = super().handle(request)
        if request.url.path != "/api/tools/execute" or response.status_code != 200:
            return response
        body = response.json()
        result = body["data"]
        if not result["success"]:
            return response
        p = json.loads(request.content)
        name, args, data = p["tool"], p["arguments"], result["data"]
        if name == "resolve_resource":
            data.update(candidates=[{"kind": "item", "name": args["query"]}], ambiguous=False)
        elif name == "classify_container_item":
            data["category"] = "minerals"
        elif name == "inspect_block" and args["position"] == BOX:
            data.update(name="chest", visible=True)
        elif name == "open_container":
            data.update(self.observation())
            if self.box_uncertain:
                data["status"] = "uncertain"
        elif name == "transfer_item":
            item = args["item_name"]
            amount = min(args["count"], self.stock.get(item, 0))
            if not self.transfer_lie:
                self.inventory[item] = self.inventory.get(item, 0) + amount
                self.stock[item] -= amount
            data.update(inventoryDelta=amount, containerDelta=-amount)
        elif name == "sort_container":
            data.update(containerId=self.box_id, verified=True,
                        verification={k: True for k in ("itemsConserved", "inventoryUnchanged", "cursorEmpty",
                                                        "grouped", "consolidated", "layoutConfirmed")})
        elif name == "inspect_placement" and self.block_placement:
            result.update(success=False, data=None, error={"code": "OCCUPIED", "message": "test"})
        elif name == "place_block":
            target = args["position"]
            if args["block_name"] == "crafting_table":
                self.tables.append({"name": "crafting_table", "position": target})
            else:
                self.furnaces.append({"position": target, "type": "furnace", "input": None, "fuel": None,
                                      "output": None, "fuelSeconds": 0, "fuelRemaining": 0, "progress": 0})
            self.inventory[args["block_name"]] -= 1
        self.receipts[p["requestId"]]["result"] = copy.deepcopy(result)
        return httpx.Response(200, json=body)


class StockCraft(StockMixin, craft_fixture.CraftingNode):
    def __init__(self, catalog):
        super().__init__(catalog)
        self.stock_init()
        self.item, self.ingredient, self.required = "iron_leggings", "iron_ingot", 7
        self.requires_table = True
        self.inventory = {"iron_ingot": 2}
        self.tables = [{"name": "crafting_table", "position": {"x": 0, "y": 64, "z": 2}}]


class StockSmelt(StockMixin, smelt_fixture.SmeltingNode):
    def __init__(self, catalog, rules):
        super().__init__(catalog, rules)
        self.stock_init()
        self.furnaces[0]["position"] = {"x": 0, "y": 64, "z": 2}


class ProductionTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        craft_fixture.CraftTests.setUpClass()
        smelt_fixture.SmeltTests.setUpClass()
        cls.catalog = craft_fixture.CraftTests.catalog
        cls.rules = smelt_fixture.SmeltTests.rules

    async def asyncSetUp(self):
        self.store = ContainerStore()
        self.executors = []

    async def asyncTearDown(self):
        for executor in self.executors:
            await executor.close()
        self.store.close()

    def setup_manager(self, node, register=True, world="test"):
        if register:
            self.store.observe(world, "overworld", node.observation())
        client = ToolClient(Settings("http://node", 1, "127.0.0.1", 8000), httpx.MockTransport(node.handle))
        executor = TaskManager(client, poll_interval=0.001, heartbeat_interval=0.01)
        self.executors.append(executor)
        manager = SkillManager(create_skill_registry(self.store, container_world_id="test"), executor)
        return manager, executor

    async def finish(self, node, skill="craft_item", args=None, register=True, world="test", **extra):
        manager, executor = self.setup_manager(node, register, world)
        request = SkillRequest(player="Steve", request_id="stock", skill=skill,
            arguments=args or {"item_name": node.item, "count": 1}, **extra)
        record = await manager.submit(request)
        return await asyncio.wait_for(manager.wait_view(record["execution_id"], "Steve"), 5)

    def calls(self, node, name):
        return [a for n, a in node.calls if n == name]

    async def test_leggings_takes_only_missing_ingots_and_reuses_nearby_table(self):
        node = StockCraft(self.catalog)
        node.stock = {"iron_ingot": 20, "crafting_table": 1}
        result = await self.finish(node)
        self.assertTrue(result["success"], result)
        self.assertEqual([a["count"] for a in self.calls(node, "transfer_item")], [5])
        self.assertEqual(node.stock["iron_ingot"], 15)
        self.assertEqual(node.stock["crafting_table"], 1)
        self.assertFalse(self.calls(node, "place_block"))
        self.assertEqual(node.inventory["iron_leggings"], 1)
        self.assertEqual(len(self.calls(node, "craft_item")), 1)
        self.assertTrue(result["verification"]["verified"])
        self.assertFalse(node.leased)

    async def test_real_craft_skill_unconfirmed_supply_can_be_projected_and_verified_without_crafting(self):
        from app.orchestration.skill_confirmation import craft_supply_probe, confirm_craft_supply
        node = StockCraft(self.catalog)
        node.stock = {"iron_ingot": 20}
        original = node.handle

        def late_transfer(request):
            inventory_before = node.inventory.get("iron_ingot", 0)
            container_before = node.stock["iron_ingot"]
            response = original(request)
            if request.url.path != "/api/tools/execute" or response.status_code != 200:
                return response
            payload, body = json.loads(request.content), response.json()
            if payload["tool"] == "transfer_item" and body["data"]["success"]:
                amount = payload["arguments"]["count"]
                # A completed Node call returned before the last inventory
                # update; the simulated shared world already reflects it.
                body["data"]["data"].update(status="uncertain", item="iron_ingot", moved=amount,
                    inventoryBefore=inventory_before, inventoryAfter=inventory_before + amount - 1,
                    containerBefore=container_before, containerAfter=container_before - amount)
                node.receipts[payload["requestId"]]["result"] = copy.deepcopy(body["data"])
            return httpx.Response(200, json=body)

        node.handle = late_transfer
        result = await self.finish(node)
        self.assertEqual(result["status"], "uncertain")
        self.assertFalse(result["success"])
        self.assertFalse(result["data"]["craft_submitted"])
        self.assertFalse(self.calls(node, "craft_item"))
        raw = {"tool": "execute_skill", "success": result["success"], "data": result, "error": result["error"]}
        probe = craft_supply_probe(raw)
        self.assertIsNotNone(probe, result)
        snapshot = await self.executors[-1].client.request("GET", "/api/world")
        current = {**node.observation(), "type": "container", "status": "completed", "dimension": "overworld",
                   "inventoryObserved": True, "pairingComplete": True}
        proof = confirm_craft_supply(probe, current, snapshot)
        self.assertEqual(proof["moved"], 5)
        self.assertFalse(proof["skill_completed"])
        self.assertEqual(len(self.calls(node, "transfer_item")), 1)
        self.assertFalse(node.leased)

    async def test_inventory_first_does_not_even_open_warehouse(self):
        node = StockCraft(self.catalog)
        node.inventory["iron_ingot"] = 7
        node.stock = {"iron_ingot": 20}
        result = await self.finish(node)
        self.assertTrue(result["success"], result)
        self.assertFalse(self.calls(node, "open_container"))

    async def test_stored_table_is_taken_placed_and_rechecked(self):
        node = StockCraft(self.catalog)
        node.tables = []
        node.stock = {"iron_ingot": 5, "crafting_table": 2}
        result = await self.finish(node)
        self.assertTrue(result["success"], result)
        self.assertEqual([(a["item_name"], a["count"]) for a in self.calls(node, "transfer_item")],
                         [("iron_ingot", 5), ("crafting_table", 1)])
        self.assertEqual(len(self.calls(node, "place_block")), 1)
        self.assertTrue(self.calls(node, "inspect_placement")[0]["keep_exit"])
        self.assertTrue(self.calls(node, "place_block")[0]["keep_exit"])
        self.assertEqual(len(self.calls(node, "craft_item")), 1)

    async def test_inventory_table_precedes_stored_table(self):
        node = StockCraft(self.catalog)
        node.tables = []
        node.inventory = {"iron_ingot": 7, "crafting_table": 1}
        node.stock = {"crafting_table": 2}
        result = await self.finish(node)
        self.assertTrue(result["success"], result)
        self.assertFalse(self.calls(node, "open_container"))

    async def test_partial_stock_is_retained_but_missing_is_not_crafted(self):
        node = StockCraft(self.catalog)
        node.stock = {"iron_ingot": 3}
        result = await self.finish(node)
        self.assertEqual(result["error"]["code"], "MATERIALS_MISSING")
        self.assertEqual(result["data"]["missing_items"][0]["missing"], 2)
        self.assertTrue(result["data"]["awaiting_player"])
        self.assertEqual(node.inventory["iron_ingot"], 5)
        self.assertFalse(self.calls(node, "craft_item"))
        self.assertFalse(self.calls(node, "place_block"))

    async def test_no_memory_or_other_world_does_not_guess_chests(self):
        for register, world in ((False, "test"), (True, "another-world")):
            node = StockCraft(self.catalog)
            node.stock = {"iron_ingot": 30}
            result = await self.finish(node, register=register, world=world)
            self.assertEqual(result["error"]["code"], "MATERIALS_MISSING")
            self.assertFalse(self.calls(node, "open_container"))

    async def test_false_transfer_cannot_make_crafting_succeed(self):
        node = StockCraft(self.catalog)
        node.stock = {"iron_ingot": 20}
        node.transfer_lie = True
        result = await self.finish(node)
        self.assertEqual(result["error"]["code"], "SUPPLY_NOT_VERIFIED")
        self.assertEqual(result["status"], "uncertain")
        self.assertFalse(self.calls(node, "craft_item"))

    async def test_uncertain_box_and_budget_never_craft_or_place(self):
        for uncertain, budget in ((True, 192), (False, 3)):
            node = StockCraft(self.catalog)
            node.stock = {"iron_ingot": 20}
            node.box_uncertain = uncertain
            result = await self.finish(node, max_tool_calls=budget)
            self.assertEqual(result["error"]["code"], "UNCONFIRMED_RESULT" if uncertain else "CALL_LIMIT")
            self.assertFalse(self.calls(node, "craft_item"))
            self.assertFalse(self.calls(node, "place_block"))
            self.assertFalse(node.leased)

    async def test_no_free_placement_space_keeps_the_table(self):
        node = StockCraft(self.catalog)
        node.inventory = {"iron_ingot": 7, "crafting_table": 1}
        node.tables = []
        node.block_placement = True
        result = await self.finish(node)
        self.assertEqual(result["error"]["code"], "FACILITY_PLACEMENT_UNAVAILABLE")
        self.assertEqual(len(self.calls(node, "inspect_placement")), 8)
        self.assertEqual(node.inventory["crafting_table"], 1)
        self.assertFalse(self.calls(node, "craft_item"))

    async def test_explicit_table_is_never_replaced(self):
        node = StockCraft(self.catalog)
        node.inventory = {"iron_ingot": 7, "crafting_table": 1}
        result = await self.finish(node, args={"item_name": node.item, "table_position": {"x": 20, "y": 64, "z": 0}})
        self.assertEqual(result["error"]["code"], "WORKBENCH_NOT_FOUND")
        self.assertFalse(self.calls(node, "place_block"))

    async def test_missing_table_reports_facility_instead_of_collecting_logs(self):
        node = StockCraft(self.catalog)
        node.tables = []
        node.inventory["iron_ingot"] = 7
        result = await self.finish(node)
        self.assertEqual(result["error"]["code"], "WORKBENCH_NOT_FOUND")
        self.assertEqual(result["data"]["missing_items"][0]["name"], "crafting_table")
        self.assertTrue(result["data"]["awaiting_player"])
        self.assertFalse(self.calls(node, "craft_item"))

    async def test_cancel_during_warehouse_navigation_releases_original_lease(self):
        node = StockCraft(self.catalog)
        node.stock = {"iron_ingot": 10}
        node.location = {"x": 10, "y": 64, "z": 0}
        node.pending_forever = True
        manager, executor = self.setup_manager(node)
        submitted = await manager.submit(SkillRequest(player="Steve", request_id="cancel",
            skill="craft_item", arguments={"item_name": node.item}))
        async with asyncio.timeout(2):
            while not self.calls(node, "get_movement_task"):
                await asyncio.sleep(0.001)
        result = await manager.cancel(submitted["execution_id"], "Steve")
        await executor.wait_settled(submitted["execution_id"])
        self.assertEqual(result["status"], "cancelled")
        self.assertFalse(self.calls(node, "transfer_item"))
        self.assertFalse(self.calls(node, "craft_item"))
        self.assertFalse(node.leased)

    async def test_timeout_during_warehouse_navigation_stops_followup(self):
        node = StockCraft(self.catalog)
        node.stock = {"iron_ingot": 10}
        node.location = {"x": 10, "y": 64, "z": 0}
        node.pending_forever = True
        result = await self.finish(node, timeout_seconds=0.05)
        self.assertEqual(result["error"]["code"], "TASK_TIMEOUT")
        self.assertFalse(self.calls(node, "transfer_item"))
        self.assertFalse(node.leased)

    async def test_smelting_supplies_input_and_coal_then_rechecks_furnace(self):
        node = StockSmelt(self.catalog, self.rules)
        node.inventory = {"raw_iron": 1}
        node.stock = {"raw_iron": 10, "coal": 5}
        result = await self.finish(node, "smelt_item", {"item_name": "raw_iron", "count": 3})
        self.assertTrue(result["success"], result)
        self.assertEqual([(a["item_name"], a["count"]) for a in self.calls(node, "transfer_item")],
                         [("raw_iron", 2), ("coal", 1)])
        self.assertTrue(result["verification"]["verified"])
        self.assertEqual(result["data"]["completion_scope"], "furnace_loading")
        self.assertFalse(self.calls(node, "furnace_take_output"))

    async def test_smelting_reuses_stored_furnace(self):
        node = StockSmelt(self.catalog, self.rules)
        node.furnaces = []
        node.stock = {"furnace": 1}
        result = await self.finish(node, "smelt_item", {"item_name": "raw_iron", "count": 3})
        self.assertTrue(result["success"], result)
        self.assertEqual(len(self.calls(node, "place_block")), 1)
        self.assertTrue(self.calls(node, "place_block")[0]["keep_exit"])

    async def test_smelting_missing_fuel_reports_coal_without_submitting_input(self):
        node = StockSmelt(self.catalog, self.rules)
        node.inventory = {"raw_iron": 3}
        result = await self.finish(node, "smelt_item", {"item_name": "raw_iron", "count": 3})
        self.assertEqual(result["error"]["code"], "NO_COMPATIBLE_FURNACE")
        self.assertTrue(result["data"]["awaiting_player"])
        self.assertEqual(result["data"]["missing_items"][0]["name"], "coal")
        self.assertFalse(self.calls(node, "furnace_add_input"))

    async def test_smelting_returns_to_furnace_after_fetching_fuel(self):
        node = StockSmelt(self.catalog, self.rules)
        node.inventory = {"raw_iron": 3}
        node.furnaces[0]["position"] = {"x": 10, "y": 64, "z": 0}
        node.stock = {"coal": 2}
        result = await self.finish(node, "smelt_item", {"item_name": "raw_iron", "count": 3})
        self.assertTrue(result["success"], result)
        names = [n for n, _ in node.calls]
        transfer = names.index("transfer_item")
        load = names.index("furnace_add_input")
        self.assertIn("goto_position", names[transfer + 1:load])
        self.assertIn("inspect_block", names[transfer + 1:load])

    async def test_runtime_stops_after_shortage_even_if_model_would_collect(self):
        # 真正的 TaskManager/SkillManager + Mock HTTP，并检查自然语言轮次停止。
        node = StockCraft(self.catalog)
        node.stock = {"iron_ingot": 3}
        manager, _ = self.setup_manager(node)
        runtime, llm, client = runtime_fixture.RuntimeTests().runtime()
        runtime.skill_manager = manager
        llm.tool_completion.side_effect = [
            {"tool_calls": [runtime_fixture.tool_call("execute_skill", {
                "skill": "craft_item", "arguments": {"item_name": "iron_leggings", "count": 1}})]},
            {"tool_calls": [runtime_fixture.tool_call("demo")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="制作一个铁护腿"))
        self.assertIn("iron_ingot × 2", result["reply"])
        self.assertIn("等你", result["reply"])
        self.assertIn("补一下吗？", result["reply"])
        self.assertEqual(llm.tool_completion.await_count, 1)
        client.execute.assert_not_awaited()
        self.assertFalse(node.leased)
