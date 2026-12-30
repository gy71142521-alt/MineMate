import asyncio
import copy
import json
from collections import defaultdict
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import main
from app.config import Settings, load_settings
from app.containers import ContainerStore
from app.execution.manager import TaskManager
from app.llm_client import LLMError
from app.tool_client import ToolClient
from skills import SkillManager, SkillRequest
from skills.catalog import create_skill_registry
from skills.register_containers import RegisterContainers, RegisterParameters
from skills.withdraw_items import WithdrawParameters
from test_execution import MockNode


class ContainerNode(MockNode):
    def __init__(self, catalog, observation):
        super().__init__(catalog)
        self.observation = copy.deepcopy(observation)
        self.location = {"x": 0, "y": 64, "z": 0}
        self.absent = self.unloaded = self.blocked = self.far = self.lie_arrival = False
        self.dimension = "overworld"
        self.open_uncertain = self.changed = self.false_snapshot = self.scan_truncated = False
        self.withdrawn = defaultdict(int)

    def world(self):
        world = super().world()
        world["player"].update(position=copy.deepcopy(self.location), dimension=self.dimension, alive=True)
        return world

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
        identity = {k: copy.deepcopy(self.observation[k]) for k in (
            "containerId", "blockName", "position", "positions", "pairingComplete", "dimension")}
        if name == "inspect_containers":
            if self.unloaded and "position" in args:
                result.update(success=False, data=None, error={"code": "CHUNK_UNAVAILABLE", "message": "unloaded"})
            else:
                data.update(exists=not self.absent, containers=[] if self.absent else [identity],
                            truncated=self.scan_truncated, inventoryObserved=False)
        elif name == "inspect_block":
            data.update(name="air" if self.absent else "chest", position=args["position"], visible=not self.blocked and not self.far)
        elif name == "resolve_resource":
            data.update(candidates=[{"kind": "item", "name": args["query"]}], ambiguous=False)
        elif name == "find_interaction_positions":
            data["candidates"] = [] if self.blocked else [{"position": {"x": 1, "y": 64, "z": 0}}]
        elif name == "goto_position":
            if not self.lie_arrival and not self.pending_forever:
                self.location = {k: args[k] for k in ("x", "y", "z")}
                self.far = False
        elif name == "open_container":
            data.update(copy.deepcopy(self.observation))
            if self.open_uncertain:
                data["status"] = "uncertain"
            if self.changed:
                data["containerId"] = "different"
            if self.false_snapshot:
                data["classification"]["occupiedSlots"] += 1
        elif name == "classify_container_item":
            data.update(item_name=args["item_name"], category="minerals" if args["item_name"] in {"iron_ingot", "coal"} else "blocks", basis="test")
        elif name == "sort_container":
            data.update(containerId=self.observation["containerId"], verified=True, freedSlots=0,
                verification={k: True for k in ("itemsConserved", "inventoryUnchanged", "cursorEmpty", "grouped", "consolidated", "layoutConfirmed")})
        elif name == "transfer_item":
            item = args["item_name"]
            available = sum(i.get("count", 0) for i in self.observation.get("items", []) if i.get("name") == item)
            amount = args["count"]
            if available < amount:
                result.update(success=False, data=None, error={"code": "INSUFFICIENT_ITEMS", "message": "short"})
            else:
                self.observation["items"] = [dict(i) for i in self.observation["items"]]
                for i in self.observation["items"]:
                    if i["name"] == item:
                        i["count"] -= amount
                        break
                self.inventory[item] = self.inventory.get(item, 0) + amount
                self.withdrawn[item] += amount
                data.update(status="completed", item=item, inventoryDelta=amount, containerDelta=-amount)
        self.receipts[payload["requestId"]]["result"] = copy.deepcopy(result)
        return httpx.Response(200, json={"success": True, "data": result, "error": None})


class ContainerTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[2] / "minecraft-bot"
        code = """
const {EventEmitter}=require('node:events');const {createToolSystem}=require('./src/tools');
const {classifySlots}=require('./src/tools/interaction/classification');const r=createToolSystem(new EventEmitter());
const reg=require('prismarine-registry')('1.21.4');const p={x:2,y:64,z:0};
console.log(JSON.stringify({tools:r.list(), observation:{type:'container',containerId:'chest:2,64,0',
blockName:'chest',position:p,positions:[p],pairingComplete:true,dimension:'overworld',capacity:27,emptySlots:24,
inventoryObserved:true,observedAt:1234,...classifySlots(reg,[{name:'diamond',count:1,slot:0},{name:'coal',count:3,slot:1},{name:'oak_log',count:64,slot:2}])}}));r.dispose();
"""
        value = json.loads(subprocess.check_output(["node", "-e", code], cwd=root, encoding="utf-8"))
        cls.catalog, cls.observation = value["tools"], value["observation"]

    async def asyncSetUp(self):
        self.store = ContainerStore()
        self.node = ContainerNode(self.catalog, self.observation)
        client = ToolClient(Settings("http://node", 1, "127.0.0.1", 8000), httpx.MockTransport(self.node.handle))
        self.executor = TaskManager(client, poll_interval=0.001, heartbeat_interval=0.01)
        self.manager = SkillManager(create_skill_registry(self.store, container_world_id="test-world"), self.executor)

    async def asyncTearDown(self):
        await self.executor.close()
        self.store.close()

    def request(self, args=None, **extra):
        return SkillRequest.model_validate({"player": "Steve", "request_id": "containers", "skill": "register_containers", "arguments": args or {}, **extra})

    async def finish(self, args=None, **extra):
        result = await self.manager.submit(self.request(args, **extra))
        return await asyncio.wait_for(self.manager.wait_view(result["execution_id"], "Steve"), 3)

    def names(self):
        return [n for n, _ in self.node.calls]

    def withdraw_request(self, items, **extra):
        request_id = extra.pop("request_id", "withdraw")
        return SkillRequest.model_validate({"player": "Steve", "request_id": request_id, "skill": "withdraw_items",
            "arguments": {"items": items, **extra}})

    async def finish_withdraw(self, items, **extra):
        submitted = await self.manager.submit(self.withdraw_request(items, **extra))
        return await asyncio.wait_for(self.manager.wait_view(submitted["execution_id"], "Steve"), 3)

    async def test_withdraw_parameters_are_strict_and_duplicate_items_rejected(self):
        for args in ({"items": []}, {"items": [{"item_name": "iron_ingot", "count": 0}]},
                     {"items": [{"item_name": "iron_ingot", "count": 4097}]},
                     {"items": [{"item_name": "iron_ingot", "count": 1}, {"item_name": "iron_ingot", "count": 2}]},
                     {"items": [{"item_name": "iron_ingot", "count": "2"}]}):
            with self.subTest(args=args), self.assertRaises(LLMError):
                await self.manager.submit(SkillRequest.model_validate({"player": "Steve", "request_id": "bad-withdraw",
                    "skill": "withdraw_items", "arguments": args}))

    async def test_withdraw_multiple_items_takes_requested_amount_without_16_split(self):
        self.store.observe("test-world", "overworld", self.observation)
        self.node.observation["items"].append({"name": "iron_ingot", "count": 40, "slot": 4})
        self.node.observation["classification"]["slotCounts"]["minerals"] += 1
        self.node.observation["classification"]["occupiedSlots"] += 1
        result = await self.finish_withdraw([{"item_name": "iron_ingot", "count": 20}, {"item_name": "coal", "count": 1}])
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.withdrawn["iron_ingot"], 20)
        self.assertEqual(self.node.withdrawn["coal"], 1)
        self.assertEqual([args["count"] for name, args in self.node.calls if name == "transfer_item"], [20, 1])
        sorts = [args for name, args in self.node.calls if name == "sort_container"]
        self.assertEqual(len(sorts), 1, "同一箱多物品应在离箱时统一整理一次")
        self.assertEqual(sorts[0]["position"], self.observation["position"])
        self.assertEqual(result["data"]["sorting"]["completed"], 1)
        self.assertEqual(result["verification"]["checks"][0]["passed"], True)

    async def test_withdraw_without_transfer_does_not_sort_and_rejected_sort_is_reported(self):
        self.store.observe("test-world", "overworld", self.observation)
        self.node.observation["items"] = [i for i in self.node.observation["items"] if i["name"] != "iron_ingot"]
        self.node.observation["classification"]["occupiedSlots"] -= 1
        self.node.observation["classification"]["slotCounts"]["minerals"] -= 1
        missing = await self.finish_withdraw([{"item_name": "iron_ingot", "count": 1}], request_id="empty-source")
        self.assertEqual(missing["error"]["code"], "ITEMS_INSUFFICIENT")
        self.assertNotIn("sort_container", self.names())

        self.node.observation["items"].append({"name": "iron_ingot", "count": 1, "slot": 4})
        self.node.fail_tool = "sort_container"
        partial = await self.finish_withdraw([{"item_name": "iron_ingot", "count": 1}], request_id="sort-rejected")
        self.assertTrue(partial["success"], partial)
        self.assertEqual(self.node.withdrawn["iron_ingot"], 1)
        self.assertEqual(partial["data"]["sorting"]["failed"], 1)
        self.assertEqual(partial["data"]["sorting"]["results"][0]["status"], "failed")

    async def test_withdraw_shortage_keeps_partial_transfers_and_reports_error(self):
        self.store.observe("test-world", "overworld", self.observation)
        self.node.observation["items"].append({"name": "iron_ingot", "count": 3, "slot": 4})
        self.node.observation["classification"]["slotCounts"]["minerals"] += 1
        self.node.observation["classification"]["occupiedSlots"] += 1
        result = await self.finish_withdraw([{"item_name": "iron_ingot", "count": 8}], request_id="short")
        self.assertFalse(result["success"])
        self.assertEqual(result["error"]["code"], "ITEMS_INSUFFICIENT")
        self.assertEqual(self.node.withdrawn["iron_ingot"], 3)
        self.assertEqual(result["data"]["requests"][0]["taken"], 3)

    async def test_real_withdraw_skill_receipts_support_remaining_quantity_after_stock_replenishment(self):
        from app.orchestration.execution_ledger import begin_operation, settle_operation
        from app.orchestration.withdrawal_progress import progress_value, remaining_arguments, withdrawal_receipt, advance_progress
        self.node.inventory = {"iron_ingot": 1}
        self.node.observation["items"].append({"name": "iron_ingot", "count": 2, "slot": 4})
        self.node.observation["classification"]["slotCounts"]["minerals"] += 1
        self.node.observation["classification"]["occupiedSlots"] += 1
        self.store.observe("test-world", "overworld", self.node.observation)
        original = self.node.handle

        def full_transfer_receipt(request):
            before_inventory = dict(self.node.inventory)
            before_stock = copy.deepcopy(self.node.observation["items"])
            response = original(request)
            if request.url.path != "/api/tools/execute" or response.status_code != 200:
                return response
            payload, body = json.loads(request.content), response.json()
            if payload["tool"] == "transfer_item" and body["data"]["success"]:
                item = payload["arguments"]["item_name"]
                data = body["data"]["data"]
                data.update(moved=data["inventoryDelta"], inventoryBefore=before_inventory.get(item, 0),
                            inventoryAfter=self.node.inventory.get(item, 0),
                            containerBefore=sum(i["count"] for i in before_stock if i["name"] == item),
                            containerAfter=sum(i["count"] for i in self.node.observation["items"] if i["name"] == item))
                self.node.receipts[payload["requestId"]]["result"] = copy.deepcopy(body["data"])
            return httpx.Response(200, json=body)

        self.executor.client.transport = httpx.MockTransport(full_transfer_receipt)
        requested = [{"item_name": "iron_ingot", "count": 5}]
        partial = await self.finish_withdraw(requested)
        self.assertEqual(partial["error"]["code"], "ITEMS_INSUFFICIENT")
        raw = {"tool": "execute_skill", "success": False, "data": partial, "error": partial["error"]}
        entry = settle_operation(begin_operation("root", "skill", "withdraw_items", {"items": requested}), "failed", raw)
        value = progress_value(entry)
        effective = remaining_arguments(value, {"items": requested}, ["iron_ingot"])
        self.assertEqual(effective["items"][0]["count"], 3)
        for item in self.node.observation["items"]:
            if item["name"] == "iron_ingot":
                item["count"] = 3
        complete = await self.finish_withdraw(effective["items"], request_id="continue")
        self.assertTrue(complete["success"], complete)
        second = {"tool": "execute_skill", "success": True, "data": complete, "error": None}
        receipt = withdrawal_receipt(second, effective)
        updated = advance_progress(value, receipt, "next")
        self.assertEqual(updated["targets"][0]["taken"], 5)
        self.assertEqual(self.node.inventory["iron_ingot"], 6)
        self.assertEqual(self.node.withdrawn["iron_ingot"], 5)
        self.assertEqual([a["count"] for n, a in self.node.calls if n == "transfer_item"], [2, 3])
        self.assertFalse(self.node.leased)

    async def test_scan_real_category_data_persists_without_any_item_modifications(self):
        result = await self.finish()
        self.assertTrue(result["success"], result)
        record = self.store.list("test-world", "overworld")[0]
        self.assertEqual(record["category"], "minerals")
        self.assertEqual(record["occupied_slots"], 3)
        self.assertFalse(record["inventory_current"])
        self.assertNotIn("items", record)
        self.assertEqual(self.names(), ["inspect_containers", "inspect_block", "open_container"])
        self.assertFalse(self.node.leased)

    async def test_list_only_reads_history_no_navigation_or_opening(self):
        await self.finish()
        old_calls = len(self.node.calls)
        self.node.absent = True
        result = await self.finish({"action": "list"}, request_id="history")
        self.assertTrue(result["success"], result)
        self.assertEqual(len(self.node.calls), old_calls)
        self.assertEqual(result["data"]["records"][0]["last_observed"], 1234)
        self.assertFalse(result["data"]["inventory_current"])

    async def test_assign_and_auto_recheck_actual_box_manual_use_persists_when_empty(self):
        args = {"action": "assign", "position": {"x": 2, "y": 64, "z": 0}, "category": "food"}
        result = await self.finish(args)
        self.assertEqual(result["data"]["observed"][0]["category"], "food")
        o = self.node.observation
        o["items"] = []; o["emptySlots"] = 27
        o["classification"].update(inferredCategory="unclassified", occupiedSlots=0,
            slotCounts={c: 0 for c in o["classification"]["categories"]}, dominantRatio=0)
        await self.finish(request_id="empty")
        record = self.store.list("test-world", "overworld")[0]
        self.assertEqual(record["category"], "food")
        self.assertEqual(record["inferred_category"], "unclassified")
        result = await self.finish({**args, "category": "auto"}, request_id="auto")
        self.assertEqual(result["data"]["observed"][0]["category"], "unclassified")

    async def test_disappeared_box_marked_missing_only_after_direct_loaded_check(self):
        await self.finish()
        self.node.absent = True
        result = await self.finish(request_id="missing")
        self.assertFalse(result["success"])
        self.assertEqual(self.store.list("test-world", "overworld")[0]["state"], "missing")
        self.assertEqual(self.node.calls[-1], ("inspect_containers", {"position": {"x": 2, "y": 64, "z": 0}}))

    async def test_unloaded_box_is_not_marked_missing_or_reopened(self):
        await self.finish()
        self.node.absent = self.node.unloaded = True
        result = await self.finish(request_id="unloaded")
        self.assertFalse(result["success"])
        self.assertEqual(self.store.list("test-world", "overworld")[0]["state"], "unavailable")
        self.assertEqual(self.names().count("open_container"), 1)

    async def test_navigation_rechecks_real_arrival_and_uses_zero_range(self):
        self.node.far = True
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertEqual(next(a for n, a in self.node.calls if n == "goto_position")["arrival_range"], 0)
        self.assertIn("get_movement_task", self.names())

    async def test_fake_arrival_or_unreachable_never_registers_or_moves_items(self):
        self.node.far = self.node.lie_arrival = True
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "CONTAINER_REGISTRATION_PARTIAL")
        self.assertNotIn("open_container", self.names())
        self.assertEqual(self.store.list("test-world", "overworld"), [])

    async def test_uncertain_or_identity_mismatch_not_saved(self):
        for flag in ("open_uncertain", "changed", "false_snapshot"):
            setattr(self.node, flag, True)
            result = await self.finish(request_id=flag)
            self.assertFalse(result["success"])
            self.assertEqual(self.store.list("test-world", "overworld"), [])
            setattr(self.node, flag, False)

    async def test_strict_parameters_and_invalid_category_never_persist(self):
        for args in ({"search_radius": 17}, {"search_radius": True}, {"max_containers": 17},
                     {"action": "assign"}, {"category": "food"}, {"action": "drop"}):
            with self.subTest(args=args), self.assertRaises(LLMError):
                await self.manager.submit(self.request(args))
        result = await self.finish({"action": "assign", "category": "valuable", "position": {"x": 2, "y": 64, "z": 0}})
        self.assertEqual(result["error"]["code"], "INVALID_CONTAINER_CATEGORY")
        self.assertEqual(self.store.list("test-world", "overworld"), [])

    async def test_truncation_is_explicit_and_duplicate_request_never_reopens(self):
        self.node.scan_truncated = True
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertTrue(result["data"]["truncated"])
        again = await self.manager.submit(self.request())
        self.assertEqual(again["execution_id"], result["execution_id"])
        self.assertEqual(self.names().count("open_container"), 1)

    async def test_timeout_cancel_and_disconnect_stop_without_persisting(self):
        self.node.far = self.node.pending_forever = True
        result = await self.finish(timeout_seconds=0.05)
        self.assertEqual(result["error"]["code"], "TASK_TIMEOUT")
        record = await self.manager.submit(self.request(request_id="cancel"))
        await asyncio.sleep(0.02)
        result = await self.manager.cancel(record["execution_id"], "Steve")
        self.assertEqual(result["status"], "cancelled")
        self.node.offline = True
        result = await self.finish(request_id="offline")
        self.assertFalse(result["success"])
        self.assertEqual(self.store.list("test-world", "overworld"), [])

    async def test_storage_survives_restart_world_dimension_separation_and_preserves_purpose(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "warehouse.sqlite3"
            store = ContainerStore(path)
            store.observe("one", "overworld", self.observation)
            store.close()
            store = ContainerStore(path)
            try:
                self.assertEqual(store.list("two", "overworld"), [])
                self.assertEqual(store.list("one", "the_nether"), [])
                self.assertEqual(store.list("one", "overworld")[0]["category"], "minerals")
                changed = copy.deepcopy(self.observation)
                changed["classification"]["inferredCategory"] = "blocks"
                result = store.observe("one", "overworld", changed)
                self.assertEqual(result["category"], "minerals")
                self.assertEqual(result["inferred_category"], "blocks")
                changed["containerId"] = "barrel:2,64,0"; changed["blockName"] = "barrel"
                store.observe("one", "overworld", changed)
                self.assertEqual(next(r for r in store.list("one", "overworld") if r["block_name"] == "chest")["state"], "replaced")
            finally:
                store.close()

    async def test_inventory_change_cannot_claim_registration_has_no_effect(self):
        result = await self.finish()
        before, after = self.node.world(), self.node.world()
        after["inventory"].append({"name": "dirt", "count": 1, "slot": 9})
        skill = RegisterContainers(self.store, "test-world")
        checks = skill.verify(RegisterParameters(), result["data"], before, after).checks
        self.assertFalse(next(c for c in checks if c.criterion == "inventory_unchanged").passed)

    async def test_http_submit_uses_registered_skill(self):
        with patch.object(main, "skill_manager", self.manager):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://agent") as client:
                response = await client.post("/api/agent/skills/execute", json=self.request().model_dump())
                self.assertEqual(response.status_code, 202)
                result = await self.manager.wait_view(response.json()["data"]["execution_id"], "Steve")
                self.assertTrue(result["success"], result)

    async def test_runtime_routes_natural_language_to_registered_skill(self):
        from dataclasses import replace
        from app.intent import MessageRequest
        from app.orchestration import AgentRuntime, PlanDecision
        settings = replace(load_settings({}), llm_api_key="mock", llm_model="mock", task_timeout=4)
        llm, planner = AsyncMock(), AsyncMock()
        planner.decide.return_value = PlanDecision(mode="direct", reason="登记附近箱子")
        llm.tool_completion.side_effect = [{"tool_calls": [{"id": "scan", "type": "function", "function": {
            "name": "execute_skill", "arguments": json.dumps({"skill": "register_containers", "arguments": {"action": "scan"}})}}]},
            {"tool_calls": [{"id": "finish", "type": "function", "function": {"name": "finish_task", "arguments": json.dumps({
                "status": "completed", "summary": "附近箱子的用途记住了。"})}}]}]
        runtime = AgentRuntime(settings, llm, self.executor.client, planner=planner, skill_manager=self.manager)
        result = await runtime.run(MessageRequest(player="Steve", message="记住附近箱子存放的物品类型"))
        self.assertEqual(result["reply"], "附近箱子的用途记住了。")
        self.assertEqual(len(self.store.list("test-world", "overworld")), 1)
        self.assertEqual(self.names().count("open_container"), 1)

    async def test_real_node_http_classification_navigation_and_persisted_memory(self):
        root = Path(__file__).resolve().parents[2]
        script = (root / "agent/test/fixtures/containers_http.js").read_text(encoding="utf-8")
        process = await asyncio.create_subprocess_exec("node", "-e", script, cwd=root / "minecraft-bot",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        executor = None
        try:
            port = int(await asyncio.wait_for(process.stdout.readline(), 5))
            client = ToolClient(Settings(f"http://127.0.0.1:{port}", 2, "127.0.0.1", 8000))
            executor = TaskManager(client, poll_interval=0.01)
            manager = SkillManager(create_skill_registry(self.store, container_world_id="real-http"), executor)
            record = await manager.submit(self.request())
            result = await asyncio.wait_for(manager.wait_view(record["execution_id"], "Steve"), 40)
            self.assertTrue(result["success"], result)
            saved = self.store.list("real-http", "overworld")
            self.assertEqual({r["category"] for r in saved}, {"minerals", "unclassified"})
            self.assertEqual(len(saved), 2)
            names = [step["tool"] for step in result["steps"]]
            self.assertEqual(names.count("open_container"), 2)
            self.assertIn("goto_position", names)
            self.assertNotIn("transfer_item", names)
            self.assertTrue(result["verification"]["verified"])
        finally:
            if executor:
                await executor.close()
            process.terminate()
            await process.communicate()

    async def test_container_config_validation(self):
        settings = load_settings({"CONTAINER_WORLD_ID": "demo-world", "CONTAINER_DB_PATH": "warehouse.sqlite3"})
        self.assertEqual(settings.container_world_id, "demo-world")
        self.assertEqual(settings.container_db_path, "warehouse.sqlite3")
        for env in ({"CONTAINER_WORLD_ID": ""}, {"CONTAINER_WORLD_ID": "../world"}, {"CONTAINER_DB_PATH": "\x00"}):
            with self.assertRaises(ValueError):
                load_settings(env)
