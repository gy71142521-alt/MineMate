"""Two-turn/SQLite withdrawal recovery uses cumulative authorization totals."""
import copy
import json
import unittest
from unittest.mock import AsyncMock

from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import DeterministicSummarizer, MemoryConfig, MemoryManager, SQLiteEventStore
from app.orchestration import PlanDecision
from app.orchestration.runtime import RuntimeState
from app.tool_loop import ToolCall
from app.orchestration.execution_ledger import begin_operation
from app.orchestration.withdrawal_progress import progress_value, has_withdrawal_progress
import test_task_resume
from test_task_resume import response
from test_withdrawal_progress import observation, arguments, root_entry, world as inventory_world


def world(**counts):
    result = inventory_world(**counts)
    result["player"]["position"] = {"x": 0, "y": 64, "z": 0}
    return result


class WithdrawalResumeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_task_resume.TaskResumeTests.asyncSetUp
    make_runtime = test_task_resume.TaskResumeTests.make_runtime

    async def partial_withdrawal(self):
        self.world = world(iron_ingot=1, coal=1)
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={
            "kind": "action", "required_skill": "withdraw_items"})
        raw = observation()
        async def submit(*_args, **_kwargs):
            self.world = world(iron_ingot=3, coal=1)
            return {**raw["data"], "success": False, "error": raw["error"], "calls": 2}
        self.skills.submit.side_effect = submit
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "withdraw_items", "arguments": arguments()}, "take"),
            response("finish_task", {"status": "partial", "reason": "waiting_player", "summary": "取到2个，还缺3个，补到仓库后再继续。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="从仓库取5个铁锭，留在你背包里"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["lifecycle"]["resume_policy"], "continue")
        self.assertEqual(progress_value(checkpoint["operation_ledger"][0]).targets[0].taken, 2)
        self.client.execute.reset_mock()
        self.llm.tool_completion.reset_mock(side_effect=True)
        return checkpoint

    def take_remainder(self, *, amount=3, complete=True):
        async def submit(request, **_kwargs):
            self.assertEqual(request.goal, "从仓库取5个铁锭，留在你背包里")
            self.assertEqual(request.arguments["items"], [{"item_name": "iron_ingot", "count": amount}])
            raw = observation(requested=amount, moved=amount, initial=3, complete=complete)
            for step in raw["data"]["steps"]:
                step["request_id"] = "next_" + step["request_id"]
            self.world = world(iron_ingot=3 + amount, coal=1)
            return {**raw["data"], "execution_id": "next-withdraw", "success": complete, "error": raw["error"], "calls": 2}
        self.skills.submit.side_effect = submit

    async def test_restart_then_original_total_is_normalized_to_remaining_quantity(self):
        original = await self.partial_withdrawal()
        await self.memory.close()
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False), DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.runtime = self.make_runtime()
        self.take_remainder()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "withdraw_items", "arguments": arguments()}, "remaining"),
            response("finish_task", {"status": "completed", "summary": "一共取好了5个，放在背包里。"}, "done")]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "一共取好了5个，放在背包里。")
        self.assertEqual(self.world["inventory"][0]["count"], 6)
        self.assertTrue(any("出库续做" in line and '"count": 3' in line for line in logs.output))
        self.assertTrue(any("恢复任务 task_id=" + original["task_id"] in line for line in logs.output))
        self.skills.submit.assert_awaited()
        self.assertEqual(self.skills.submit.await_count, 2)
        self.client.execute.assert_not_awaited()

    async def test_requesting_a_small_batch_cannot_complete_original_total_early(self):
        await self.partial_withdrawal()
        self.take_remainder(amount=1)
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "withdraw_items", "arguments": arguments(1)}, "one"),
            response("finish_task", {"status": "completed", "summary": "五个都取好了。"}, "false-finish")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertIn("原出库目标还有尚未取足", result["reply"])
        saved = await self.memory.latest_task_checkpoint("Steve")
        target = progress_value(saved["operation_ledger"][0]).targets[0]
        self.assertEqual((target.requested, target.taken), (5, 3))

    async def test_already_remaining_count_is_not_subtracted_a_second_time(self):
        await self.partial_withdrawal()
        self.take_remainder()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "withdraw_items", "arguments": arguments(3)}, "remaining"),
            response("finish_task", {"status": "completed", "summary": "取好了。"}, "done")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(self.skills.submit.await_args.args[0].arguments["items"][0]["count"], 3)

    async def test_lost_or_unrelated_inventory_change_blocks_before_any_new_skill(self):
        checkpoint = await self.partial_withdrawal()
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        for counts in ({"iron_ingot": 2, "coal": 1}, {"iron_ingot": 4, "coal": 1}, {"iron_ingot": 3, "coal": 2}):
            self.world = world(**counts)
            with self.assertRaises(LLMError) as error:
                await self.runtime.run(MessageRequest(player="Steve", message="继续"))
            self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.assertEqual(self.skills.submit.await_count, 1)
        self.llm.tool_completion.assert_not_awaited()

    async def test_alias_resolves_through_node_and_cannot_expand_count(self):
        await self.partial_withdrawal()
        self.client.execute.return_value = {"success": True, "tool": "resolve_resource", "error": None,
            "data": {"candidates": [{"kind": "item", "name": "iron_ingot"}], "ambiguous": False}}
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "withdraw_items", "arguments": arguments(6, "铁锭")}, "expand"),
            response("finish_task", {"status": "partial", "summary": "仍需核对原授权。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(self.skills.submit.await_count, 1)
        self.client.execute.assert_awaited_once()
        self.assertEqual(self.client.execute.await_args.args[0], "resolve_resource")
        tool_messages = [message["content"] for message in self.llm.tool_completion.await_args.args[0]
                         if message.get("role") == "tool"]
        self.assertTrue(any("WITHDRAW_COUNT_EXCEEDS_REMAINING" in item for item in tool_messages))

    async def test_direct_transfer_cannot_bypass_remaining_quantity_check(self):
        state = RuntimeState(operation_ledger=[root_entry()])
        result = await self.runtime._execute_one(MessageRequest(player="Steve", message="继续"), state,
            "transfer_item", {"direction": "withdraw", "item_name": "iron_ingot", "count": 5}, "direct", 1)
        self.assertEqual(result["error"]["code"], "WITHDRAW_USE_SKILL")
        self.client.execute.assert_not_awaited()

    async def test_separate_unknown_operation_still_blocks_with_valid_withdrawal_progress(self):
        checkpoint = await self.partial_withdrawal()
        checkpoint["operation_ledger"].append(begin_operation("unknown", "tool", "drop_item", {}))
        checkpoint["lifecycle"] = {"version": 1, "state": "needs_inspection", "stop_reason": "unknown_result",
                                   "resume_policy": "inspect", "effects_settled": False}
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        with self.assertRaises(LLMError):
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(self.skills.submit.await_count, 1)
        self.llm.tool_completion.assert_not_awaited()

    async def test_explicit_user_goal_replacement_retires_contract_but_plain_replan_does_not(self):
        for steered in (False, True):
            with self.subTest(steered=steered):
                state = RuntimeState(operation_ledger=[root_entry()], steered=steered)
                args = {"goal": "查询状态", "steps": [{"title": "读取状态", "success_criteria": "取得当前状态"}]}
                if steered:
                    args["outcome"] = {"kind": "query"}
                call = ToolCall.model_validate(response("update_plan", args, "update")["tool_calls"][0])
                await self.runtime._update_plan(MessageRequest(player="Steve", message="改为查询状态"),
                                                state, [], None, call, args)
                self.assertEqual(has_withdrawal_progress(state.operation_ledger[0]), not steered)
                self.assertEqual(progress_value(state.operation_ledger[0]).targets[0].taken, 2)

    async def test_inflight_or_unknown_effect_cannot_dispatch_another_remaining_batch(self):
        state = RuntimeState(operation_ledger=[root_entry(), begin_operation("inflight", "skill", "withdraw_items", arguments(3))])
        from app.orchestration.withdrawal_progress import ProgressError
        with self.assertRaises(ProgressError):
            await self.runtime._withdrawal_admission(MessageRequest(player="Steve", message="继续"), state, arguments())
        self.client.execute.assert_not_awaited()
        self.skills.submit.assert_not_awaited()

    async def test_empty_retry_keeps_progress_for_another_explicit_continuation(self):
        await self.partial_withdrawal()
        raw = observation(requested=3, moved=0, initial=3)
        self.skills.submit.side_effect = None
        self.skills.submit.return_value = {**raw["data"], "execution_id": "empty", "success": False, "error": raw["error"], "calls": 1}
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "withdraw_items", "arguments": arguments()}, "empty"),
            response("finish_task", {"status": "partial", "summary": "仓库还没补齐。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertTrue(saved["lifecycle"]["effects_settled"])
        self.assertEqual(progress_value(saved["operation_ledger"][0]).targets[0].taken, 2)
        self.take_remainder()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "withdraw_items", "arguments": arguments()}, "take-rest"),
            response("finish_task", {"status": "completed", "summary": "这次取齐了。"}, "done")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(self.world["inventory"][0]["count"], 6)
        self.assertEqual(self.skills.submit.await_count, 3)

    async def test_missing_transfer_evidence_blocks_resume_instead_of_forgetting_partial_effect(self):
        self.world = world(iron_ingot=3, coal=1)
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action", "required_skill": "withdraw_items"})
        raw = observation()
        del raw["data"]["steps"][-1]["result"]["data"]["containerBefore"]
        self.skills.submit.side_effect = None
        self.skills.submit.return_value = {**raw["data"], "success": False, "error": raw["error"], "calls": 2}
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "withdraw_items", "arguments": arguments()}, "partial"),
            response("finish_task", {"status": "partial", "summary": "还要核对已取数量。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="从仓库取5个铁锭"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["state"], "needs_inspection")
        self.llm.tool_completion.reset_mock(side_effect=True)
        with self.assertRaises(LLMError):
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.skills.submit.assert_awaited_once()
        self.llm.tool_completion.assert_not_awaited()

    async def test_completed_total_can_be_reverified_without_running_withdrawal_again(self):
        await self.partial_withdrawal()
        self.take_remainder()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "withdraw_items", "arguments": arguments()}, "rest"),
            response("finish_task", {"status": "partial", "summary": "已取齐，等你靠近。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(progress_value(checkpoint["operation_ledger"][0]).targets[0].taken, 5)
        self.runtime = self.make_runtime()
        self.llm.tool_completion.side_effect = [response("finish_task", {
            "status": "completed", "summary": "5个已经取齐，仍在我的背包里。"}, "done")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "5个已经取齐，仍在我的背包里。")
        self.assertEqual(self.skills.submit.await_count, 2)
