"""Runtime recovers a closed reception, without asking the player for it twice."""
import json
import unittest

from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import DeterministicSummarizer, MemoryConfig, MemoryManager, SQLiteEventStore
from app.orchestration import PlanDecision, deposit_progress
from app.orchestration.execution_ledger import begin_operation
from app.orchestration.runtime import RuntimeState
from app.orchestration.withdrawal_progress import ProgressError
from app.tool_loop import ToolCall
import test_task_resume
import test_deposit_progress as deposit
import test_receive_progress as reception

response = test_task_resume.response


class ReceiveResumeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_task_resume.TaskResumeTests.asyncSetUp
    make_runtime = test_task_resume.TaskResumeTests.make_runtime

    async def partial(self, *, moved=2, received=5, explicit=False):
        self.world = deposit.world(iron_ingot=2, coal=1)
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action", "required_skill": "deposit_items"})
        raw = reception.observation(moved=moved, received=received, explicit=explicit)

        async def submit(*_args, **_kwargs):
            self.world = deposit.world(iron_ingot=2 + received - moved, coal=1)
            return {**raw["data"], "success": False, "error": raw["error"], "calls": 4}

        self.skills.submit.side_effect = submit
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": reception.arguments(explicit=explicit)}, "receive"),
            response("finish_task", {"status": "partial", "reason": "waiting_player", "summary": "收到这批货物了，仓库放不下，腾空间后继续。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="接收我丢给你的铁锭分类入库，原有物品留着；箱满等我"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["resume_policy"], "continue")
        self.assertIsNotNone(deposit_progress.progress_value(saved["operation_ledger"][0]).reception)
        self.llm.tool_completion.reset_mock(side_effect=True)
        self.client.execute.reset_mock()
        return saved

    def remaining(self, *, amount=3, moved=3, complete=True):
        async def submit(request, **kwargs):
            self.assertEqual(request.arguments["mode"], "inventory")
            self.assertEqual(request.arguments["items"], [{"item_name": "iron_ingot", "count": amount}])
            self.assertNotIn("continuation", request.arguments)
            self.assertNotIn("continuation", kwargs)
            initial = sum(i["count"] for i in self.world["inventory"] if i["name"] == "iron_ingot")
            raw = deposit.observation(requested=amount, initial=initial, moved=moved, complete=complete)
            for step in raw["data"]["steps"]:
                step["request_id"] = "next-" + step["request_id"]
            self.world = deposit.world(iron_ingot=initial - moved, coal=1)
            return {**raw["data"], "execution_id": "next-batch", "success": complete, "error": raw["error"], "calls": 3}
        self.skills.submit.side_effect = submit

    def choose_then_finish(self, args, *, completed=True):
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "deposit_items", "arguments": args}, "resume"),
            response("finish_task", {"status": "completed" if completed else "partial", "summary": "这批全部存好了。" if completed else "仍有剩余。"}, "done")]

    async def test_sqlite_restart_and_repeated_receive_choice_store_only_remaining_inventory(self):
        saved = await self.partial()
        await self.memory.close()
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False), DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.runtime = self.make_runtime()
        self.remaining()
        self.choose_then_finish({"mode": "receive"})
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "这批全部存好了。")
        self.assertTrue(any("恢复任务 task_id=" + saved["task_id"] in line for line in logs.output))
        self.assertTrue(any("接收入库接收已结束" in line for line in logs.output))
        self.assertTrue(any("接收入库续做" in line for line in logs.output))
        self.assertEqual(self.world["inventory"], deposit.world(iron_ingot=2, coal=1)["inventory"])
        self.planner.decide.assert_awaited_once()
        self.skills.submit.assert_awaited()
        self.assertEqual(self.skills.submit.await_count, 2)
        self.client.execute.assert_not_awaited()

    async def test_inventory_choice_and_remaining_quantity_are_not_subtracted_twice(self):
        await self.partial()
        self.remaining()
        self.choose_then_finish(deposit.arguments(3))
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(self.skills.submit.await_count, 2)

    async def test_zero_deposited_closed_reception_can_continue_without_another_window(self):
        await self.partial(moved=0)
        self.remaining(amount=5, moved=5)
        self.choose_then_finish({"mode": "receive"})
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(self.skills.submit.await_count, 2)

    async def test_surplus_received_outside_explicit_count_stays_protected(self):
        await self.partial(received=7, explicit=True)
        self.remaining()
        self.choose_then_finish(reception.arguments(explicit=True))
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(self.world["inventory"], deposit.world(iron_ingot=4, coal=1)["inventory"])

    async def test_aliases_resolve_through_node_and_cannot_expand_quantity(self):
        await self.partial()
        self.client.execute.return_value = {"success": True, "error": None,
            "data": {"ambiguous": False, "candidates": [{"name": "iron_ingot", "kind": "item"}]}}
        self.choose_then_finish({"mode": "receive", "items": [{"item_name": "铁锭", "count": 6}]}, completed=False)
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.skills.submit.assert_awaited_once()
        self.client.execute.assert_awaited_once()
        results = [json.loads(m["content"]) for m in self.llm.tool_completion.await_args.args[0] if m.get("role") == "tool"]
        self.assertTrue(any((r.get("error") or {}).get("code") == "DEPOSIT_COUNT_EXCEEDS_REMAINING" for r in results))

    async def test_changed_inventory_or_dimension_blocks_before_model_and_skill(self):
        saved = await self.partial()
        for counts in ({"iron_ingot": 4, "coal": 1}, {"iron_ingot": 6, "coal": 1}, {"iron_ingot": 5, "coal": 2}):
            self.world = deposit.world(**counts)
            with self.assertRaises(LLMError):
                await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.world = deposit.world(iron_ingot=5, coal=1)
        self.world["player"]["dimension"] = "the_nether"
        with self.assertRaises(LLMError):
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.skills.submit.assert_awaited_once()
        self.llm.tool_completion.assert_not_awaited()

    async def test_still_full_keeps_batch_then_next_continue_finishes(self):
        await self.partial()
        self.remaining(moved=0, complete=False)
        self.choose_then_finish({"mode": "receive"}, completed=False)
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(deposit_progress.progress_value(saved["operation_ledger"][0]).targets[0].deposited, 2)
        self.remaining()
        self.choose_then_finish({"mode": "receive"})
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "这批全部存好了。")
        self.assertEqual(self.skills.submit.await_count, 3)

    async def test_small_batch_cannot_falsely_complete_original_received_batch(self):
        await self.partial()
        self.remaining(amount=1, moved=1)
        self.choose_then_finish(deposit.arguments(1))
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertIn("原入库目标还有尚未存完", result["reply"])

    async def test_direct_transfer_source_switch_and_unknown_operation_cannot_bypass_contract(self):
        state = RuntimeState(operation_ledger=[reception.root_entry()])
        result = await self.runtime._execute_one(MessageRequest(player="Steve", message="继续"), state,
            "transfer_item", {"direction": "deposit", "item_name": "iron_ingot", "count": 5}, "direct", 1)
        self.assertEqual(result["error"]["code"], "DEPOSIT_USE_SKILL")
        with self.assertRaises(ProgressError):
            await self.runtime._deposit_admission(MessageRequest(player="Steve", message="继续"), state,
                                                 {"mode": "container", "source_selection": "new"})
        state.operation_ledger.append(begin_operation("unknown", "tool", "drop_item", {}))
        with self.assertRaises(ProgressError):
            await self.runtime._deposit_admission(MessageRequest(player="Steve", message="继续"), state, {"mode": "receive"})
        self.skills.submit.assert_not_awaited()

    async def test_missing_window_end_snapshot_keeps_inspection_barrier(self):
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action", "required_skill": "deposit_items"})
        raw = reception.observation()
        raw["data"]["data"].pop("received_inventory")
        self.world = deposit.world(iron_ingot=5, coal=1)
        self.skills.submit.side_effect = None
        self.skills.submit.return_value = {**raw["data"], "success": False, "error": raw["error"], "calls": 4}
        self.choose_then_finish({"mode": "receive"}, completed=False)
        await self.runtime.run(MessageRequest(player="Steve", message="接收物品分类入库"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["state"], "needs_inspection")
        with self.assertRaises(LLMError):
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.skills.submit.assert_awaited_once()

    async def test_only_explicit_user_goal_change_retires_received_batch(self):
        for steered in (False, True):
            state = RuntimeState(operation_ledger=[reception.root_entry()], steered=steered)
            args = {"goal": "查询状态", "steps": [{"title": "查询状态", "success_criteria": "获得状态"}]}
            if steered:
                args["outcome"] = {"kind": "query"}
            call = ToolCall.model_validate(response("update_plan", args, "update")["tool_calls"][0])
            await self.runtime._update_plan(MessageRequest(player="Steve", message="改为查询状态"), state, [], None, call, args)
            self.assertEqual(deposit_progress.has_deposit_progress(state.operation_ledger[0]), not steered)
