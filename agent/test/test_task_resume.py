"""Two-turn resume regression: use persisted checkpoints, not model memory guesses."""
import copy
import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

from app.config import load_settings
from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import DeterministicSummarizer, MemoryConfig, MemoryManager, SQLiteEventStore
from app.orchestration import AgentRuntime, PlanDecision
from skills.catalog import create_skill_registry


def response(name, arguments, identity):
    return {"tool_calls": [{"id": identity, "type": "function",
                           "function": {"name": name, "arguments": json.dumps(arguments)}}]}


class TaskResumeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "memory.sqlite3"
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False),
                                    DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.settings = replace(load_settings({}), llm_api_key="unit-placeholder", llm_model="mock",
                                task_timeout=5, task_max_steps=8, task_max_tool_calls=16)
        self.world = {"timestamp": 1, "availability": {"player": "available", "inventory": "available"},
                      "player": {"alive": True, "dimension": "overworld"},
                      "inventory": [{"name": "iron_ingot", "count": 4, "slot": 9}]}
        self.client = AsyncMock()
        schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
        self.client.catalog.return_value = ({"inspect_inventory": {
            "name": "inspect_inventory", "description": "inventory", "parameters": schema, "mutates": False}}, 1)
        async def snapshot(*_args):
            return copy.deepcopy(self.world)
        self.client.request.side_effect = snapshot
        self.client.execute.return_value = {"success": True, "tool": "inspect_inventory",
                                            "data": {"status": "completed", "items": []}, "error": None}
        self.llm = AsyncMock()
        self.planner = AsyncMock()
        self.planner.decide.return_value = PlanDecision.model_validate({
            "mode": "direct", "outcome": {"kind": "inventory", "required_skill": "craft_item",
            "verify_inventory": [{"item": "iron_chestplate", "mode": "increase", "count": 1}]}})
        self.skills = AsyncMock()
        self.skills.registry = create_skill_registry()
        async def craft(request, **_kwargs):
            self.assertEqual(request.goal, "就用你背包内的东西，制作一个铁胸甲")
            self.world["inventory"] = [{"name": "iron_chestplate", "count": 1, "slot": 9}]
            return {"execution_id": "craft-1", "skill": request.skill, "status": "completed",
                    "success": True, "data": {"item_name": "iron_chestplate"},
                    "verification": {"verified": True}, "steps": [], "calls": 1, "error": None}
        self.skills.submit.side_effect = craft
        self.runtime = self.make_runtime()

    def make_runtime(self):
        return AgentRuntime(self.settings, self.llm, self.client, memory=self.memory,
                            planner=self.planner, skill_manager=self.skills)

    async def wait_for_materials(self):
        self.llm.tool_completion.side_effect = [
            response("inspect_inventory", {}, "inspect"),
            response("finish_task", {"status": "blocked", "summary": "还缺4个铁锭，等你补充。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="就用你背包内的东西，制作一个铁胸甲"))
        self.skills.submit.assert_not_awaited()
        self.client.execute.assert_awaited_once()
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["plan"]["mode"], "direct")
        self.assertEqual(checkpoint["task_status"], "waiting_player")
        self.assertEqual(checkpoint["plan_version"], 1)
        self.assertEqual(checkpoint["initial_snapshot"]["inventory"][0]["count"], 4)
        return checkpoint

    async def test_direct_skill_shortage_saves_waiting_checkpoint(self):
        self.skills.submit.side_effect = None
        self.skills.submit.return_value = {"execution_id": "shortage", "skill": "craft_item",
            "status": "failed", "success": False, "verification": {"verified": False},
            "data": {"awaiting_player": True, "missing_items": [{"name": "iron_ingot", "missing": 4}]},
            "steps": [], "calls": 1, "error": {"code": "MATERIALS_MISSING"}}
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "craft_item",
            "arguments": {"item_name": "iron_chestplate", "count": 1}}, "shortage")]
        await self.runtime.run(MessageRequest(player="Steve", message="就用你背包内的东西，制作一个铁胸甲"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["task_status"], "waiting_player")
        self.assertEqual(checkpoint["plan"]["mode"], "direct")
        self.assertEqual(checkpoint["plan"]["goal"], "就用你背包内的东西，制作一个铁胸甲")

    async def test_resume_keeps_original_increase_baseline(self):
        await self.wait_for_materials()
        # A goal item appearing before continuation must not reset increase baseline.
        self.world["inventory"].append({"name": "iron_chestplate", "count": 1, "slot": 10})
        self.llm.tool_completion.side_effect = [response("finish_task", {
            "status": "completed", "summary": "已经有了。"}, "finish")]
        # No verified crafting evidence was recorded: still cannot claim completed.
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertIn("目标技能没有通过核验", result["reply"])
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["initial_snapshot"]["inventory"],
                         [{"name": "iron_ingot", "count": 4, "slot": 9}])
        self.skills.submit.assert_not_awaited()
        self.planner.decide.assert_awaited_once()

    async def test_unknown_skill_result_is_not_resumable(self):
        self.skills.submit.side_effect = None
        self.skills.submit.return_value = {"execution_id": "unknown", "skill": "craft_item",
            "status": "uncertain", "success": False, "verification": {"verified": False},
            "data": {}, "steps": [], "calls": 1, "error": {"code": "UNCONFIRMED_RESULT"}}
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "craft_item",
            "arguments": {"item_name": "iron_chestplate", "count": 1}}, "unknown"),
            response("finish_task", {"status": "blocked", "summary": "合成结果未知。"}, "blocked")]
        await self.runtime.run(MessageRequest(player="Steve", message="就用你背包内的东西，制作一个铁胸甲"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["task_status"], "blocked")

    async def test_direct_preflight_resume_survives_restart_preserves_id_and_goal(self):
        checkpoint = await self.wait_for_materials()
        await self.memory.close()
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False),
                                    DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.runtime = self.make_runtime()
        self.world["inventory"][0]["count"] = 8
        seen = []
        async def continue_task(messages, *_args, **_kwargs):
            seen.append(copy.deepcopy(messages))
            if len(seen) == 1:
                self.assertTrue(any("[恢复任务]" in (m.get("content") or "") for m in messages))
                self.assertIn('"count": 8', str(messages))
                return response("execute_skill", {"skill": "craft_item", "arguments": {
                    "item_name": "iron_chestplate", "count": 1}}, "craft")
            return response("finish_task", {"status": "completed", "summary": "铁胸甲做好了。"}, "done")
        self.llm.tool_completion.side_effect = continue_task
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "铁胸甲做好了。")
        self.assertTrue(any("恢复任务 task_id=" + checkpoint["task_id"] in line for line in logs.output))
        self.assertTrue(any("plan_version=1 mode=direct" in line for line in logs.output))
        self.planner.decide.assert_awaited_once()
        self.skills.submit.assert_awaited_once()
        self.assertIsNone(await self.memory.latest_task_checkpoint("Steve"))

    async def test_unready_world_does_not_resume_or_execute_skill(self):
        await self.wait_for_materials()
        self.world["availability"]["player"] = "unavailable"
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_NOT_READY")
        self.skills.submit.assert_not_awaited()
        self.planner.decide.assert_awaited_once()

    async def test_dimension_change_does_not_restore_old_task(self):
        await self.wait_for_materials()
        self.world["player"]["dimension"] = "the_nether"
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_WORLD_CHANGED")
        self.skills.submit.assert_not_awaited()

    async def test_legacy_direct_checkpoint_zero_version_resumes_as_one(self):
        checkpoint = await self.wait_for_materials()
        checkpoint["plan_version"] = 0
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        self.llm.tool_completion.side_effect = [response("finish_task", {
            "status": "blocked", "summary": "还缺4个铁锭。"}, "wait-again")]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertTrue(any("plan_version=1 mode=direct" in line for line in logs.output))
        self.planner.decide.assert_awaited_once()

    async def test_conversation_blocked_is_not_a_resumable_game_goal(self):
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "conversation"})
        self.llm.tool_completion.side_effect = [response("finish_task", {
            "status": "blocked", "summary": "你想整理什么？"}, "clarify")]
        await self.runtime.run(MessageRequest(player="Steve", message="你好"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["task_status"], "blocked")

    async def test_partial_with_progress_resumes_same_task_after_restart(self):
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action"})
        self.client.catalog.return_value[0]["inspect_inventory"]["mutates"] = True
        self.llm.tool_completion.side_effect = [response("inspect_inventory", {}, "action"),
            response("finish_task", {"status": "partial", "summary": "已有进展，等你补料。",
                                     "reason": "waiting_player"}, "partial")]
        await self.runtime.run(MessageRequest(player="Steve", message="按顺序完成两个操作"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["lifecycle"]["state"], "waiting_player")
        self.assertEqual(checkpoint["lifecycle"]["resume_policy"], "continue")
        await self.memory.close()
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False), DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.runtime = self.make_runtime()
        self.llm.tool_completion.side_effect = [response("finish_task", {"status": "partial", "summary": "还未完成。"}, "next")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        resumed = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(resumed["task_id"], checkpoint["task_id"])
        self.assertEqual(resumed["original_goal"], checkpoint["original_goal"])
        self.assertEqual(resumed["initial_snapshot"], checkpoint["initial_snapshot"])
        self.planner.decide.assert_awaited_once()
        self.client.execute.assert_awaited_once()

    async def test_reasonless_partial_also_preserves_task(self):
        self.llm.tool_completion.side_effect = [response("finish_task", {"status": "partial", "summary": "还有剩余。"}, "partial")]
        await self.runtime.run(MessageRequest(player="Steve", message="制作铁胸甲"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["task_status"], "partial")
        self.assertEqual(checkpoint["lifecycle"]["state"], "paused")
        self.assertEqual(checkpoint["lifecycle"]["resume_policy"], "continue")

    async def test_settled_progress_resume_across_node_operation_types(self):
        for operation in ("mine_block", "craft_item", "transfer_item", "furnace_add_input", "place_block"):
            with self.subTest(operation=operation):
                self.planner.reset_mock()
                self.client.execute.reset_mock()
                self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action"})
                self.client.catalog.return_value = ({operation: {"name": operation, "description": operation,
                    "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}, "mutates": True}}, 1)
                self.client.execute.return_value = {"success": True, "tool": operation, "data": {"status": "completed"}, "error": None}
                runtime = AgentRuntime(self.settings, self.llm, self.client, self.memory, self.planner)
                self.llm.tool_completion.side_effect = [response(operation, {}, "action"),
                    response("finish_task", {"status": "partial", "summary": "第一部分已完成。"}, "partial")]
                await runtime.run(MessageRequest(player="Steve", message="完成分阶段游戏操作"))
                first = await self.memory.latest_task_checkpoint("Steve")
                self.assertTrue(first["lifecycle"]["effects_settled"])
                self.llm.tool_completion.side_effect = [response("finish_task", {"status": "blocked",
                    "reason": "waiting_player", "summary": "等待下一批材料。"}, "wait")]
                await runtime.run(MessageRequest(player="Steve", message="继续"))
                second = await self.memory.latest_task_checkpoint("Steve")
                self.assertEqual(first["task_id"], second["task_id"])
                self.planner.decide.assert_awaited_once()
                if operation == "furnace_add_input":
                    self.assertEqual(self.client.execute.await_count, 2)
                    self.assertEqual(self.client.execute.await_args_list[0].args[0], "open_furnace")
                    self.assertEqual(self.client.execute.await_args_list[1].args[0], operation)
                elif operation == "transfer_item":
                    self.assertEqual(self.client.execute.await_count, 3)
                    self.assertEqual([call.args[0] for call in self.client.execute.await_args_list],
                                     ["open_container", "inspect_inventory", operation])
                else:
                    self.client.execute.assert_awaited_once()

    async def test_unknown_resume_does_not_fall_back_to_history_or_call_model(self):
        await self.test_unknown_skill_result_is_not_resumable()
        self.llm.tool_completion.reset_mock()
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.llm.tool_completion.assert_not_awaited()
        self.planner.decide.assert_awaited_once()
        self.skills.submit.assert_awaited_once()

    async def test_running_checkpoint_requires_inspection(self):
        checkpoint = await self.wait_for_materials()
        from app.orchestration.lifecycle import Lifecycle
        checkpoint["lifecycle"] = Lifecycle().model_dump()
        checkpoint["task_status"] = "running"
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        self.llm.tool_completion.reset_mock()
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.llm.tool_completion.assert_not_awaited()

    async def test_cancellation_and_model_failure_persist_final_lifecycle(self):
        for mode in ("cancel", "model_error", "timeout", "internal_error"):
            with self.subTest(mode=mode):
                entered = asyncio.Event()
                async def complete(*_args, **_kwargs):
                    entered.set()
                    if mode == "model_error":
                        raise LLMError(502, "LLM_ERROR", "mock")
                    if mode == "internal_error":
                        raise RuntimeError("mock")
                    await asyncio.Event().wait()
                self.runtime = self.make_runtime()
                if mode == "timeout":
                    self.runtime.settings = replace(self.settings, task_timeout=0.2)
                self.llm.tool_completion.side_effect = complete
                work = asyncio.create_task(self.runtime.run(MessageRequest(player="Steve", message="制作铁胸甲")))
                await asyncio.wait_for(entered.wait(), 2)
                if mode == "cancel":
                    work.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await work
                elif mode in {"model_error", "internal_error"}:
                    with self.assertRaises(LLMError):
                        await work
                else:
                    await work
                checkpoint = await self.memory.latest_task_checkpoint("Steve")
                self.assertEqual(checkpoint["lifecycle"]["stop_reason"], {"cancel": "cancelled"}.get(mode, mode))
                self.assertEqual(checkpoint["lifecycle"]["resume_policy"],
                                 "none" if mode in {"cancel", "internal_error"} else "continue")

    async def test_inflight_skill_timeout_remains_unknown_after_cancel(self):
        self.runtime.settings = replace(self.settings, task_timeout=0.2)
        async def submit(*_args, **_kwargs):
            await asyncio.Event().wait()
        self.skills.submit.side_effect = submit
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "craft_item",
            "arguments": {"item_name": "iron_chestplate", "count": 1}}, "inflight")]
        await self.runtime.run(MessageRequest(player="Steve", message="制作铁胸甲"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["lifecycle"]["state"], "needs_inspection")
        self.assertFalse(checkpoint["lifecycle"]["effects_settled"])

    async def test_structured_clarification_does_not_resume_action_goal(self):
        self.llm.tool_completion.side_effect = [response("finish_task", {"status": "blocked", "reason": "clarification",
            "summary": "材料来源是哪一个？"}, "clarify")]
        await self.runtime.run(MessageRequest(player="Steve", message="制作铁胸甲"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["lifecycle"]["resume_policy"], "none")
        with self.assertRaises(LLMError):
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.planner.decide.assert_awaited_once()

    def chest_goal(self):
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={
            "kind": "inventory", "required_skill": "craft_item", "verify_inventory": [
                {"item": "chest", "mode": "increase", "count": 1}]})

    async def test_late_craft_inventory_confirmation_allows_chest_without_recrafting_planks(self):
        from test_craft_confirmation import craft_observation, world
        self.chest_goal()
        self.world = world(oak_log=2, iron_ingot=3)
        async def submit(request, **_kwargs):
            if request.arguments["item_name"] == "oak_planks":
                self.world = world(oak_planks=8, iron_ingot=3)
                result = craft_observation()
                return {"execution_id": "original", **result["data"], "success": False, "error": result["error"]}
            self.assertEqual(request.arguments["item_name"], "chest")
            self.world = world(chest=1, iron_ingot=3)
            return {"execution_id": "chest", "skill": "craft_item", "success": True, "status": "completed",
                    "data": {"item_name": "chest"}, "verification": {"verified": True}, "steps": [], "calls": 1}
        self.skills.submit.side_effect = submit
        planks = {"skill": "craft_item", "arguments": {"item_name": "oak_planks", "count": 8}}
        self.llm.tool_completion.side_effect = [response("execute_skill", planks, "planks"),
            response("execute_skill", planks, "duplicate"),
            response("execute_skill", {"skill": "craft_item", "arguments": {"item_name": "chest", "count": 1}}, "chest"),
            response("finish_task", {"status": "completed", "summary": "箱子做好了。"}, "done")]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="做一个箱子"))
        self.assertEqual(result["reply"], "箱子做好了。")
        self.assertEqual(self.skills.submit.await_count, 2)
        self.assertTrue(any("合成只读核验" in line for line in logs.output))
        self.assertEqual(self.runtime.progress("Steve")["task"]["lifecycle"]["state"], "completed")
        self.assertIsNone(await self.memory.latest_task_checkpoint("Steve"))

    async def test_original_uncertain_receipt_can_be_checked_after_restart_then_continue_chest(self):
        from test_craft_confirmation import craft_observation, world
        self.chest_goal()
        self.world = world(oak_log=2, iron_ingot=3)
        async def first_submit(*_args, **_kwargs):
            self.world = world(oak_log=1, oak_planks=4, iron_ingot=3)
            result = craft_observation()
            return {"execution_id": "original", **result["data"], "success": False, "error": result["error"]}
        self.skills.submit.side_effect = first_submit
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "craft_item", "arguments": {
            "item_name": "oak_planks", "count": 8}}, "planks"),
            response("finish_task", {"status": "partial", "summary": "合成结果待确认。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="做一个箱子"))
        original = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(original["lifecycle"]["state"], "needs_inspection")
        self.assertTrue(original["recovery_tool_results"])
        await self.memory.close()
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False), DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.runtime = self.make_runtime()
        self.world = world(oak_planks=8, iron_ingot=3)
        seen = []
        async def next_response(messages, *_args, **_kwargs):
            seen.append(copy.deepcopy(messages))
            if len(seen) == 1:
                return response("execute_skill", {"skill": "craft_item", "arguments": {
                    "item_name": "chest", "count": 1}}, "chest")
            return response("finish_task", {"status": "completed", "summary": "箱子做好了。"}, "done")
        async def next_submit(request, **_kwargs):
            self.assertEqual(request.goal, "做一个箱子")
            self.assertEqual(request.arguments["item_name"], "chest")
            self.world = world(chest=1, iron_ingot=3)
            return {"execution_id": "chest", "skill": "craft_item", "success": True, "status": "completed",
                    "data": {"item_name": "chest"}, "verification": {"verified": True}, "steps": [], "calls": 1}
        self.skills.submit.side_effect = next_submit
        self.llm.tool_completion.side_effect = next_response
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "箱子做好了。")
        self.assertTrue(any("恢复任务 task_id=" + original["task_id"] in line for line in logs.output))
        self.assertTrue(any("合成只读核验" in str(m.get("content")) for m in seen[0]))
        self.assertEqual(self.skills.submit.await_count, 2)
        self.planner.decide.assert_awaited_once()

    async def test_craft_confirmation_does_not_mark_original_chest_goal_completed(self):
        from test_craft_confirmation import craft_observation, world
        self.chest_goal()
        self.world = world(oak_log=2, iron_ingot=3)
        async def submit(*_args, **_kwargs):
            self.world = world(oak_planks=8, iron_ingot=3)
            result = craft_observation()
            return {"execution_id": "original", **result["data"], "success": False, "error": result["error"]}
        self.skills.submit.side_effect = submit
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "craft_item", "arguments": {
            "item_name": "oak_planks", "count": 8}}, "planks"),
            response("finish_task", {"status": "completed", "summary": "箱子好了。"}, "false")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="做一个箱子"))
        self.assertNotEqual(result["reply"], "箱子好了。")
        self.assertEqual(self.runtime.progress("Steve")["task"]["status"], "partial")
        self.skills.submit.assert_awaited_once()

    async def uncertain_supply(self):
        from test_skill_confirmation import supply_observation, world
        self.world = world(iron_ingot=4, coal=1)
        self.skills.submit.side_effect = None
        raw = supply_observation()
        self.skills.submit.return_value = {**raw["data"], "success": False, "error": raw["error"], "calls": 2}
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "craft_item", "arguments": {
            "item_name": "iron_chestplate", "count": 1}}, "supply"),
            response("finish_task", {"status": "partial", "summary": "取料结果还未确认。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="制作一个铁胸甲"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["lifecycle"]["state"], "needs_inspection")
        self.assertIn("recovery_probe", checkpoint["operation_ledger"][0])
        self.client.execute.reset_mock()
        self.llm.tool_completion.reset_mock(side_effect=True)
        return checkpoint

    async def test_craft_supply_recovery_survives_restart_without_raw_events_or_repeated_withdrawal(self):
        from test_skill_confirmation import container, world
        original = await self.uncertain_supply()
        await self.memory.close()
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False), DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.runtime = self.make_runtime()
        persisted = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(persisted["operation_ledger"][0]["recovery_probe"], original["operation_ledger"][0]["recovery_probe"])
        # Checkpoint evidence must stand alone when older event bodies are compacted.
        persisted["recovery_tool_results"] = []
        self.memory.latest_task_checkpoint = AsyncMock(return_value=persisted)
        self.world = world(iron_ingot=8, coal=1)
        self.client.execute.return_value = {"success": True, "tool": "open_container", "data": container(), "error": None}
        seen = []
        async def next_response(messages, *_args, **_kwargs):
            seen.append(copy.deepcopy(messages))
            if len(seen) == 1:
                return response("execute_skill", {"skill": "craft_item", "arguments": {
                    "item_name": "iron_chestplate", "count": 1}}, "craft")
            return response("finish_task", {"status": "completed", "summary": "铁胸甲做好了。"}, "done")
        async def craft(request, **_kwargs):
            self.assertEqual(request.goal, "制作一个铁胸甲")
            self.world = world(iron_chestplate=1, coal=1)
            return {"execution_id": "finished-craft", "skill": "craft_item", "success": True, "status": "completed",
                    "data": {"item_name": "iron_chestplate"}, "verification": {"verified": True}, "steps": [], "calls": 1}
        self.skills.submit.side_effect = craft
        self.llm.tool_completion.side_effect = next_response
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "铁胸甲做好了。")
        self.assertTrue(any("Skill取料只读核验" in line for line in logs.output))
        self.assertTrue(any("恢复任务 task_id=" + original["task_id"] in line for line in logs.output))
        self.assertTrue(any("Skill取料只读核验" in str(message.get("content")) for message in seen[0]))
        self.client.execute.assert_awaited_once()
        self.assertEqual(self.client.execute.await_args.args[0], "open_container")
        self.assertEqual(self.skills.submit.await_count, 2)
        self.assertEqual(self.runtime.progress("Steve")["task"]["status"], "completed")

    async def test_craft_supply_confirmation_cannot_complete_product_goal(self):
        from test_skill_confirmation import container, world
        await self.uncertain_supply()
        self.world = world(iron_ingot=8, coal=1)
        self.client.execute.return_value = {"success": True, "tool": "open_container", "data": container(), "error": None}
        self.llm.tool_completion.side_effect = [response("finish_task", {
            "status": "completed", "summary": "铁胸甲已完成。"}, "false-finish")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertNotEqual(result["reply"], "铁胸甲已完成。")
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        entry = checkpoint["operation_ledger"][0]
        self.assertEqual(entry["status"], "failed")
        self.assertFalse(entry["evidence"]["success"])
        self.assertFalse(entry["evidence"]["skill_completed"])
        self.assertTrue(entry["evidence"]["effects_settled"])
        self.assertEqual(checkpoint["task_status"], "partial")
        self.skills.submit.assert_awaited_once()

    async def test_craft_supply_mismatch_or_failed_read_does_not_unlock_or_call_model(self):
        from test_skill_confirmation import container, world
        original = await self.uncertain_supply()
        self.memory.latest_task_checkpoint = AsyncMock(return_value=original)
        self.world = world(iron_ingot=7, coal=1)
        self.client.execute.return_value = {"success": True, "tool": "open_container", "data": container(), "error": None}
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.llm.tool_completion.assert_not_awaited()
        self.assertEqual(original["operation_ledger"][0]["status"], "unknown")
        self.world = world(iron_ingot=8, coal=1)
        self.client.execute.return_value["success"] = False
        with self.assertRaises(LLMError):
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.llm.tool_completion.assert_not_awaited()

    async def test_multiple_effect_verifiers_accumulate_without_overwriting_each_other(self):
        from app.orchestration.execution_ledger import begin_operation, settle_operation
        from test_skill_confirmation import container, world
        checkpoint = await self.uncertain_supply()
        placed = begin_operation("place", "tool", "place_block", {
            "position": {"x": 0, "y": 64, "z": 1}, "block_name": "crafting_table"})
        furnace = begin_operation("furnace", "tool", "furnace_add_input", {
            "position": {"x": 1, "y": 64, "z": 1}, "item_name": "raw_iron", "count": 3})
        furnace["pre_state"] = {"type": "furnace", "input": None}
        for entry in (placed, furnace):
            checkpoint["operation_ledger"].append(settle_operation(entry, "unknown", {
                "success": False, "data": None, "error": {"code": "TIMEOUT"}}))
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        self.world = world(iron_ingot=8, coal=1)
        async def reads(name, args, *_args, **_kwargs):
            if name == "inspect_block":
                data = {"name": "crafting_table", "position": placed["arguments"]["position"]}
            elif name == "open_container":
                data = container()
            elif name == "open_furnace":
                data = {"type": "furnace", "input": {"name": "raw_iron", "count": 3}}
            else:
                self.fail(f"Unexpected dispatch {name}")
            return {"success": True, "tool": name, "data": data, "error": None}
        self.client.execute.side_effect = reads
        self.llm.tool_completion.side_effect = [response("finish_task", {
            "status": "partial", "summary": "已核对，需要继续合成。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual([call.args[0] for call in self.client.execute.await_args_list],
                         ["inspect_block", "open_container", "open_furnace"])
        self.memory.latest_task_checkpoint = type(self.memory).latest_task_checkpoint.__get__(self.memory)
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual([entry["status"] for entry in saved["operation_ledger"]], ["failed", "completed", "completed"])
        self.assertTrue(saved["lifecycle"]["effects_settled"])

    async def test_changed_dimension_or_unready_bot_is_rejected_before_reconciliation_reads(self):
        from test_skill_confirmation import world
        checkpoint = await self.uncertain_supply()
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        for variant, code in (("dimension", "RESUME_WORLD_CHANGED"), ("dead", "RESUME_NOT_READY")):
            with self.subTest(variant=variant):
                self.world = world(iron_ingot=8, coal=1)
                if variant == "dimension":
                    self.world["player"]["dimension"] = "the_nether"
                else:
                    self.world["player"]["alive"] = False
                with self.assertRaises(LLMError) as error:
                    await self.runtime.run(MessageRequest(player="Steve", message="继续"))
                self.assertEqual(error.exception.code, code)
                self.client.execute.assert_not_awaited()
                self.llm.tool_completion.assert_not_awaited()

    async def test_verified_supply_does_not_clear_a_separate_unknown_effect(self):
        from app.orchestration.execution_ledger import begin_operation
        from test_skill_confirmation import container, world
        checkpoint = await self.uncertain_supply()
        checkpoint["operation_ledger"].append(begin_operation("separate", "tool", "mine_block", {
            "position": {"x": 1, "y": 64, "z": 1}}))
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        self.world = world(iron_ingot=8, coal=1)
        self.client.execute.return_value = {"success": True, "tool": "open_container", "data": container(), "error": None}
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.llm.tool_completion.assert_not_awaited()
        self.assertEqual(checkpoint["operation_ledger"][0]["status"], "unknown")

    async def test_running_skill_with_probe_remains_blocked_without_automatic_recovery(self):
        checkpoint = await self.uncertain_supply()
        checkpoint["lifecycle"] = {"version": 1, "state": "running", "stop_reason": None,
                                   "effects_settled": False, "resume_policy": "inspect"}
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.client.execute.assert_not_awaited()
        self.llm.tool_completion.assert_not_awaited()
