"""Runtime inventory deposits continue only the remaining explicit authorization."""
import copy
import json
import unittest
from unittest.mock import AsyncMock

from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import DeterministicSummarizer, MemoryConfig, MemoryManager, SQLiteEventStore
from app.orchestration import PlanDecision
from app.orchestration.runtime import RuntimeState
from app.orchestration.execution_ledger import begin_operation
from app.orchestration import deposit_progress
from app.orchestration.withdrawal_progress import ProgressError
from app.tool_loop import ToolCall
import test_task_resume
from test_task_resume import response
from test_deposit_progress import arguments, observation, root_entry, world


class DepositResumeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_task_resume.TaskResumeTests.asyncSetUp
    make_runtime = test_task_resume.TaskResumeTests.make_runtime

    async def partial_deposit(self):
        self.world = world(iron_ingot=7, coal=1)
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action", "required_skill": "deposit_items"})
        raw = observation()
        async def submit(*_args, **_kwargs):
            self.world = world(iron_ingot=5, coal=1)
            return {**raw["data"], "success": False, "error": raw["error"], "calls": 3}
        self.skills.submit.side_effect = submit
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": arguments()}, "deposit"),
            response("finish_task", {"status": "partial", "reason": "waiting_player", "summary": "存了2个，腾出空间后再继续存3个。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="把背包里的5个铁锭分类入库，剩下2个铁锭和煤不要动"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["lifecycle"]["resume_policy"], "continue")
        self.assertEqual(deposit_progress.progress_value(checkpoint["operation_ledger"][0]).targets[0].deposited, 2)
        self.llm.tool_completion.reset_mock(side_effect=True)
        self.client.execute.reset_mock()
        return checkpoint

    def store_remaining(self, *, requested=3, moved=3, complete=True):
        async def submit(request, **_kwargs):
            self.assertEqual(request.goal, "把背包里的5个铁锭分类入库，剩下2个铁锭和煤不要动")
            self.assertEqual(request.arguments["mode"], "inventory")
            self.assertEqual(request.arguments["items"], [{"item_name": "iron_ingot", "count": requested}])
            raw = observation(requested=requested, moved=moved, initial=5, complete=complete)
            for step in raw["data"]["steps"]:
                step["request_id"] = "next-" + step["request_id"]
            self.world = world(iron_ingot=5 - moved, coal=1)
            return {**raw["data"], "execution_id": "next-deposit", "success": complete, "error": raw["error"], "calls": 3}
        self.skills.submit.side_effect = submit

    async def test_restart_then_original_total_deposits_only_remainder_and_preserves_inventory_reserve(self):
        original = await self.partial_deposit()
        await self.memory.close()
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False), DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.runtime = self.make_runtime()
        self.store_remaining()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": arguments()}, "rest"),
            response("finish_task", {"status": "completed", "summary": "5个铁锭都存好了，其余留着。"}, "done")]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "5个铁锭都存好了，其余留着。")
        self.assertEqual(self.world["inventory"], world(iron_ingot=2, coal=1)["inventory"])
        self.assertTrue(any("恢复任务 task_id=" + original["task_id"] in line for line in logs.output))
        self.assertTrue(any("入库续做" in line and '"count": 3' in line for line in logs.output))
        self.assertEqual(self.skills.submit.await_count, 2)
        self.client.execute.assert_not_awaited()

    async def test_already_remaining_amount_is_not_reduced_again(self):
        await self.partial_deposit()
        self.store_remaining()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": arguments(3)}, "remaining"),
            response("finish_task", {"status": "completed", "summary": "存好了。"}, "done")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(self.skills.submit.await_args.args[0].arguments["items"][0]["count"], 3)

    async def test_small_batch_cannot_satisfy_original_total(self):
        await self.partial_deposit()
        self.store_remaining(requested=1, moved=1)
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": arguments(1)}, "small"),
            response("finish_task", {"status": "completed", "summary": "5个全存好了。"}, "false")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertIn("原入库目标还有尚未存完", result["reply"])
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(deposit_progress.progress_value(saved["operation_ledger"][0]).targets[0].deposited, 3)

    async def test_alias_count_expansion_and_mode_switches_do_not_dispatch_new_skill(self):
        await self.partial_deposit()
        self.client.execute.return_value = {"success": True, "tool": "resolve_resource", "error": None,
            "data": {"candidates": [{"kind": "item", "name": "iron_ingot"}], "ambiguous": False}}
        self.llm.tool_completion.side_effect = [
            response("execute_skill", {"skill": "deposit_items", "arguments": arguments(6, "铁锭")}, "expand"),
            response("execute_skill", {"skill": "deposit_items", "arguments": {"mode": "receive"}}, "receive"),
            response("execute_skill", {"skill": "deposit_items", "arguments": {"mode": "container", "source_selection": "new"}}, "source"),
            response("finish_task", {"status": "partial", "summary": "原入库还剩3个。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.skills.submit.assert_awaited_once()
        self.client.execute.assert_awaited_once()
        tool_results = [m["content"] for m in self.llm.tool_completion.await_args.args[0] if m.get("role") == "tool"]
        self.assertTrue(any("DEPOSIT_COUNT_EXCEEDS_REMAINING" in result for result in tool_results))
        self.assertTrue(any("DEPOSIT_MODE_CHANGED" in result for result in tool_results))

    async def test_inventory_changes_unknown_side_effect_and_direct_deposit_are_blocked(self):
        checkpoint = await self.partial_deposit()
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        for counts in ({"iron_ingot": 4, "coal": 1}, {"iron_ingot": 6, "coal": 1}, {"iron_ingot": 5, "coal": 2}):
            self.world = world(**counts)
            with self.assertRaises(LLMError) as error:
                await self.runtime.run(MessageRequest(player="Steve", message="继续"))
            self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.skills.submit.assert_awaited_once()
        self.llm.tool_completion.assert_not_awaited()
        state = RuntimeState(operation_ledger=[root_entry()])
        result = await self.runtime._execute_one(MessageRequest(player="Steve", message="继续"), state,
            "transfer_item", {"direction": "deposit", "item_name": "iron_ingot", "count": 5}, "direct", 1)
        self.assertEqual(result["error"]["code"], "DEPOSIT_USE_SKILL")
        state.operation_ledger.append(begin_operation("unknown", "tool", "drop_item", {}))
        with self.assertRaises(ProgressError):
            await self.runtime._deposit_admission(MessageRequest(player="Steve", message="继续"), state, arguments())

    async def test_missing_evidence_or_unsupported_partial_mode_stays_behind_inspection_barrier(self):
        for mode in ("inventory", "receive", "container"):
            with self.subTest(mode=mode):
                raw = observation()
                args = arguments()
                if mode == "inventory":
                    raw["data"]["steps"].pop()
                else:
                    args["mode"] = mode
                    raw["data"]["data"]["mode"] = mode
                    if mode == "container":
                        args["source_selection"] = "new"
                        raw["data"]["data"]["source_id"] = "source"
                self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action", "required_skill": "deposit_items"})
                self.world = world(iron_ingot=5, coal=1)
                self.skills.submit.side_effect = None
                self.skills.submit.return_value = {**raw["data"], "success": False, "error": raw["error"], "calls": 3}
                self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": args}, "partial-" + mode),
                    response("finish_task", {"status": "partial", "summary": "需要核对现场。"}, "wait-" + mode)]
                await self.runtime.run(MessageRequest(player="Steve", message="把物品分类入库"))
                checkpoint = await self.memory.latest_task_checkpoint("Steve")
                self.assertEqual(checkpoint["lifecycle"]["state"], "needs_inspection")
                self.llm.tool_completion.reset_mock(side_effect=True)
                with self.assertRaises(LLMError):
                    await self.runtime.run(MessageRequest(player="Steve", message="继续"))
                self.llm.tool_completion.assert_not_awaited()

    async def test_still_full_keeps_progress_for_another_explicit_continuation(self):
        await self.partial_deposit()
        self.store_remaining(moved=0, complete=False)
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": arguments()}, "full"),
            response("finish_task", {"status": "partial", "summary": "还是没有空间。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(deposit_progress.progress_value(saved["operation_ledger"][0]).targets[0].deposited, 2)
        self.store_remaining()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": arguments()}, "rest"),
            response("finish_task", {"status": "completed", "summary": "全部存好。"}, "done")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "全部存好。")
        self.assertEqual(self.skills.submit.await_count, 3)

    async def test_finished_contract_can_be_reverified_but_not_deposited_again(self):
        await self.partial_deposit()
        self.store_remaining()
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": arguments()}, "rest"),
            response("finish_task", {"status": "partial", "summary": "已存完，稍后确认。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.runtime = self.make_runtime()
        self.llm.tool_completion.side_effect = [response("finish_task", {"status": "completed", "summary": "5个已存好，保留2个铁锭和煤。"}, "done")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "5个已存好，保留2个铁锭和煤。")
        self.assertEqual(self.skills.submit.await_count, 2)
        state = RuntimeState(operation_ledger=[root_entry()])
        state.operation_ledger[0]["deposit_progress"]["targets"][0]["deposited"] = 5
        state.operation_ledger[0]["deposit_progress"]["evidence"][0].update(count=5, after=65)
        self.world = world(iron_ingot=2, coal=1)
        with self.assertRaises(ProgressError) as error:
            await self.runtime._deposit_admission(MessageRequest(player="Steve", message="继续"), state, arguments())
        self.assertEqual(error.exception.code, "DEPOSIT_ALREADY_STORED")

    async def test_explicit_user_target_replacement_retires_contract_plain_replan_preserves_it(self):
        for steered in (False, True):
            state = RuntimeState(operation_ledger=[root_entry()], steered=steered)
            args = {"goal": "查询状态", "steps": [{"title": "查询状态", "success_criteria": "获得当前状态"}]}
            if steered:
                args["outcome"] = {"kind": "query"}
            call = ToolCall.model_validate(response("update_plan", args, "update")["tool_calls"][0])
            await self.runtime._update_plan(MessageRequest(player="Steve", message="改为查询状态"), state, [], None, call, args)
            self.assertEqual(deposit_progress.has_deposit_progress(state.operation_ledger[0]), not steered)

    async def test_final_inventory_is_checked_after_last_batch(self):
        await self.partial_deposit()
        self.store_remaining()
        seen = 0
        async def llm(*_args, **_kwargs):
            nonlocal seen
            seen += 1
            if seen == 1:
                return response("execute_skill", {"skill": "deposit_items", "arguments": arguments()}, "rest")
            self.world = world(iron_ingot=1, coal=1)
            return response("finish_task", {"status": "completed", "summary": "全存好了，原库存也保留。"}, "false")
        self.llm.tool_completion.side_effect = llm
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertIn("原入库累计结果与当前背包无法核对", result["reply"])

    async def test_transfer_limit_after_confirmed_deposit_does_not_authorize_full_replay(self):
        self.world = world(iron_ingot=5, coal=1)
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action", "required_skill": "deposit_items"})
        raw = observation()
        raw["error"]["code"] = "TRANSFER_LIMIT"
        self.skills.submit.side_effect = None
        self.skills.submit.return_value = {**raw["data"], "success": False, "error": raw["error"], "calls": 3}
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": arguments()}, "limited"),
            response("finish_task", {"status": "partial", "summary": "已存一部分，需要核对后续。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="将5个铁锭分类入库"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["state"], "needs_inspection")
        self.llm.tool_completion.reset_mock(side_effect=True)
        with self.assertRaises(LLMError):
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.skills.submit.assert_awaited_once()
        self.llm.tool_completion.assert_not_awaited()
