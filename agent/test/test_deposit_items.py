import asyncio
import copy
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.config import Settings
from app.containers import ContainerStore
from app.execution.manager import TaskManager
from app.llm_client import LLMError
from app.tool_client import ToolClient
from skills import SkillManager, SkillRequest
from skills.catalog import create_skill_registry
from skills.deposit_items import DepositItems, DepositParameters
from test_execution import MockNode


class WarehouseNode(MockNode):
    def __init__(self, catalog, classifications):
        super().__init__(catalog)
        self.classifications = classifications
        self.location = {"x": 0, "y": 64, "z": 0}
        self.boxes = {2: {"iron_ingot": 60}, 4: {"iron_ingot": 60}, 6: {"oak_log": 10}, 8: {"iron_ingot": 33, "oak_log": 3}}
        self.capacities = {2: 64, 4: 64, 6: 64, 8: 128}
        self.failed = {}; self.uncertain_transfer = self.lie_transfer = self.ambiguous = False
        self.dimension = "overworld"
        self.inventory_capacity = 4096
        self.corrupt_read = False

    def world(self):
        world = super().world()
        world["player"].update(position=copy.deepcopy(self.location), dimension=self.dimension, alive=True)
        return world

    def observation(self, x):
        p = {"x": x, "y": 64, "z": 0}
        items = [{"name": name, "count": count, "slot": i} for i, (name, count) in enumerate(self.boxes[x].items()) if count]
        counts = {category: 0 for category in set(self.classifications.values())}
        for item in items:
            counts[self.classifications.get(item["name"], "blocks")] += 1
        dominant = max(counts, key=counts.get) if items else "unclassified"
        return {"status": "completed", "containerId": f"chest:{x},64,0", "blockName": "chest", "position": p,
            "positions": [p], "dimension": self.dimension, "pairingComplete": True, "inventoryObserved": True,
            "capacity": 27, "emptySlots": 27 - len(items), "items": items, "observedAt": 1,
            "classification": {"inferredCategory": dominant, "slotCounts": counts, "occupiedSlots": len(items)}}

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
        x = args.get("position", {}).get("x")
        if name == "resolve_resource":
            data.update(ambiguous=self.ambiguous, candidates=[{"name": args["query"], "kind": "item"}])
        elif name == "classify_container_item":
            data.update(category=self.classifications.get(args["item_name"], "blocks"))
        elif name == "inspect_containers":
            if "position" in args:
                data.update(exists=x in self.boxes, containers=[self.observation(x)] if x in self.boxes else [])
            else:
                nearby = sorted(k for k in self.boxes if abs(k - self.location["x"]) <= args.get("radius", 16))
                limit = args.get("max_results", 8)
                data.update(containers=[self.observation(k) for k in nearby[:limit]],
                    truncated=len(nearby) > limit, source="loaded_chunks", coverageComplete=False)
        elif name == "inspect_block":
            data.update(name="chest" if x in self.boxes else "air", visible=True)
        elif name == "find_interaction_positions":
            data["candidates"] = [{"position": {"x": x - 1, "y": 64, "z": 1}}]
        elif name == "goto_position":
            if not self.pending_forever:
                self.location = {k: args[k] for k in ("x", "y", "z")}
        elif name == "open_container":
            if x in self.failed:
                result.update(success=False, data=None, error={"code": self.failed[x], "message": "controlled"})
            else:
                data.update(self.observation(x))
                if self.corrupt_read and any(n == "transfer_item" for n, _ in self.calls):
                    data["items"] = []
        elif name == "transfer_item":
            item, desired = args["item_name"], args["count"]
            deposit = args["direction"] == "deposit"
            if args["expected_container_id"] != self.observation(x)["containerId"]:
                raise AssertionError("identity contract")
            space = self.capacities[x] - sum(self.boxes[x].values()) if deposit else max(0, self.inventory_capacity - sum(self.inventory.values()))
            available = max(0, self.inventory.get(item, 0) - args.get("retain_count", 0)) if deposit else self.boxes[x].get(item, 0)
            n = min(desired, space, available)
            if n <= 0:
                result.update(success=False, data=None, error={"code": "NO_SPACE" if space <= 0 else "INSUFFICIENT_ITEMS", "message": "full"})
            else:
                delta = -n if deposit else n
                if not self.lie_transfer:
                    self.inventory[item] = self.inventory.get(item, 0) + delta
                    self.boxes[x][item] = self.boxes[x].get(item, 0) - delta
                data.update(status="uncertain" if self.uncertain_transfer else "completed", inventoryDelta=delta, containerDelta=-delta)
        elif name == "sort_container":
            data.update(containerId=self.observation(x)["containerId"], verified=True, freedSlots=0,
                verification={k: True for k in ("itemsConserved", "inventoryUnchanged", "cursorEmpty", "grouped", "consolidated", "layoutConfirmed")})
        self.receipts[payload["requestId"]]["result"] = copy.deepcopy(result)
        return httpx.Response(200, json={"success": True, "data": result, "error": None})


class DepositTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[2]
        code = "const{EventEmitter}=require('events');const{createToolSystem}=require('./src/tools');const r=createToolSystem(new EventEmitter());const {classifyItem}=require('./src/tools/interaction/classification');const reg=require('prismarine-registry')('1.21.4');console.log(JSON.stringify({tools:r.list(),classes:Object.fromEntries(['iron_ingot','oak_log','coal'].map(n=>[n,classifyItem(reg,n).category]))}));r.dispose();"
        value = json.loads(subprocess.check_output(["node", "-e", code], cwd=cls.root / "minecraft-bot", encoding="utf-8"))
        cls.catalog, cls.classes = value["tools"], value["classes"]

    async def asyncSetUp(self):
        self.store = ContainerStore()
        self.node = WarehouseNode(self.catalog, self.classes)
        self.node.inventory = {"iron_ingot": 5, "oak_log": 2}
        for x in (2, 4, 6, 8):
            self.store.observe("world", "overworld", self.node.observation(x), "blocks" if x == 6 else "minerals")
        client = ToolClient(Settings("http://node", 1, "127.0.0.1", 8000), httpx.MockTransport(self.node.handle))
        self.executor = TaskManager(client, poll_interval=0.001, heartbeat_interval=0.05)
        self.manager = SkillManager(create_skill_registry(self.store, container_world_id="world"), self.executor)

    async def asyncTearDown(self):
        await self.executor.close(); self.store.close()

    def request(self, arguments=None, **extra):
        return SkillRequest.model_validate({"player": "Steve", "request_id": "deposit", "skill": "deposit_items",
            "arguments": arguments or {"mode": "inventory", "items": [{"item_name": "iron_ingot", "count": 5}]}, **extra})

    async def finish(self, arguments=None, **extra):
        r = await self.manager.submit(self.request(arguments, **extra))
        return await asyncio.wait_for(self.manager.wait_view(r["execution_id"], "Steve"), 8)

    def transfers(self):
        return [a for n, a in self.node.calls if n == "transfer_item"]

    async def test_real_inventory_deposit_can_continue_after_freeing_capacity_without_using_retained_items(self):
        from app.orchestration.execution_ledger import begin_operation, settle_operation
        from app.orchestration.deposit_progress import (progress_value, remaining_arguments, deposit_receipt,
                                                       advance_progress, verify_completed_progress)
        self.node.inventory = {"iron_ingot": 7, "oak_log": 2}
        self.node.capacities.update({x: sum(self.node.boxes[x].values()) for x in self.node.boxes})
        self.node.capacities[2] += 2
        original = self.node.handle

        def full_transfer_receipt(request):
            inventory_before = dict(self.node.inventory)
            stock_before = copy.deepcopy(self.node.boxes)
            response = original(request)
            if request.url.path != "/api/tools/execute" or response.status_code != 200:
                return response
            payload, body = json.loads(request.content), response.json()
            if payload["tool"] == "transfer_item" and body["data"]["success"]:
                args = payload["arguments"]
                item, x = args["item_name"], args["position"]["x"]
                data = body["data"]["data"]
                data.update(item=item, moved=abs(data["inventoryDelta"]), inventoryBefore=inventory_before.get(item, 0),
                    inventoryAfter=self.node.inventory.get(item, 0), containerBefore=stock_before[x].get(item, 0),
                    containerAfter=self.node.boxes[x].get(item, 0))
                self.node.receipts[payload["requestId"]]["result"] = copy.deepcopy(body["data"])
            return httpx.Response(200, json=body)

        self.executor.client.transport = httpx.MockTransport(full_transfer_receipt)
        args = {"mode": "inventory", "items": [{"item_name": "iron_ingot", "count": 5}]}
        first = await self.finish(args)
        self.assertEqual(first["error"]["code"], "DEPOSIT_INCOMPLETE")
        self.assertEqual(self.node.inventory["iron_ingot"], 5)
        raw = {"tool": "execute_skill", "success": False, "data": first, "error": first["error"]}
        entry = settle_operation(begin_operation("root", "skill", "deposit_items", args), "failed", raw)
        value = progress_value(entry)
        self.assertEqual(value.targets[0].deposited, 2)
        self.assertEqual(value.retained, {"iron_ingot": 2, "oak_log": 2})
        self.node.boxes[2]["iron_ingot"] -= 3
        effective = remaining_arguments(value, args, ["iron_ingot"])
        self.assertEqual(effective["items"][0]["count"], 3)
        second = await self.finish(effective, request_id="second-deposit")
        self.assertTrue(second["success"], second)
        raw = {"tool": "execute_skill", "success": True, "data": second, "error": None}
        updated = advance_progress(value, deposit_receipt(raw, effective), "second")
        self.assertEqual(updated["targets"][0]["deposited"], 5)
        self.assertEqual(self.node.inventory, {"iron_ingot": 2, "oak_log": 2})
        self.assertTrue(verify_completed_progress(progress_value({"deposit_progress": updated}), self.node.world()))
        completed = [step for result in (first, second) for step in result["steps"]
                     if step["tool"] == "transfer_item" and step["result"]["success"]]
        self.assertEqual([step["result"]["data"]["moved"] for step in completed], [2, 3])
        self.assertTrue(all(step["arguments"]["retain_count"] == 2 for step in completed))
        self.assertFalse(self.node.leased)

    async def receive(self, increments):
        r = await self.manager.submit(self.request({"mode": "receive", "receive_seconds": 1}))
        async with asyncio.timeout(2):
            while self.executor.view(r["execution_id"]).get("program_data", {}).get("stage") != "receiving":
                await asyncio.sleep(0.01)
        for name, count in increments.items():
            self.node.inventory[name] = self.node.inventory.get(name, 0) + count
        return await self.manager.wait_view(r["execution_id"], "Steve")

    async def test_inventory_explicit_partial_space_switches_box(self):
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertEqual([self.node.boxes[x]["iron_ingot"] for x in (2, 4)], [64, 61])
        self.assertEqual(self.node.inventory["iron_ingot"], 0)
        self.assertEqual(self.node.inventory["oak_log"], 2)
        self.assertTrue(all(a["allow_partial"] and a["direction"] == "deposit" for a in self.transfers()))
        self.assertEqual(result["data"]["sorting"]["completed"], 2)
        sorted_ids = {a["expected_container_id"] for n, a in self.node.calls if n == "sort_container"}
        self.assertEqual(sorted_ids, {"chest:2,64,0", "chest:4,64,0"})

    async def test_deposit_no_transfer_skips_sort_and_failed_sort_keeps_transfer(self):
        self.node.capacities.update({2: 60, 4: 60, 8: 33})
        full = await self.finish()
        self.assertEqual(full["data"]["transfer_count"], 0)
        self.assertNotIn("sort_container", [n for n, _ in self.node.calls])

        calls_before = len(self.transfers())
        self.node.capacities.update({2: 64, 4: 64})
        self.node.fail_tool = "sort_container"
        result = await self.finish(request_id="sort-rejected")
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.inventory["iron_ingot"], 0)
        self.assertEqual(result["data"]["sorting"]["failed"], 2)
        self.assertGreater(len(self.transfers()) - calls_before, 0)

    async def test_receive_only_new_counts_and_multiple_categories(self):
        result = await self.receive({"iron_ingot": 5, "oak_log": 3})
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.inventory, {"iron_ingot": 5, "oak_log": 2})
        self.assertTrue(all(a["retain_count"] in (5, 2) for a in self.transfers()))
        self.assertNotIn("collect_item", [n for n, _ in self.node.calls])

    async def start_receiving(self):
        r = await self.manager.submit(self.request({"mode": "receive", "receive_seconds": 60}))
        async with asyncio.timeout(2):
            while (self.manager.view(r["execution_id"], "Steve")["data"] or {}).get("stage") != "receiving":
                await asyncio.sleep(0.01)
        return r["execution_id"]

    async def test_finish_receipt_route_wakes_skill_and_deposits_only_new_items(self):
        from app import main
        ident = await self.start_receiving()
        self.node.inventory["iron_ingot"] += 3
        handler = AsyncMock()
        with patch.object(main, "skill_manager", self.manager), patch.object(main, "message_handler", handler):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://agent") as client:
                response = await client.post("/api/agent/steer", json={"player": "Steve", "message": "丢完了！"})
        self.assertTrue(response.json()["data"]["accepted"])
        handler.steer.assert_not_awaited()
        result = await asyncio.wait_for(self.manager.wait_view(ident, "Steve"), 5)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["receive_end_reason"], "player_finished")
        self.assertEqual(result["data"]["requests"][0]["deposited"], 3)
        self.assertEqual(self.node.inventory["iron_ingot"], 5)
        self.assertFalse(self.manager.finish_receipt("Steve", "结束"))

    async def test_finish_receipt_scoped_to_owner_and_receiving_stage(self):
        self.assertFalse(self.manager.finish_receipt("Steve", "结束"))
        ident = await self.start_receiving()
        self.assertFalse(self.manager.finish_receipt("Alex", "好了"))
        self.assertFalse(self.manager.finish_receipt("Steve", "不要结束"))
        self.assertFalse(self.manager.finish_receipt("Steve", "停止"))
        self.assertTrue(self.manager.finish_receipt("steve", "结束。"))
        result = await asyncio.wait_for(self.manager.wait_view(ident, "Steve"), 3)
        self.assertEqual(result["error"]["code"], "NO_NEW_ITEMS")
        self.assertEqual(self.transfers(), [])
        self.assertFalse(self.manager.finish_receipt("Steve", "好了"))

    async def test_cancel_receiving_removes_early_finish_window(self):
        ident = await self.start_receiving()
        result = await self.manager.cancel(ident, "Steve")
        self.assertEqual(result["status"], "cancelled")
        self.assertFalse(self.manager.finish_receipt("Steve", "结束"))
        self.assertEqual(self.transfers(), [])

    async def test_no_new_items_does_not_store_preexisting_inventory(self):
        result = await self.finish({"mode": "receive", "receive_seconds": 1})
        self.assertEqual(result["error"]["code"], "NO_NEW_ITEMS")
        self.assertEqual(self.transfers(), [])
        self.assertEqual(result["data"]["receive_end_reason"], "timeout")
        self.assertFalse(self.manager.finish_receipt("Steve", "结束"))

    async def test_container_transport_batches_keep_original_inventory(self):
        result = await self.finish({"mode": "container", "source_position": {"x": 8, "y": 64, "z": 0},
                                   "items": [{"item_name": "iron_ingot", "count": 7}]})
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.inventory["iron_ingot"], 5)
        self.assertEqual(self.node.boxes[8]["iron_ingot"], 26)
        self.assertTrue(all(a["position"]["x"] != 8 for a in self.transfers() if a["direction"] == "deposit"))

    def add_new_source(self, x=10):
        self.node.boxes[x] = {"iron_ingot": 3}
        self.node.capacities[x] = 64

    async def test_new_source_uses_memory_instead_of_nearest_warehouse(self):
        self.add_new_source()
        result = await self.finish({"mode": "container", "source_selection": "new"})
        self.assertTrue(result["success"], result)
        selection = result["data"]["source_selection"]
        self.assertEqual(selection["selected_id"], "chest:10,64,0")
        self.assertEqual(selection["known_count"], 4)
        self.assertFalse(selection["coverage_complete"])
        self.assertEqual(self.node.boxes[10]["iron_ingot"], 0)
        self.assertEqual(self.node.inventory, {"iron_ingot": 5, "oak_log": 2})
        self.assertEqual({a["position"]["x"] for a in self.transfers() if a["direction"] == "withdraw"}, {10})
        self.assertEqual(len(self.store.list("world", "overworld")), 4)  # 不把源箱擅自登记成目的仓库。

    async def test_multiple_or_no_new_sources_need_clarification_without_opening(self):
        result = await self.finish({"mode": "container", "source_selection": "new"})
        self.assertEqual(result["error"]["code"], "NEW_SOURCE_NOT_FOUND")
        self.add_new_source(10); self.add_new_source(12)
        result = await self.finish({"mode": "container", "source_selection": "new"}, request_id="multiple")
        self.assertEqual(result["error"]["code"], "SOURCE_CONTAINER_AMBIGUOUS")
        self.assertEqual(len(result["data"]["source_selection"]["candidates"]), 2)
        self.assertTrue(result["data"]["source_selection"]["requires_clarification"])
        self.assertEqual(self.transfers(), [])
        self.assertFalse(any(n in {"open_container", "goto_position", "sort_container"} for n, _ in self.node.calls))

    async def test_new_source_history_is_scoped_to_world_and_dimension(self):
        self.add_new_source()
        obs = self.node.observation(10)
        self.store.observe("other-world", "overworld", obs, "minerals")
        self.store.observe("world", "the_nether", obs, "minerals")
        result = await self.finish({"mode": "container", "source_selection": "new"})
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["source_id"], obs["containerId"])

    async def test_missing_historical_position_is_not_assumed_new(self):
        self.store.mark("world", "overworld", "chest:8,64,0", "missing")
        result = await self.finish({"mode": "container", "source_selection": "new"})
        self.assertEqual(result["error"]["code"], "NEW_SOURCE_NOT_FOUND")
        self.assertEqual(self.transfers(), [])

    async def test_new_source_scan_incomplete_or_double_chest_overlap_is_not_guessed(self):
        self.add_new_source()
        original = self.node.handle
        override = {}
        def scan_override(request):
            response = original(request)
            if request.url.path == "/api/tools/execute":
                payload = json.loads(request.content)
                if payload["tool"] == "inspect_containers" and "position" not in payload["arguments"]:
                    body = response.json()
                    body["data"]["data"].update(copy.deepcopy(override))
                    return httpx.Response(200, json=body)
            return response
        self.executor.client.transport = httpx.MockTransport(scan_override)
        new = self.node.observation(10)
        cases = [
            ({"truncated": True}, "SOURCE_SCAN_INCOMPLETE"),
            ({"containers": [{**new, "pairingComplete": False}]}, "SOURCE_SCAN_INCOMPLETE"),
            ({"containers": [{**new, "dimension": "the_nether"}]}, "SOURCE_SCAN_INCOMPLETE"),
            ({"containers": [{**new, "containerId": "chest:8,64,0|10,64,0",
                "positions": [{"x": 8, "y": 64, "z": 0}, new["position"]]}]}, "NEW_SOURCE_NOT_FOUND"),
        ]
        for i, (change, code) in enumerate(cases):
            override.clear(); override.update(change)
            with self.subTest(change=change):
                result = await self.finish({"mode": "container", "source_selection": "new"}, request_id=f"scan-{i}")
                self.assertEqual(result["error"]["code"], code, result)
                self.assertEqual(self.transfers(), [])
                self.assertFalse(any(n == "open_container" for n, _ in self.node.calls))

    async def test_selected_new_source_rechecked_before_transfer(self):
        self.add_new_source()
        original = self.node.handle
        def disappear_after_scan(request):
            response = original(request)
            if request.url.path == "/api/tools/execute":
                payload = json.loads(request.content)
                if payload["tool"] == "inspect_containers" and "position" not in payload["arguments"]:
                    del self.node.boxes[10]
            return response
        self.executor.client.transport = httpx.MockTransport(disappear_after_scan)
        result = await self.finish({"mode": "container", "source_selection": "new"})
        self.assertFalse(result["success"])
        self.assertEqual(self.transfers(), [])

    async def test_container_loads_multiple_types_before_first_delivery(self):
        self.capacious()
        result = await self.finish({"mode": "container", "source_position": {"x": 8, "y": 64, "z": 0}})
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.boxes[8], {"iron_ingot": 0, "oak_log": 0})
        self.assertEqual(self.node.inventory, {"iron_ingot": 5, "oak_log": 2})
        actions = self.transfers()
        self.assertEqual([a["count"] for a in actions if a["direction"] == "withdraw" and a["item_name"] == "iron_ingot"], [33])
        self.assertEqual([a["direction"] for a in actions[:2]], ["withdraw", "withdraw"])
        self.assertEqual([a["item_name"] for a in actions[:2]], ["iron_ingot", "oak_log"])

    async def test_large_batch_summary_is_bounded_and_budget_counts_actual_calls(self):
        self.capacious()
        self.node.boxes[8]["iron_ingot"] = 128
        self.node.inventory_capacity = 71  # 基线7件，最多再装64；两趟，每趟先装满再存。
        result = await self.finish({"mode": "container", "source_position": {"x": 8, "y": 64, "z": 0},
            "items": [{"item_name": "iron_ingot", "count": 128}]}, max_tool_calls=192)
        self.assertTrue(result["success"], result)
        data = result["data"]
        self.assertEqual(data["transfer_count"], 4)
        self.assertEqual(len(data["transfers"]), 2)
        self.assertEqual(sum(t["calls"] for t in data["transfers"]), 4)
        self.assertEqual(data["evidence"][0]["checks"], 2)
        self.assertEqual(data["evidence"][0]["count"], 128)
        self.assertLess(len(json.dumps(data).encode()), 16384)
        self.assertEqual([a["direction"] for a in self.transfers() if a["count"] and a["direction"] == "deposit"], ["deposit", "deposit"])
        self.assertEqual([step["result"]["data"]["inventoryDelta"] for step in result["steps"]
                          if step["tool"] == "transfer_item" and step.get("result", {}).get("success")
                          and step["arguments"]["direction"] == "withdraw"], [64, 64])

    async def test_source_shortage_reports_real_partial_without_using_original(self):
        self.capacious()
        result = await self.finish({"mode": "container", "source_position": {"x": 8, "y": 64, "z": 0},
            "items": [{"item_name": "iron_ingot", "count": 40}]})
        self.assertEqual(result["error"]["code"], "DEPOSIT_INCOMPLETE")
        self.assertEqual(result["data"]["requests"][0]["deposited"], 33)
        self.assertEqual(self.node.inventory["iron_ingot"], 5)

    async def test_ambiguous_item_rejected_before_any_transfer(self):
        self.node.ambiguous = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "RESOURCE_AMBIGUOUS")
        self.assertEqual(self.transfers(), [])

    async def test_source_more_than_256_is_carried_in_one_trip_if_capacity_allows(self):
        self.capacious()
        self.node.boxes[8] = {"iron_ingot": 1000}
        result = await self.finish({"mode": "container", "source_position": {"x": 8, "y": 64, "z": 0}})
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["requests"][0]["deposited"], 1000)
        self.assertEqual(result["data"]["transfer_count"], 2)
        self.assertEqual(self.node.inventory, {"iron_ingot": 5, "oak_log": 2})

    def capacious(self):
        self.node.capacities[2] = 4096

    async def test_no_category_does_not_assign_empty_box_or_withdraw_source(self):
        for r in self.store.list("world", "overworld"):
            if r["container_id"] != "chest:8,64,0":
                self.store.observe("world", "overworld", self.node.observation(r["position"]["x"]), "food")
        result = await self.finish({"mode": "container", "source_position": {"x": 8, "y": 64, "z": 0}})
        self.assertEqual(result["error"]["code"], "DEPOSIT_INCOMPLETE")
        self.assertEqual(self.transfers(), [])
        self.assertTrue(any(i["code"] == "NO_CATEGORY_CONTAINER" for i in result["data"]["issues"]))

    async def test_all_full_preserves_remaining_and_never_drops(self):
        self.node.capacities.update({2: 60, 4: 60, 8: 36})
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "DEPOSIT_INCOMPLETE")
        self.assertEqual(self.node.inventory["iron_ingot"], 5)
        self.assertEqual(result["data"]["requests"][0]["held"], 5)
        self.assertNotIn("drop_item", [n for n, _ in self.node.calls])

    async def test_container_partial_failure_keeps_cargo_and_does_not_fetch_more(self):
        self.node.capacities.update({2: 61, 4: 60})
        result = await self.finish({"mode": "container", "source_position": {"x": 8, "y": 64, "z": 0},
                                   "items": [{"item_name": "iron_ingot", "count": 33}]})
        self.assertEqual(result["error"]["code"], "DEPOSIT_INCOMPLETE")
        self.assertEqual(self.node.inventory["iron_ingot"], 37)  # 原有5加本趟未存32
        self.assertEqual(self.node.boxes[8]["iron_ingot"], 0)
        self.assertEqual(len([a for a in self.transfers() if a["direction"] == "withdraw"]), 1)

    async def test_no_space_for_withdraw_never_reclaims_old_items(self):
        original = self.node.handle
        def full(request):
            if request.url.path == "/api/tools/execute" and json.loads(request.content)["tool"] == "transfer_item":
                payload = json.loads(request.content)
                if payload["arguments"]["direction"] == "withdraw":
                    self.node.calls.append(("transfer_item", payload["arguments"]))
                    return httpx.Response(200, json={"success": True, "data": {"success": False, "tool": "transfer_item", "data": None,
                        "error": {"code": "NO_SPACE", "message": "full"}}, "error": None})
            return original(request)
        self.executor.client.transport = httpx.MockTransport(full)
        result = await self.finish({"mode": "container", "source_position": {"x": 8, "y": 64, "z": 0}})
        self.assertFalse(result["success"])
        self.assertEqual(self.node.inventory, {"iron_ingot": 5, "oak_log": 2})

    async def test_uncertain_transfer_not_retried(self):
        self.node.uncertain_transfer = True
        result = await self.finish()
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(len(self.transfers()), 1)

    async def test_lying_tool_fails_independent_reopen_verification(self):
        self.node.lie_transfer = True
        # 数量小于16保证仅一次调用后即独立复查。
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "DEPOSIT_NOT_VERIFIED")

    async def test_unavailable_or_changed_target_skipped_without_false_missing(self):
        self.node.failed[2] = "CHUNK_UNAVAILABLE"
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertTrue(result["data"]["issues"])
        self.assertEqual(self.store.list("world", "overworld")[0]["state"], "observed")

    async def test_confirmed_removed_target_marked_missing_and_next_used(self):
        del self.node.boxes[2]
        result = await self.finish()
        self.assertTrue(result["success"], result)
        records = {r["container_id"]: r for r in self.store.list("world", "overworld")}
        self.assertEqual(records["chest:2,64,0"]["state"], "missing")
        self.assertFalse(any(a["position"]["x"] == 2 for a in self.transfers()))

    async def test_request_and_transfer_budget_are_bounded(self):
        self.capacious()
        result = await self.finish({"mode": "inventory", "items": [{"item_name": "iron_ingot", "count": 5}], "max_transfers": 1})
        self.assertTrue(result["success"], result)
        # 新执行用大数量，需要多批。
        self.node.inventory["iron_ingot"] = 40
        self.node.capacities[2] = 76  # 本箱只能再存16，余量需要第二次存取。
        result = await self.finish({"mode": "inventory", "items": [{"item_name": "iron_ingot", "count": 40}], "max_transfers": 1}, request_id="limit")
        self.assertEqual(result["error"]["code"], "TRANSFER_LIMIT")

    async def test_duplicate_request_and_world_namespace(self):
        result = await self.finish()
        count = len(self.transfers())
        replay = await self.manager.submit(self.request())
        self.assertEqual(replay["execution_id"], result["execution_id"])
        self.assertEqual(len(self.transfers()), count)
        self.assertEqual(self.store.list("other-world", "overworld"), [])

    async def test_invalid_modes_and_limits(self):
        invalid = [{"mode": "inventory"}, {"mode": "container"}, {"source_position": {"x": 8, "y": 64, "z": 0}},
            {"receive_seconds": 61}, {"receive_seconds": True}, {"max_transfers": 97}, {"search_radius": 17},
            {"mode": "inventory", "items": [{"item_name": "iron_ingot", "count": "2"}]}]
        invalid += [{"source_selection": "new"}, {"mode": "container", "source_selection": "nearest"},
            {"mode": "container", "source_selection": "new", "source_position": {"x": 8, "y": 64, "z": 0}}]
        for args in invalid:
            with self.subTest(args=args), self.assertRaises(LLMError):
                await self.manager.submit(self.request(args))

    async def test_cancel_receive_and_timeout_never_starts_deposit(self):
        r = await self.manager.submit(self.request({"mode": "receive", "receive_seconds": 20}))
        await asyncio.sleep(0.05)
        result = await self.manager.cancel(r["execution_id"], "Steve")
        self.assertEqual(result["status"], "cancelled")
        result = await self.finish({"mode": "receive"}, timeout_seconds=0.1, request_id="timeout")
        self.assertEqual(result["error"]["code"], "TASK_TIMEOUT")
        self.assertEqual(self.transfers(), [])
        self.assertFalse(self.node.leased)
        self.assertFalse(self.manager.finish_receipt("Steve", "结束"))

    async def test_disconnect_and_dimension_change_stop_before_side_effect(self):
        self.node.offline = True
        result = await self.finish()
        self.assertFalse(result["success"])
        self.assertEqual(self.transfers(), [])

    async def test_dimension_change_during_receipt_does_not_deposit(self):
        r = await self.manager.submit(self.request({"mode": "receive", "receive_seconds": 1}))
        await asyncio.sleep(0.05)
        self.node.dimension = "the_nether"
        result = await self.manager.wait_view(r["execution_id"], "Steve")
        self.assertEqual(result["error"]["code"], "DIMENSION_CHANGED")
        self.assertEqual(self.transfers(), [])

    async def test_runtime_natural_language_selects_deposit_skill(self):
        from dataclasses import replace
        from app.config import load_settings
        from app.intent import MessageRequest
        from app.orchestration import AgentRuntime, PlanDecision
        settings = replace(load_settings({}), llm_api_key="mock", llm_model="mock", task_timeout=8)
        llm, planner = AsyncMock(), AsyncMock()
        planner.decide.return_value = PlanDecision(mode="direct", reason="入库")
        llm.tool_completion.side_effect = [{"tool_calls": [{"id": "deposit", "type": "function", "function": {
            "name": "execute_skill", "arguments": json.dumps({"skill": "deposit_items", "arguments": {
                "mode": "inventory", "items": [{"item_name": "iron_ingot", "count": 5}]}})}}]},
            {"tool_calls": [{"id": "finish", "type": "function", "function": {"name": "finish_task", "arguments": json.dumps({
                "status": "completed", "summary": "铁锭放好了。"})}}]}]
        runtime = AgentRuntime(settings, llm, self.executor.client, planner=planner, skill_manager=self.manager)
        result = await runtime.run(MessageRequest(player="Steve", message="把背包的五个铁锭入库"))
        self.assertEqual(result["reply"], "铁锭放好了。")
        self.assertEqual(self.node.inventory["iron_ingot"], 0)

    async def test_runtime_small_round_budget_allows_real_skill_internal_calls(self):
        from dataclasses import replace
        from app.config import load_settings
        from app.intent import MessageRequest
        from app.orchestration import AgentRuntime, PlanDecision
        settings = replace(load_settings({}), llm_api_key="mock", llm_model="mock", task_timeout=8,
                           task_max_tool_calls=2, skill_max_tool_calls=64)
        llm, planner = AsyncMock(), AsyncMock()
        planner.decide.return_value = PlanDecision(mode="direct", reason="入库")
        llm.tool_completion.side_effect = [{"tool_calls": [{"id": "deposit", "type": "function", "function": {
            "name": "execute_skill", "arguments": json.dumps({"skill": "deposit_items", "arguments": {
                "mode": "inventory", "items": [{"item_name": "iron_ingot", "count": 5}]}})}}]},
            {"tool_calls": [{"id": "finish", "type": "function", "function": {"name": "finish_task", "arguments": json.dumps({
                "status": "completed", "summary": "铁锭放好了。"})}}]}]
        runtime = AgentRuntime(settings, llm, self.executor.client, planner=planner, skill_manager=self.manager)
        result = await runtime.run(MessageRequest(player="Steve", message="把五个铁锭入库"))
        self.assertEqual(result["reply"], "铁锭放好了。")
        self.assertEqual(self.node.inventory["iron_ingot"], 0)
        observed = [json.loads(m["content"]) for m in llm.tool_completion.call_args.args[0]
                    if m.get("role") == "tool"][-1]
        self.assertTrue(observed["success"], observed)
        self.assertGreater(observed["data"]["calls"], settings.task_max_tool_calls)
        self.assertLessEqual(observed["data"]["calls"], settings.skill_max_tool_calls)
        self.assertTrue(observed["data"]["verification"])

    async def test_runtime_new_chest_parameters_reach_memory_selection(self):
        from dataclasses import replace
        from app.config import load_settings
        from app.intent import MessageRequest
        from app.orchestration import AgentRuntime, PlanDecision
        self.add_new_source()
        settings = replace(load_settings({}), llm_api_key="mock", llm_model="mock", task_timeout=8)
        llm, planner = AsyncMock(), AsyncMock()
        planner.decide.return_value = PlanDecision(mode="direct", reason="新源箱入库")
        llm.tool_completion.side_effect = [{"tool_calls": [{"id": "new-source", "type": "function", "function": {
            "name": "execute_skill", "arguments": json.dumps({"skill": "deposit_items", "arguments": {
                "mode": "container", "source_selection": "new"}})}}]},
            {"tool_calls": [{"id": "finish", "type": "function", "function": {"name": "finish_task", "arguments": json.dumps({
                "status": "completed", "summary": "新箱子的东西放入仓库了。"})}}]}]
        runtime = AgentRuntime(settings, llm, self.executor.client, planner=planner, skill_manager=self.manager)
        result = await runtime.run(MessageRequest(player="Steve", message="我新放了一个箱子在这，把里面的东西放入仓库"))
        self.assertEqual(result["reply"], "新箱子的东西放入仓库了。")
        self.assertEqual({a["position"]["x"] for a in self.transfers() if a["direction"] == "withdraw"}, {10})
        self.assertIn("source_selection", json.dumps(llm.tool_completion.call_args_list[0].args, ensure_ascii=False))
        self.assertEqual(self.node.inventory, {"iron_ingot": 5, "oak_log": 2})

    async def test_real_http_node_windows_physics_and_two_stage_cargo_transport(self):
        code = (self.root / "agent/test/fixtures/deposit_http.js").read_text(encoding="utf-8")
        proc = await asyncio.create_subprocess_exec("node", "-e", code, cwd=self.root / "minecraft-bot",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        executor = None
        store = ContainerStore()
        try:
            port = int(await asyncio.wait_for(proc.stdout.readline(), 8))
            client = ToolClient(Settings(f"http://127.0.0.1:{port}", 3, "127.0.0.1", 8000))
            executor = TaskManager(client, poll_interval=0.01)
            manager = SkillManager(create_skill_registry(store, container_world_id="real"), executor)
            r = await manager.submit(SkillRequest(player="Steve", request_id="scan", skill="register_containers", arguments={}))
            registered = await asyncio.wait_for(manager.wait_view(r["execution_id"], "Steve"), 50)
            self.assertTrue(registered["success"], registered)
            r = await manager.submit(self.request({"mode": "container", "source_position": {"x": 8, "y": 64, "z": 0},
                "items": [{"item_name": "iron_ingot", "count": 130}]}))
            result = await asyncio.wait_for(manager.wait_view(r["execution_id"], "Steve"), 60)
            self.assertTrue(result["success"], result)
            self.assertEqual(result["data"]["requests"][0]["deposited"], 130)
            self.assertEqual(sum(t["count"] for t in result["data"]["transfers"] if t["direction"] == "withdraw"), 130)
            self.assertEqual(result["data"]["transfer_count"], 2)
            self.assertGreaterEqual(result["data"]["sorting"]["completed"], 2)
            self.assertEqual((await client.request("GET", "/api/world"))["inventory"][0]["name"], "iron_pickaxe")
            self.assertTrue(result["verification"]["verified"])
        finally:
            if executor:
                await executor.close()
            store.close(); proc.terminate(); await proc.communicate()

    async def test_verifier_rejects_original_inventory_loss(self):
        result = await self.receive({"iron_ingot": 3})
        self.assertTrue(result["success"], result)
        before = self.node.world(); after = copy.deepcopy(before)
        after["inventory"] = []
        checks = DepositItems(self.store, "world").verify(DepositParameters(), result["data"], before, after).checks
        self.assertFalse(next(c for c in checks if c.criterion == "original_inventory_preserved").passed)

    async def test_new_source_with_real_node_scan_http_and_physics(self):
        code = (self.root / "agent/test/fixtures/deposit_http.js").read_text(encoding="utf-8")
        proc = await asyncio.create_subprocess_exec("node", "-e", code, cwd=self.root / "minecraft-bot",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        executor, store = None, ContainerStore()
        try:
            port = int(await asyncio.wait_for(proc.stdout.readline(), 8))
            client = ToolClient(Settings(f"http://127.0.0.1:{port}", 3, "127.0.0.1", 8000))
            executor = TaskManager(client, poll_interval=0.01)
            manager = SkillManager(create_skill_registry(store, container_world_id="real"), executor)
            # 只登记目标仓库；第二个真实方块容器留作“新源箱”。
            registered = await manager.submit(SkillRequest(player="Steve", request_id="known", skill="register_containers",
                arguments={"action": "scan", "position": {"x": 3, "y": 64, "z": 0}}))
            checked = await asyncio.wait_for(manager.wait_view(registered["execution_id"], "Steve"), 50)
            self.assertTrue(checked["success"], checked)
            submitted = await manager.submit(self.request({"mode": "container", "source_selection": "new"}))
            result = await asyncio.wait_for(manager.wait_view(submitted["execution_id"], "Steve"), 60)
            self.assertTrue(result["success"], result)
            self.assertEqual(result["data"]["source_id"], "barrel:8,64,0")
            self.assertEqual(result["data"]["requests"][0]["deposited"], 130)
            self.assertTrue(result["verification"]["verified"])
            self.assertEqual(len(store.list("real", "overworld")), 1)
        finally:
            if executor:
                await executor.close()
            store.close(); proc.terminate(); await proc.communicate()
