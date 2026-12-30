"""Real Skill/TaskManager + shared Mock HTTP inventory and warehouse state."""
import copy
import json
import unittest

import httpx

from app.config import Settings
from app.containers import ContainerStore
from app.execution.manager import TaskManager
from app.orchestration import source_haul_progress as haul
from app.orchestration.execution_ledger import begin_operation, settle_operation
from app.tool_client import ToolClient
from skills import SkillManager, SkillRequest
from skills.catalog import create_skill_registry
from skills.runtime import SkillSubmissionRejected
import test_deposit_items as fixture


class SourceHaulSkillTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        fixture.DepositTests.setUpClass()
        cls.catalog, cls.classes = fixture.DepositTests.catalog, fixture.DepositTests.classes

    async def asyncSetUp(self):
        self.store = ContainerStore()
        self.node = fixture.WarehouseNode(self.catalog, self.classes)
        self.node.inventory = {"iron_ingot": 1, "coal": 1}
        self.node.inventory_capacity = 6
        self.node.boxes[8] = {"iron_ingot": 5}
        self.node.capacities.update({2: 62, 4: 60})
        for x in (2, 4, 6):
            self.store.observe("world", "overworld", self.node.observation(x), "blocks" if x == 6 else "minerals")
        original = self.node.handle

        def handle(request):
            inventory = dict(self.node.inventory)
            boxes = copy.deepcopy(self.node.boxes)
            response = original(request)
            if request.url.path != "/api/tools/execute" or response.status_code != 200:
                return response
            payload, body = json.loads(request.content), response.json()
            if payload["tool"] == "transfer_item" and body["data"]["success"]:
                args, data = payload["arguments"], body["data"]["data"]
                name, x = args["item_name"], args["position"]["x"]
                data.update(item=name, moved=abs(data["inventoryDelta"]), inventoryBefore=inventory.get(name, 0),
                            inventoryAfter=self.node.inventory.get(name, 0), containerBefore=boxes[x].get(name, 0),
                            containerAfter=self.node.boxes[x].get(name, 0))
                self.node.receipts[payload["requestId"]]["result"] = copy.deepcopy(body["data"])
            return httpx.Response(200, json=body)

        self.client = ToolClient(Settings("http://node", 1, "127.0.0.1", 8000), httpx.MockTransport(handle))
        self.executor = TaskManager(self.client, poll_interval=0.001, heartbeat_interval=0.05)
        self.manager = SkillManager(create_skill_registry(self.store, container_world_id="world"), self.executor)

    async def asyncTearDown(self):
        await self.executor.close()
        self.store.close()

    async def first(self):
        args = {"mode": "container", "source_selection": "new"}
        request = SkillRequest(player="Steve", request_id="haul-first", skill="deposit_items", arguments=args)
        submitted = await self.manager.submit(request)
        result = await self.manager.wait_view(submitted["execution_id"], "Steve")
        self.assertEqual(result["error"]["code"], "DEPOSIT_INCOMPLETE")
        self.assertEqual(self.node.inventory, {"iron_ingot": 3, "coal": 1})
        self.assertEqual(self.node.boxes[8]["iron_ingot"], 1)
        raw = {"tool": "execute_skill", "success": False, "data": result, "error": result["error"]}
        entry = settle_operation(begin_operation("root", "skill", "deposit_items", args), "failed", raw)
        value = haul.progress_value(entry)
        self.assertEqual(haul.summary(value)[0]["held"], 2)
        self.assertEqual(haul.summary(value)[0]["uncollected"], 1)
        return value, result

    async def resume(self, value):
        args = haul.continuation_arguments(value, {"mode": "container", "source_selection": "new"}, [])
        request = SkillRequest(player="Steve", request_id="haul-next", skill="deposit_items", arguments=args)
        submitted = await self.manager.submit(request, continuation=value.model_dump())
        return await self.manager.wait_view(submitted["execution_id"], "Steve"), args

    async def test_cargo_delivered_before_only_one_more_item_is_withdrawn_and_new_box_is_ignored(self):
        value, first_result = await self.first()
        original = copy.deepcopy(first_result)
        self.node.boxes[2]["iron_ingot"] -= 3
        self.node.boxes[10], self.node.capacities[10] = {"iron_ingot": 40}, 64
        offset = len(self.node.calls)
        result, args = await self.resume(value)
        self.assertTrue(result["success"], result)
        transfers = [a for n, a in self.node.calls[offset:] if n == "transfer_item"]
        self.assertEqual([a["direction"] for a in transfers], ["deposit", "withdraw", "deposit"])
        self.assertEqual([a["position"]["x"] for a in transfers], [2, 8, 2])
        self.assertEqual([step["result"]["data"]["moved"] for step in result["steps"] if step["tool"] == "transfer_item"], [2, 1, 1])
        self.assertFalse(any(n == "inspect_containers" and "radius" in a for n, a in self.node.calls[offset:]))
        self.assertEqual(self.node.inventory, {"iron_ingot": 1, "coal": 1})
        self.assertEqual(self.node.boxes[8]["iron_ingot"], 0)
        self.assertEqual(self.node.boxes[10]["iron_ingot"], 40)
        observation = haul.receipt({"tool": "execute_skill", "success": True, "data": result, "error": None}, args, value.model_dump())
        self.assertIsNotNone(observation, result)
        updated = haul.advance_progress(value, observation, "next")
        self.assertTrue(haul.verify_completed_progress(haul.progress_value({"source_haul_progress": updated}), self.node.world()))
        self.assertEqual(first_result, original)
        self.assertFalse(self.node.leased)

    async def test_still_full_continuation_keeps_existing_cargo_and_does_not_withdraw_more(self):
        value, _ = await self.first()
        offset = len(self.node.calls)
        result, args = await self.resume(value)
        self.assertEqual(result["error"]["code"], "DEPOSIT_INCOMPLETE")
        self.assertFalse(any(n == "transfer_item" and a["direction"] == "withdraw" for n, a in self.node.calls[offset:]))
        self.assertEqual(self.node.inventory, {"iron_ingot": 3, "coal": 1})
        raw = {"tool": "execute_skill", "success": False, "data": result, "error": result["error"]}
        observation = haul.receipt(raw, args, value.model_dump())
        self.assertIsNotNone(observation, result)
        self.assertEqual(haul.advance_progress(value, observation, "full")["targets"], value.model_dump()["targets"])
        self.assertFalse(self.node.leased)

    async def test_changed_source_stock_fails_before_delivering_cargo_or_withdrawing_anything(self):
        value, _ = await self.first()
        self.node.boxes[8]["iron_ingot"] = 2
        self.node.boxes[2]["iron_ingot"] -= 3
        offset = len(self.node.calls)
        result, _ = await self.resume(value)
        self.assertEqual(result["error"]["code"], "HAUL_SOURCE_CHANGED")
        self.assertFalse(any(n == "transfer_item" for n, _ in self.node.calls[offset:]))
        self.assertFalse(self.node.leased)

    async def test_private_continuation_is_not_an_llm_argument_and_wrong_request_is_rejected_prelease(self):
        value, _ = await self.first()
        args = haul.continuation_arguments(value, {"mode": "container", "source_selection": "new"}, [])
        with self.assertRaises(SkillSubmissionRejected):
            await self.manager.submit(SkillRequest(player="Steve", request_id="forged", skill="deposit_items",
                arguments={**args, "continuation": value.model_dump()}))
        args["source_position"] = {"x": 10, "y": 64, "z": 0}
        with self.assertRaises(SkillSubmissionRejected):
            await self.manager.submit(SkillRequest(player="Steve", request_id="wrong", skill="deposit_items", arguments=args),
                                      continuation=value.model_dump())
        self.assertFalse(self.node.leased)

    async def test_source_changed_after_held_delivery_is_rechecked_before_next_withdrawal(self):
        value, _ = await self.first()
        self.node.boxes[2]["iron_ingot"] -= 3
        original = self.client.transport
        changed = False

        def refill_after_delivery(request):
            nonlocal changed
            response = original.handler(request)
            if request.url.path == "/api/tools/execute" and response.status_code == 200:
                payload, body = json.loads(request.content), response.json()
                if (not changed and payload["tool"] == "transfer_item" and body["data"]["success"]
                        and payload["arguments"]["direction"] == "deposit"):
                    self.node.boxes[8]["iron_ingot"] += 1
                    changed = True
            return response

        self.client.transport = httpx.MockTransport(refill_after_delivery)
        offset = len(self.node.calls)
        result, _ = await self.resume(value)
        self.assertEqual(result["error"]["code"], "HAUL_SOURCE_CHANGED")
        self.assertFalse(any(n == "transfer_item" and a["direction"] == "withdraw" for n, a in self.node.calls[offset:]))
        self.assertEqual(self.node.inventory, {"iron_ingot": 1, "coal": 1})
        self.assertFalse(self.node.leased)
