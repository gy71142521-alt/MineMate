import asyncio
import copy
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import AsyncMock

import httpx

from app.config import Settings
from app.execution.manager import ExecutionError, TaskManager
from app.inventory_policy import InventoryPolicy
from app.llm_client import LLMError
from app.tool_client import ToolClient
from skills import SkillManager, SkillRequest
from skills.catalog import create_skill_registry
from test_gather_resource import GatheringNode


def discard(name="dirt", count=16, ident="drop1"):
    return {"id": ident, "type": "function", "function": {
        "name": "drop_item", "arguments": json.dumps({"item_name": name, "count": count})}}


class FullNode(GatheringNode):
    def __init__(self, catalog):
        super().__init__(catalog)
        self.full = True
        self.inventory = {"dirt": 32, "diamond": 1}
        self.uncertain_drop = self.stays_full = False

    def handle(self, request):
        response = super().handle(request)
        if request.url.path == "/api/tools/execute":
            payload = json.loads(request.content)
            if payload["tool"] == "drop_item":
                result, args = response.json()["data"], payload["arguments"]
                if result["success"]:
                    if args.get("if_full_for") and not self.full:
                        result["data"].update(dropped=0, skipped="space_available")
                        self.receipts[payload["requestId"]]["result"] = copy.deepcopy(result)
                        return httpx.Response(200, json={"success": True, "data": result, "error": None})
                    self.inventory[args["item_name"]] -= args["count"]
                    if self.inventory[args["item_name"]] == 0 and not self.stays_full:
                        self.full = False
                    result["data"].update(dropped=args["count"],
                                          status="uncertain" if self.uncertain_drop else "completed")
                    self.receipts[payload["requestId"]]["result"] = copy.deepcopy(result)
                    return httpx.Response(200, json={"success": True, "data": result, "error": None})
        return response


class InventoryPolicyTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[2] / "minecraft-bot"
        command = "const {EventEmitter}=require('node:events');const {createToolSystem}=require('./src/tools');const r=createToolSystem(new EventEmitter());console.log(JSON.stringify(r.list()));r.dispose();"
        cls.definitions = json.loads(subprocess.check_output(["node", "-e", command], cwd=root, text=True, encoding="utf-8"))
        cls.catalog = {item["name"]: item for item in cls.definitions}

    async def asyncSetUp(self):
        self.llm = AsyncMock()
        self.llm.tool_completion.return_value = {"tool_calls": [discard(), discard(ident="drop2")]}
        self.policy = InventoryPolicy(self.llm)
        self.node = FullNode(self.definitions)
        client = ToolClient(Settings("http://node", 1, "127.0.0.1", 8000), httpx.MockTransport(self.node.handle))
        self.executor = TaskManager(client, poll_interval=0.001, heartbeat_interval=0.01,
                                    inventory_policy=self.policy)
        self.manager = SkillManager(create_skill_registry(), self.executor)

    async def asyncTearDown(self):
        await self.executor.close()

    def request(self, **extra):
        return SkillRequest.model_validate({"player": "Steve", "request_id": "full-gather",
            "skill": "gather_resource", "arguments": {"resource": "oak_log", "count": 1},
            "goal": "收集一个原木，保留钻石", **extra})

    async def finish(self, **extra):
        submitted = await self.manager.submit(self.request(**extra))
        return await asyncio.wait_for(self.manager.wait_view(submitted["execution_id"], "Steve"), 3)

    def names(self):
        return [name for name, _ in self.node.calls]

    async def test_full_skill_discards_model_choice_and_resumes_original_pickup(self):
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.assertEqual(self.names().count("mine_block"), 1)
        self.assertEqual(self.names().count("collect_item"), 2)
        self.assertEqual(self.names().count("drop_item"), 2)
        self.assertEqual(self.node.inventory["dirt"], 0)
        self.assertEqual(self.node.inventory["diamond"], 1)
        self.assertEqual(self.node.inventory["oak_log"], 1)
        self.assertEqual([s["status"] for s in result["steps"] if s["tool"] == "collect_item"], ["failed", "completed"])
        self.assertTrue(result["verification"]["verified"])
        self.assertFalse(self.node.leased)
        messages, tools = self.llm.tool_completion.call_args.args
        context = json.loads(messages[1]["content"])
        self.assertEqual(context["context"]["goal"], "收集一个原木，保留钻石")
        self.assertEqual(context["context"]["pickup"]["item_name"], "oak_log")
        self.assertEqual(tools[0]["function"]["parameters"], self.catalog["drop_item"]["parameters"])

    async def test_not_full_never_calls_model_or_drops(self):
        self.node.full = False
        result = await self.finish()
        self.assertTrue(result["success"], result)
        self.llm.tool_completion.assert_not_awaited()
        self.assertNotIn("drop_item", self.names())

    async def test_model_may_choose_diamond_without_value_whitelist(self):
        self.llm.tool_completion.return_value = {"tool_calls": [discard("diamond", 1)]}
        result = await self.finish(goal="采集一个原木")
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.inventory["diamond"], 0)
        self.assertEqual(self.node.inventory["dirt"], 32)

    async def test_entire_invalid_batch_rejected_before_any_drop(self):
        bad_calls = [discard("missing", 1), discard(count=17), discard(count=0), discard(count="1"),
                     discard(count=True), {**discard(), "type": "shell"}]
        shell = discard()
        shell["function"]["name"] = "mine_block"
        bad_calls.append(shell)
        bad_json = discard()
        bad_json["function"]["arguments"] = "not JSON"
        bad_calls.append(bad_json)
        for bad in bad_calls:
            with self.subTest(call=bad):
                self.llm.tool_completion.return_value = {"tool_calls": [discard(), bad]}
                with self.assertRaises(ExecutionError) as error:
                    await self.policy.choose(self.node.world(), {}, self.catalog)
                self.assertEqual(error.exception.code, "INVALID_DISCARD_CHOICE")
        self.assertEqual(self.node.calls, [])

    async def test_cumulative_overdraft_and_duplicate_ids_rejected(self):
        for calls in ([discard(), discard(ident="b"), discard(ident="c")],
                      [discard(), discard()], [discard(ident=str(i)) for i in range(5)]):
            self.llm.tool_completion.return_value = {"tool_calls": calls}
            with self.assertRaises(ExecutionError) as error:
                await self.policy.choose(self.node.world(), {}, self.catalog)
            self.assertEqual(error.exception.code, "INVALID_DISCARD_CHOICE")

    async def test_equipment_does_not_free_main_inventory_space(self):
        world = self.node.world()
        world["inventory"] = [{"name": "diamond_helmet", "count": 1, "slot": 5}]
        with self.assertRaises(ExecutionError):
            await self.policy.choose(world, {}, self.catalog)
        self.llm.tool_completion.assert_not_awaited()

    async def test_no_choice_returns_truthful_failure_without_fallback_value_list(self):
        self.llm.tool_completion.return_value = {"content": "都需要保留"}
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "INVENTORY_NO_DISCARD_CHOICE")
        self.assertNotIn("drop_item", self.names())

    async def test_model_timeout_or_unavailable_does_not_drop(self):
        for code in ("LLM_TIMEOUT", "LLM_NOT_CONFIGURED"):
            self.llm.tool_completion.side_effect = LLMError(503, code, "model unavailable")
            result = await self.finish(request_id=code)
            self.assertEqual(result["error"]["code"], code)
        self.assertNotIn("drop_item", self.names())

    async def test_uncertain_drop_stops_before_second_drop_or_pickup(self):
        self.node.uncertain_drop = True
        result = await self.finish()
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(self.names().count("drop_item"), 1)
        self.assertEqual(self.names().count("collect_item"), 1)

    async def test_recovery_is_bounded_even_if_dropped_items_are_picked_up_again(self):
        self.node.inventory["dirt"] = 64
        self.node.stays_full = True
        self.llm.tool_completion.return_value = {"tool_calls": [discard(count=1)]}
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "INVENTORY_RECOVERY_LIMIT")
        self.assertEqual(self.llm.tool_completion.await_count, 3)
        self.assertEqual(self.names().count("mine_block"), 1)
        self.assertEqual(self.names().count("drop_item"), 3)

    async def test_inventory_changes_while_model_thinks_prevents_drop(self):
        async def choose(*args, **kwargs):
            self.node.inventory["dirt"] = 0
            return {"tool_calls": [discard()]}
        self.llm.tool_completion.side_effect = choose
        result = await self.finish()
        self.assertEqual(result["error"]["code"], "INVENTORY_CHANGED")
        self.assertNotIn("drop_item", self.names())

    async def test_cancellation_during_decision_releases_lease_and_never_drops(self):
        entered = asyncio.Event()

        async def choose(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        self.llm.tool_completion.side_effect = choose
        submitted = await self.manager.submit(self.request())
        await asyncio.wait_for(entered.wait(), 2)
        result = await self.manager.cancel(submitted["execution_id"], "Steve")
        self.assertEqual(result["status"], "cancelled")
        self.assertNotIn("drop_item", self.names())
        self.assertFalse(self.node.leased)

    async def test_duplicate_submission_does_not_drop_again(self):
        result = await self.finish()
        repeated = await self.manager.submit(self.request())
        self.assertEqual(repeated["execution_id"], result["execution_id"])
        self.assertEqual(self.names().count("drop_item"), 2)
        self.assertEqual(self.llm.tool_completion.await_count, 1)

    async def test_no_recovery_for_uncertain_collect_or_missing_entity(self):
        self.node.full = False
        self.node.no_pickup = True
        result = await self.finish()
        self.assertFalse(result["success"])
        self.assertNotIn("drop_item", self.names())
        self.llm.tool_completion.assert_not_awaited()

    async def test_task_timeout_bounds_model_decision(self):
        async def choose(*args, **kwargs):
            await asyncio.Event().wait()
        self.llm.tool_completion.side_effect = choose
        result = await self.finish(timeout_seconds=0.15)
        self.assertEqual(result["error"]["code"], "TASK_TIMEOUT")
        self.assertNotIn("drop_item", self.names())
        self.assertFalse(self.node.leased)

    async def test_disconnect_while_model_thinks_never_discards(self):
        async def choose(*args, **kwargs):
            self.node.offline = True
            return {"tool_calls": [discard()]}
        self.llm.tool_completion.side_effect = choose
        result = await self.finish()
        self.assertFalse(result["success"])
        self.assertNotIn("drop_item", self.names())

    async def test_insufficient_call_budget_does_not_start_discard_batch(self):
        # 7次包含导致INVENTORY_FULL的拾取；之后还需两次丢弃和一次重试。
        result = await self.finish(max_tool_calls=9)
        self.assertEqual(result["error"]["code"], "CALL_LIMIT")
        self.assertNotIn("drop_item", self.names())

    async def test_unavailable_inventory_never_calls_model(self):
        world = self.node.world()
        world["availability"]["inventory"] = "unavailable"
        with self.assertRaises(ExecutionError) as error:
            await self.policy.choose(world, {}, self.catalog)
        self.assertEqual(error.exception.code, "INVENTORY_UNAVAILABLE")
        self.llm.tool_completion.assert_not_awaited()

    async def test_capacity_guard_stops_remaining_drops_after_first_free_slot(self):
        self.llm.tool_completion.return_value = {"tool_calls": [discard("diamond", 1), discard(ident="b")]}
        result = await self.finish(goal="收集一个原木")
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.inventory["dirt"], 32)
        drops = [s for s in result["steps"] if s["tool"] == "drop_item"]
        self.assertEqual(drops[-1]["result"]["data"]["skipped"], "space_available")
        self.assertTrue(all(s["arguments"]["if_full_for"] == "oak_log" for s in drops))

    async def test_shared_gateway_parser_accepts_object_arguments_but_rejects_duplicate_keys(self):
        call = discard()
        call["index"] = 0
        call["function"]["arguments"] = {"item_name": "dirt", "count": 16}
        self.llm.tool_completion.return_value = {"tool_calls": [call]}
        self.assertEqual(await self.policy.choose(self.node.world(), {}, self.catalog),
                         [{"item_name": "dirt", "count": 16}])
        call["function"]["arguments"] = '{"item_name":"dirt","count":1,"count":16}'
        with self.assertRaises(ExecutionError) as error:
            await self.policy.choose(self.node.world(), {}, self.catalog)
        self.assertEqual(error.exception.code, "INVALID_DISCARD_CHOICE")

    async def test_recovery_passes_actual_pickup_entity_for_disposal_aim_and_resumes_same_entity(self):
        self.node.item_entity_visible = True
        result = await self.finish()
        self.assertTrue(result["success"], result)
        drops = [args for name, args in self.node.calls if name == "drop_item"]
        pickups = [args for name, args in self.node.calls if name == "collect_item"]
        self.assertTrue(all(args["pickup_entity_id"] == 900 for args in drops))
        self.assertEqual([args["entity_id"] for args in pickups], [900, 900])
        self.assertEqual(self.names().count("mine_block"), 1)

    async def test_model_cannot_redirect_inventory_disposal_to_player_or_invent_pickup_id(self):
        for extra in ({"recipient": "Steve"}, {"pickup_entity_id": 999}):
            call = discard()
            call["function"]["arguments"] = json.dumps({"item_name": "dirt", "count": 16, **extra})
            self.llm.tool_completion.return_value = {"tool_calls": [call]}
            with self.assertRaises(ExecutionError) as error:
                await self.policy.choose(self.node.world(), {}, self.catalog)
            self.assertEqual(error.exception.code, "INVALID_DISCARD_CHOICE")

    async def test_natural_language_gift_routes_recipient_using_live_node_schema(self):
        from dataclasses import replace
        from app.config import load_settings
        from app.intent import MessageRequest
        from app.orchestration import AgentRuntime, PlanDecision

        settings = replace(load_settings({}), llm_api_key="mock-key", llm_model="mock",
                           task_timeout=3, task_max_steps=3)
        model, client, planner = AsyncMock(), AsyncMock(), AsyncMock()
        planner.decide.return_value = PlanDecision(mode="direct", reason="递给玩家")
        client.catalog.return_value = (self.catalog, 0)
        client.request.return_value = self.node.world()
        client.execute.return_value = {"success": True, "tool": "drop_item", "data": {
            "status": "completed", "dropped": 1, "recipient": "Steve", "deliveryConfirmed": False}, "error": None}
        give = discard("diamond", 1)
        give["function"]["arguments"] = json.dumps({"item_name": "diamond", "count": 1, "recipient": "Steve"})
        model.tool_completion.side_effect = [{"tool_calls": [give]}, {"tool_calls": [{
            "id": "finish", "type": "function", "function": {"name": "finish_task", "arguments": json.dumps({
                "status": "completed", "summary": "朝你丢出来了。"})}}]}]
        runtime = AgentRuntime(settings, model, client, planner=planner)
        result = await runtime.run(MessageRequest(player="Steve", message="丢给我一个钻石"))
        self.assertEqual(client.execute.call_args.args[:2], ("drop_item", {
            "item_name": "diamond", "count": 1, "recipient": "Steve"}))
        self.assertEqual(result["reply"], "朝你丢出来了。")
