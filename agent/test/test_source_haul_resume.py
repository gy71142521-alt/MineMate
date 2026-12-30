"""Persistent Runtime hauling recovery pins source identity and private cargo state."""
import copy
import json
import unittest
from unittest.mock import AsyncMock

from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import DeterministicSummarizer, MemoryConfig, MemoryManager, SQLiteEventStore
from app.orchestration import PlanDecision
from app.orchestration import source_haul_progress as haul
from app.orchestration.execution_ledger import begin_operation
from app.orchestration.runtime import RuntimeState
from app.orchestration.withdrawal_progress import ProgressError
from app.tool_loop import ToolCall
import test_task_resume
from test_task_resume import response
from test_source_haul_progress import ARGS, SOURCE, DESTINATION, SOURCE_ID, observation, root_entry, world


GOAL = "把新放箱子里的东西分类入库，原有铁锭和煤留着"


class SourceHaulResumeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_task_resume.TaskResumeTests.asyncSetUp
    make_runtime = test_task_resume.TaskResumeTests.make_runtime

    async def partial_haul(self):
        self.world = world(iron_ingot=1, coal=1)
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action", "required_skill": "deposit_items"})
        raw = observation()
        async def submit(*_args, **_kwargs):
            self.world = world(iron_ingot=3, coal=1)
            return {**raw["data"], "success": False, "error": raw["error"], "calls": 5}
        self.skills.submit.side_effect = submit
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": ARGS}, "haul"),
            response("finish_task", {"status": "partial", "reason": "waiting_player", "summary": "存好2个，手中2个，源箱还剩1个。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message=GOAL))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["resume_policy"], "continue")
        self.assertEqual(haul.summary(haul.progress_value(saved["operation_ledger"][0]))[0]["held"], 2)
        self.llm.tool_completion.reset_mock(side_effect=True)
        self.client.execute.reset_mock()
        return saved

    def complete_haul(self, *, empty=False):
        async def submit(request, **options):
            self.assertEqual(request.goal, GOAL)
            self.assertEqual(request.arguments["source_position"], SOURCE)
            self.assertIsNone(request.arguments["source_selection"])
            self.assertEqual(request.arguments["items"], [{"item_name": "iron_ingot", "count": 5}])
            context = options["continuation"]
            self.assertEqual(context["source_id"], SOURCE_ID)
            self.assertEqual(context["targets"][0]["acquired"], 4)
            self.assertEqual(context["targets"][0]["deposited"], 2)
            raw = observation(resumed=True, empty=empty, complete=not empty)
            self.world = world(iron_ingot=3 if empty else 1, coal=1)
            return {**raw["data"], "execution_id": "next-haul", "success": not empty, "error": raw["error"], "calls": len(raw["data"]["steps"])}
        self.skills.submit.side_effect = submit

    async def test_sqlite_restart_continues_original_source_and_cargo_without_new_source_scan(self):
        original = await self.partial_haul()
        await self.memory.close()
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False), DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.runtime = self.make_runtime()
        self.complete_haul()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": ARGS}, "rest"),
            response("finish_task", {"status": "completed", "summary": "源箱的5个铁锭全部搬完，原库存留着。"}, "done")]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "源箱的5个铁锭全部搬完，原库存留着。")
        self.assertTrue(any("恢复任务 task_id=" + original["task_id"] in line for line in logs.output))
        self.assertTrue(any("源箱搬运续做" in line and SOURCE_ID in line for line in logs.output))
        self.assertEqual(self.skills.submit.await_count, 2)
        self.assertEqual(self.world["inventory"], world(iron_ingot=1, coal=1)["inventory"])
        self.client.execute.assert_not_awaited()

    async def test_held_items_alone_cannot_satisfy_original_warehouse_goal(self):
        await self.partial_haul()
        self.llm.tool_completion.side_effect = [response("finish_task", {
            "status": "completed", "summary": "箱子都搬完了。"}, "false-finish")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertIn("原源箱搬运尚未完成", result["reply"])
        self.skills.submit.assert_awaited_once()

    async def test_mode_source_and_quantity_changes_cannot_start_new_transfer(self):
        await self.partial_haul()
        self.llm.tool_completion.side_effect = [
            response("execute_skill", {"skill": "deposit_items", "arguments": {"mode": "container", "source_position": DESTINATION}}, "other-source"),
            response("execute_skill", {"skill": "deposit_items", "arguments": {"mode": "inventory", "items": [{"item_name": "iron_ingot", "count": 3}]}}, "mode"),
            response("execute_skill", {"skill": "withdraw_items", "arguments": {"items": [{"item_name": "iron_ingot", "count": 5}]}}, "bypass"),
            response("finish_task", {"status": "partial", "summary": "原搬运还未完成。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.skills.submit.assert_awaited_once()
        self.client.execute.assert_not_awaited()
        results = [message["content"] for message in self.llm.tool_completion.await_args.args[0] if message.get("role") == "tool"]
        self.assertTrue(any("HAUL_SOURCE_CHANGED" in item for item in results))
        self.assertTrue(any("HAUL_MODE_CHANGED" in item for item in results))
        self.assertTrue(any("HAUL_USE_SKILL" in item for item in results))

    async def test_missing_cargo_or_unrelated_inventory_change_blocks_before_model(self):
        saved = await self.partial_haul()
        self.memory.latest_task_checkpoint = AsyncMock(return_value=saved)
        for counts in ({"iron_ingot": 2, "coal": 1}, {"iron_ingot": 4, "coal": 1}, {"iron_ingot": 3, "coal": 2}):
            self.world = world(**counts)
            with self.assertRaises(LLMError) as error:
                await self.runtime.run(MessageRequest(player="Steve", message="继续"))
            self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.skills.submit.assert_awaited_once()
        self.llm.tool_completion.assert_not_awaited()

    async def test_still_full_retry_preserves_cargo_then_next_continue_finishes(self):
        await self.partial_haul()
        self.complete_haul(empty=True)
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": ARGS}, "full"),
            response("finish_task", {"status": "partial", "summary": "仍然没有空间。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertTrue(saved["lifecycle"]["effects_settled"])
        self.assertEqual(haul.progress_value(saved["operation_ledger"][0]).targets[0].acquired, 4)
        self.complete_haul()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": ARGS}, "done-haul"),
            response("finish_task", {"status": "completed", "summary": "全部搬好了。"}, "done")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "全部搬好了。")
        self.assertEqual(self.skills.submit.await_count, 3)

    async def test_direct_transfer_unknown_and_running_markers_cannot_bypass_cargo_accounting(self):
        state = RuntimeState(operation_ledger=[root_entry()])
        result = await self.runtime._execute_one(MessageRequest(player="Steve", message="继续"), state,
            "transfer_item", {"direction": "withdraw", "item_name": "iron_ingot", "count": 5}, "direct", 1)
        self.assertEqual(result["error"]["code"], "HAUL_USE_SKILL")
        state.operation_ledger.append(begin_operation("inflight", "skill", "deposit_items", ARGS))
        with self.assertRaises(ProgressError):
            await self.runtime._source_haul_admission(MessageRequest(player="Steve", message="继续"), state, ARGS)
        self.client.execute.assert_not_awaited()

    async def test_completed_haul_rechecks_original_inventory_but_does_not_transfer_again(self):
        await self.partial_haul()
        self.complete_haul()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": ARGS}, "finish-haul"),
            response("finish_task", {"status": "partial", "summary": "搬好了，稍后确认。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.runtime = self.make_runtime()
        self.llm.tool_completion.side_effect = [response("finish_task", {"status": "completed", "summary": "5个已搬好，原背包物品没动。"}, "done")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "5个已搬好，原背包物品没动。")
        self.assertEqual(self.skills.submit.await_count, 2)

    async def test_unconfirmed_source_receipt_stays_unknown_and_old_progress_is_not_cleared(self):
        await self.partial_haul()
        raw = observation(resumed=True)
        raw["data"]["status"] = "uncertain"
        raw["error"]["code"] = "UNCONFIRMED_REQUEST"
        self.skills.submit.side_effect = None
        self.skills.submit.return_value = {**raw["data"], "success": False, "error": raw["error"], "calls": 3}
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": ARGS}, "unknown"),
            response("finish_task", {"status": "partial", "summary": "需要检查现场。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["state"], "needs_inspection")
        self.assertEqual(haul.progress_value(saved["operation_ledger"][0]).targets[0].deposited, 2)

    async def test_explicit_goal_replacement_retires_hauling_plain_replan_preserves_it(self):
        for steered in (False, True):
            state = RuntimeState(operation_ledger=[root_entry()], steered=steered)
            args = {"goal": "查询状态", "steps": [{"title": "查询状态", "success_criteria": "获得状态"}]}
            if steered:
                args["outcome"] = {"kind": "query"}
            call = ToolCall.model_validate(response("update_plan", args, "update")["tool_calls"][0])
            await self.runtime._update_plan(MessageRequest(player="Steve", message="改为查询状态"), state, [], None, call, args)
            self.assertEqual(haul.has_progress(state.operation_ledger[0]), not steered)

    async def test_changed_source_detected_inside_skill_does_not_become_permission_to_restart(self):
        await self.partial_haul()
        self.skills.submit.side_effect = None
        self.skills.submit.return_value = {"execution_id": "source-changed", "skill": "deposit_items", "success": False,
            "status": "failed", "verification": None, "error": {"code": "HAUL_SOURCE_CHANGED"}, "data": {}, "steps": [], "calls": 2}
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": ARGS}, "changed"),
            response("finish_task", {"status": "partial", "summary": "源箱已变，请核对。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["state"], "needs_inspection")
        self.llm.tool_completion.reset_mock(side_effect=True)
        with self.assertRaises(LLMError):
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(self.skills.submit.await_count, 2)
        self.llm.tool_completion.assert_not_awaited()

    async def test_dimensions_are_checked_before_restarting_source_haul(self):
        await self.partial_haul()
        self.world["player"]["dimension"] = "the_nether"
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_WORLD_CHANGED")
        self.skills.submit.assert_awaited_once()
        self.llm.tool_completion.assert_not_awaited()
