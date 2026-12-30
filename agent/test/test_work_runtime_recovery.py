"""SQLite Runtime continuation and execution guards with mocked models."""
import copy
import json
import unittest

from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import DeterministicSummarizer, MemoryConfig, MemoryManager, SQLiteEventStore
from app.orchestration import PlanDecision, work_recovery
from app.orchestration.runtime import RuntimeState
from app.orchestration.execution_ledger import begin_operation
from app.orchestration.withdrawal_progress import ProgressError
from app.tool_loop import ToolCall
import test_task_resume
import test_work_recovery as fixture
from test_deposit_progress import world

response = test_task_resume.response


class WorkRuntimeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_task_resume.TaskResumeTests.asyncSetUp
    make_runtime = test_task_resume.TaskResumeTests.make_runtime

    async def partial(self):
        self.world = world(oak_log=0)
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action", "required_skill": "gather_resource"})
        raw = fixture.observation()
        async def submit(*args, **kwargs):
            self.world = world(oak_log=2)
            return {**raw["data"], "success": False, "error": raw["error"], "calls": 4}
        self.skills.submit.side_effect = submit
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "gather_resource", "arguments": fixture.arguments()}, "gather"),
            response("finish_task", {"status": "partial", "reason": "waiting_player", "summary": "已收集2个，剩余3个。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="收集原木，让背包有5个，不够等我"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["resume_policy"], "continue")
        self.assertEqual(work_recovery.value(saved["operation_ledger"][0]).state, "partial")
        self.llm.tool_completion.reset_mock(side_effect=True)
        self.client.execute.reset_mock()
        return saved

    async def test_sqlite_restart_retains_total_task_identity_and_private_context(self):
        original = await self.partial()
        await self.memory.close()
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False), DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.runtime = self.make_runtime()
        async def submit(request, **kwargs):
            self.assertEqual(request.arguments["count"], 5)
            self.assertEqual(kwargs["continuation"]["after"]["inventory"], world(oak_log=2)["inventory"])
            self.world = world(oak_log=5)
            raw = fixture.observation(completed=True, quantity=5)
            return {**raw["data"], "success": True, "error": None, "calls": 3}
        self.skills.submit.side_effect = submit
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "gather_resource", "arguments": fixture.arguments()}, "rest"),
            response("finish_task", {"status": "completed", "summary": "5个都收齐了。"}, "done")]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "5个都收齐了。")
        self.assertTrue(any("恢复任务 task_id=" + original["task_id"] in s for s in logs.output))
        self.assertTrue(any("固定目标续做" in s for s in logs.output))
        from app.orchestration.runtime import skill_observation
        observed = [json_message for message in self.llm.tool_completion.call_args_list[-1].args[0]
                    if message.get("role") == "tool"
                    for json_message in [json.loads(message["content"])]]
        resumed = next(item for item in reversed(observed) if (item.get("data") or {}).get("skill") == "gather_resource")
        raw = fixture.observation(completed=True, quantity=5)
        self.assertEqual(resumed["data"]["steps"], skill_observation(raw)["data"]["steps"])
        self.assertTrue(resumed["data"]["verification"]["verified"])
        self.assertEqual(self.skills.submit.await_count, 2)
        self.planner.decide.assert_awaited_once()

    async def test_count_reduction_resource_switch_and_skill_bypass_are_rejected(self):
        await self.partial()
        self.client.execute.return_value = {"success": True, "error": None, "data": {
            "ambiguous": False, "candidates": [{"name": "oak_log", "kind": "item"}]}}
        self.llm.tool_completion.side_effect = [
            response("execute_skill", {"skill": "gather_resource", "arguments": fixture.arguments(3)}, "smaller"),
            response("execute_skill", {"skill": "mine_vein", "arguments": {"resource": "oak_log", "count": 5}}, "bypass"),
            response("finish_task", {"status": "partial", "summary": "保持原目标，先停下。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.skills.submit.assert_awaited_once()

    async def test_inventory_changes_block_before_any_model_or_skill(self):
        await self.partial()
        for snapshot in (world(oak_log=1), world(oak_log=3), world(oak_log=2, coal=1)):
            self.world = snapshot
            with self.assertRaises(LLMError) as error:
                await self.runtime.run(MessageRequest(player="Steve", message="继续"))
            self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.llm.tool_completion.assert_not_awaited()
        self.skills.submit.assert_awaited_once()

    async def test_incomplete_original_goal_cannot_be_finished_after_a_different_success(self):
        await self.partial()
        self.llm.tool_completion.side_effect = [response("finish_task", {"status": "completed", "summary": "收齐了。"}, "false")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertIn("剩余工作", result["reply"])

    async def test_direct_digging_and_unknown_operations_cannot_bypass_remaining_work(self):
        state = RuntimeState(operation_ledger=[fixture.entry()])
        result = await self.runtime._execute_one(MessageRequest(player="Steve", message="继续"), state, "mine_block",
            {"position": {"x": 2, "y": 64, "z": 0}, "block_name": "oak_log"}, "dig", 1)
        self.assertEqual(result["error"]["code"], "WORK_USE_SKILL")
        state.operation_ledger.append(begin_operation("inflight", "tool", "mine_block", {}))
        with self.assertRaises(ProgressError):
            await self.runtime._work_admission(MessageRequest(player="Steve", message="继续"), state, "gather_resource", fixture.arguments())

    async def test_completed_resource_goal_cannot_be_replayed_with_new_count(self):
        state = RuntimeState(operation_ledger=[fixture.entry(completed=True, quantity=5)])
        for count in (3, 5, 6):
            with self.assertRaises(ProgressError):
                await self.runtime._work_admission(MessageRequest(player="Steve", message="继续"), state, "gather_resource", fixture.arguments(count))
        self.skills.submit.assert_not_awaited()

    async def test_confirmed_placement_is_rechecked_and_duplicate_coordinate_is_blocked(self):
        effect = {"position": {"x": 2, "y": 64, "z": 0}, "name": "stone"}
        state = RuntimeState(operation_ledger=[{"operation_id": "placed", "kind": "tool", "name": "place_block",
                                               "status": "completed", "world_effect": effect}])
        self.client.execute.return_value = {"success": True, "error": None, "data": {
            "status": "completed", "position": effect["position"], "name": "stone"}}
        await self.runtime._recheck_work(MessageRequest(player="Steve", message="继续"), state, [], world(), 1)
        self.assertIn("place_block", state.evidence.actions)
        result = await self.runtime._execute_one(MessageRequest(player="Steve", message="继续"), state, "place_block",
            {"position": effect["position"], "block_name": "stone"}, "place", 1)
        self.assertEqual(result["error"]["code"], "WORLD_ACTION_ALREADY_CONFIRMED")
        self.client.execute.assert_awaited_once()
        self.client.execute.return_value["data"]["name"] = "air"
        with self.assertRaises(LLMError):
            await self.runtime._recheck_work(MessageRequest(player="Steve", message="继续"), state, [], world(), 1)

    async def test_only_explicit_goal_replacement_retires_fixed_work_and_placement_guards(self):
        for steered in (False, True):
            state = RuntimeState(operation_ledger=[fixture.entry(), {"operation_id": "place", "world_effect": {
                "position": {"x": 1, "y": 64, "z": 0}, "name": "stone"}}], steered=steered)
            args = {"goal": "查询状态", "steps": [{"title": "查询状态", "success_criteria": "获得状态"}]}
            if steered:
                args["outcome"] = {"kind": "query"}
            call = ToolCall.model_validate(response("update_plan", args, "update")["tool_calls"][0])
            await self.runtime._update_plan(MessageRequest(player="Steve", message="改成查询状态"), state, [], None, call, args)
            self.assertEqual(work_recovery.active(state.operation_ledger[0]), not steered)
            self.assertEqual(state.operation_ledger[1].get("world_retired") is True, steered)
            self.assertTrue(all((entry.get("history_retired") is True) == steered for entry in state.operation_ledger))

    async def test_legacy_completed_skill_cannot_replay_identical_arguments_without_large_progress_data(self):
        state = RuntimeState(operation_ledger=[{"kind": "skill", "name": "chop_tree", "status": "completed",
                                               "operation_id": "old", "arguments": {}}])
        with self.assertRaises(ProgressError):
            await self.runtime._work_admission(MessageRequest(player="Steve", message="继续"), state, "chop_tree", {})
        self.skills.submit.assert_not_awaited()
