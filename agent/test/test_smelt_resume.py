"""Persistent Runtime recovery uses current furnace proof, never another loading."""
import copy
import unittest
from unittest.mock import AsyncMock

from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import DeterministicSummarizer, MemoryConfig, MemoryManager, SQLiteEventStore
from app.orchestration import PlanDecision
from app.orchestration.runtime import RuntimeState
from app.orchestration.execution_ledger import begin_operation
import test_task_resume
from test_task_resume import response
from test_smelt_confirmation import ARGS, POINT, furnace, smelt_observation, world


class SmeltResumeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_task_resume.TaskResumeTests.asyncSetUp
    make_runtime = test_task_resume.TaskResumeTests.make_runtime

    async def uncertain_smelt(self, *, product_goal=False):
        self.world = world(raw_iron=8, coal=2)
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={
            "kind": "inventory" if product_goal else "action", "required_skill": "smelt_item",
            **({"verify_inventory": [{"item": "iron_ingot", "mode": "increase", "count": 3}]} if product_goal else {})})
        raw = smelt_observation()
        async def submit(*_args, **_kwargs):
            self.world = world(raw_iron=5, coal=1)
            return {**raw["data"], "success": False, "error": raw["error"], "calls": 3}
        self.skills.submit.side_effect = submit
        self.llm.tool_completion.side_effect = [response("execute_skill", {"skill": "smelt_item", "arguments": ARGS}, "load"),
            response("finish_task", {"status": "partial", "summary": "投料结果需要核对。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="把三块粗铁投入熔炉并准备燃料"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["lifecycle"]["state"], "needs_inspection")
        self.assertEqual(checkpoint["operation_ledger"][0]["recovery_probe"]["kind"], "smelt_load")
        self.client.execute.return_value = {"tool": "open_furnace", "success": True, "error": None, "data": furnace(3, 1)}
        self.client.execute.reset_mock()
        self.llm.tool_completion.reset_mock(side_effect=True)
        return checkpoint

    async def test_resume_after_sqlite_reopen_verifies_loading_without_replaying_or_claiming_products(self):
        original = await self.uncertain_smelt()
        await self.memory.close()
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False), DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)
        self.runtime = self.make_runtime()
        self.llm.tool_completion.side_effect = [response("finish_task", {
            "status": "completed", "summary": "铁锭已经拿到了。"}, "done")]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertTrue(any("熔炼投料独立核验" in line for line in logs.output))
        self.assertTrue(any("恢复任务 task_id=" + original["task_id"] in line for line in logs.output))
        self.assertIn("原料和燃料已放进炉子", result["reply"])
        self.assertNotIn("已经拿到", result["reply"])
        self.assertEqual(self.runtime.progress("Steve")["task"]["status"], "completed")
        self.client.execute.assert_awaited_once()
        self.assertEqual(self.client.execute.await_args.args[0], "open_furnace")
        self.skills.submit.assert_awaited_once()

    async def test_loading_proof_cannot_complete_inventory_product_goal(self):
        await self.uncertain_smelt(product_goal=True)
        self.llm.tool_completion.side_effect = [response("finish_task", {
            "status": "completed", "summary": "三块铁锭已入包。"}, "false-finish")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertNotEqual(result["reply"], "三块铁锭已入包。")
        self.assertEqual(self.runtime.progress("Steve")["task"]["status"], "partial")
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertTrue(checkpoint["operation_ledger"][0]["evidence"]["verification"]["verified"])
        self.assertFalse(checkpoint["operation_ledger"][0]["evidence"]["success"])

    async def test_changed_count_furnace_and_alias_cannot_replay_original_material(self):
        await self.uncertain_smelt()
        async def reads(name, args, *_args, **_kwargs):
            if name == "open_furnace":
                data = furnace(3, 1)
            elif name == "resolve_resource":
                data = {"candidates": [{"kind": "item", "name": "raw_iron"}], "ambiguous": False}
            elif name == "inspect_inventory":
                data = {"status": "completed", "available": True, "items": copy.deepcopy(self.world["inventory"])}
            else:
                self.fail(f"Unexpected game dispatch {name}")
            return {"tool": name, "success": True, "error": None, "data": data}
        self.client.execute.side_effect = reads
        self.llm.tool_completion.side_effect = [
            response("execute_skill", {"skill": "smelt_item", "arguments": {
                "item_name": "raw_iron", "count": 64, "furnace_position": {"x": 9, "y": 64, "z": 9}}}, "repeat"),
            response("execute_skill", {"skill": "smelt_item", "arguments": {"item_name": "粗铁", "count": 1}}, "alias"),
            response("inspect_inventory", {}, "inspect"),
            response("finish_task", {"status": "completed", "summary": "投料已确认。"}, "done")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual([call.args[0] for call in self.client.execute.await_args_list],
                         ["open_furnace", "resolve_resource", "inspect_inventory"])
        self.skills.submit.assert_awaited_once()
        tool_results = [message["content"] for message in self.llm.tool_completion.await_args.args[0]
                        if message.get("role") == "tool"]
        self.assertTrue(any("SMELT_LOAD_ALREADY_CONFIRMED" in item for item in tool_results))

    async def test_direct_input_and_fuel_tools_cannot_bypass_recovered_loading(self):
        from app.orchestration.execution_ledger import settle_operation
        from app.orchestration.smelt_confirmation import confirm_smelt_load
        entry = settle_operation(begin_operation("load", "skill", "smelt_item", ARGS), "unknown", smelt_observation())
        entry["evidence"].update(confirm_smelt_load(entry["recovery_probe"], furnace(3, 1), world(raw_iron=5, coal=1)))
        entry["status"] = "failed"
        state = RuntimeState(operation_ledger=[entry])
        for name, args in (("furnace_add_input", {"position": POINT, "item_name": "raw_iron", "count": 1}),
                           ("furnace_add_fuel", {"position": POINT, "fuel_name": "coal", "count": 1})):
            result = await self.runtime._execute_one(MessageRequest(player="Steve", message="继续"), state,
                                                     name, args, "test-fingerprint", 1)
            self.assertEqual(result["error"]["code"], "SMELT_LOAD_ALREADY_CONFIRMED")
        self.client.execute.assert_not_awaited()

    async def test_later_resume_rechecks_furnace_instead_of_trusting_old_verified_flag(self):
        await self.uncertain_smelt()
        self.llm.tool_completion.side_effect = [response("finish_task", {"status": "partial", "summary": "稍后继续。"}, "pause")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertTrue(checkpoint["lifecycle"]["effects_settled"])
        self.assertTrue(checkpoint["operation_ledger"][0]["evidence"]["skill_completed"])
        self.runtime = self.make_runtime()
        self.client.execute.reset_mock()
        self.llm.tool_completion.reset_mock(side_effect=True)
        self.client.execute.return_value["data"] = furnace(2, 1)
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.client.execute.assert_awaited_once()
        self.llm.tool_completion.assert_not_awaited()

    async def test_other_unknown_or_failed_furnace_read_keeps_resume_blocked(self):
        checkpoint = await self.uncertain_smelt()
        checkpoint["operation_ledger"].append(begin_operation("other", "tool", "mine_block", {}))
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.assertEqual(checkpoint["operation_ledger"][0]["status"], "unknown")
        self.llm.tool_completion.assert_not_awaited()

    async def test_running_record_with_probe_is_not_resumed(self):
        checkpoint = await self.uncertain_smelt()
        checkpoint["lifecycle"] = {"version": 1, "state": "running", "resume_policy": "inspect", "effects_settled": False}
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.client.execute.assert_not_awaited()
        self.llm.tool_completion.assert_not_awaited()

    async def test_failed_furnace_read_cannot_supply_evidence_even_with_matching_data(self):
        await self.uncertain_smelt()
        self.client.execute.return_value["success"] = False
        self.client.execute.return_value["error"] = {"code": "STALE_TASK"}
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.llm.tool_completion.assert_not_awaited()
        self.skills.submit.assert_awaited_once()
