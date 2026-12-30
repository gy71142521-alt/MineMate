"""Exercise real Skill admission with a simulated execution service, without a model or game."""
import asyncio
import copy
import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from app.config import load_settings
from app.intent import MessageRequest
from app.llm_client import LLMError
from app.orchestration import AgentRuntime, PlanDecision
from app.orchestration.runtime import RuntimeState
from app.orchestration.execution_ledger import (begin_operation, checkpoint_entries, reconcile_furnace_load,
                                                reconcile_placed_block, reconcile_container_transfer,
                                                settle_operation, unresolved, upsert)
from app.tool_loop import ToolCall
from skills import SkillManager
from skills.catalog import create_skill_registry
from skills.runtime import SkillSubmissionRejected


def call(name, arguments, identity):
    return {"id": identity, "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments)}}


class SkillAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.world = {"availability": {"player": "available", "inventory": "available"},
                      "player": {"alive": True, "dimension": "overworld"},
                      "inventory": [{"name": "oak_log", "count": 7, "slot": 9},
                                    {"name": "oak_planks", "count": 4, "slot": 10}]}
        self.executor = AsyncMock()
        self.executor.records = {}
        self.executor.view = Mock(side_effect=lambda key, player: copy.deepcopy(self.executor.records[key]))
        self.accepted = []

        async def execute(request, _prepare, _program, **_options):
            # Only model the fixture's three known, successful executions.
            # This test verifies admission/lifecycle, not the Skill's game logic.
            args = request.arguments
            item, count = args["item_name"], args["count"]
            self.accepted.append((item, count))
            before = copy.deepcopy(self.world)
            counts = {entry["name"]: entry["count"] for entry in self.world["inventory"]}
            if item == "oak_planks":
                self.assertIn(count, (16, 12))
                counts["oak_log"] -= count // 4
            else:
                self.assertEqual((item, count), ("chest", 4))
                counts["oak_planks"] -= 32
            self.assertTrue(all(value >= 0 for value in counts.values()))
            counts[item] = counts.get(item, 0) + count
            self.world["inventory"] = [{"name": name, "count": value, "slot": i + 9}
                                       for i, (name, value) in enumerate(counts.items()) if value]
            key = f"execution-{len(self.accepted)}"
            record = {"task_id": key, "player": request.player, "request_id": request.request_id,
                      "status": "completed", "error": None, "calls": 1, "ledger": [],
                      "program_data": {"item_name": item, "requested_increase": count},
                      "verification": {"verified": True, "before": before, "after": copy.deepcopy(self.world)},
                      "created_at": 1.0, "updated_at": 2.0}
            self.executor.records[key] = record
            return record

        self.executor.submit_program.side_effect = execute
        self.skills = SkillManager(create_skill_registry(), self.executor)
        self.client = AsyncMock()
        self.client.catalog.return_value = ({}, 1)
        self.client.request.side_effect = lambda *_args: copy.deepcopy(self.world)
        self.planner = AsyncMock()
        self.planner.decide.return_value = PlanDecision.model_validate({
            "mode": "direct", "outcome": {"kind": "inventory", "required_skill": "craft_item",
                "verify_inventory": [{"item": "chest", "count": 4, "mode": "increase"}]}})
        self.llm = AsyncMock()
        settings = replace(load_settings({}), llm_api_key="unit-placeholder", llm_model="mock",
                           task_timeout=5, task_max_steps=8, task_max_tool_calls=16)
        self.runtime = AgentRuntime(settings, self.llm, self.client, planner=self.planner, skill_manager=self.skills)

    async def dispatch(self, state, *, name="craft_item", count=28, identity="skill"):
        args = {"skill": name, "arguments": {"item_name": "oak_planks", "count": count}}
        messages = []
        await self.runtime._execute_skill(MessageRequest(player="Steve", message="制作4个箱子"), state,
                                          messages, None, ToolCall.model_validate(call("execute_skill", args, identity)), args)
        return json.loads(messages[-1]["content"])

    async def test_rejected_count_then_three_valid_batches_can_finish_verified(self):
        self.llm.tool_completion.side_effect = [
            {"tool_calls": [call("execute_skill", {"skill": "craft_item", "arguments": {
                "item_name": item, "count": count}}, f"batch-{i}")]}
            for i, (item, count) in enumerate((("oak_planks", 28), ("oak_planks", 16),
                                               ("oak_planks", 12), ("chest", 4)))] + [
            {"tool_calls": [call("finish_task", {"status": "completed", "summary": "4个箱子做好了。"}, "done")]}]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="制作4个箱子"))
        self.assertEqual(result["reply"], "4个箱子做好了。")
        self.assertEqual(self.accepted, [("oak_planks", 16), ("oak_planks", 12), ("chest", 4)])
        self.assertEqual(self.executor.submit_program.await_count, 3)
        self.assertEqual(self.world["inventory"], [{"name": "chest", "count": 4, "slot": 10}])
        task = self.runtime.progress("Steve")["task"]
        self.assertEqual(task["lifecycle"]["state"], "completed")
        self.assertTrue(task["lifecycle"]["effects_settled"])
        observations = [json.loads(m["content"]) for m in self.llm.tool_completion.call_args.args[0]
                        if m.get("role") == "tool"]
        self.assertEqual(observations[0]["error"]["code"], "INVALID_SKILL_ARGUMENT")
        self.assertFalse(observations[0]["success"])
        self.assertTrue(all(result["success"] for result in observations[1:]))
        self.assertTrue(any("提交前拒绝，未执行 skill=craft_item code=INVALID_SKILL_ARGUMENT" in line for line in logs.output))
        self.client.execute.assert_not_awaited()

    async def test_local_rejections_do_not_start_executor_or_mark_unknown(self):
        for name, code in (("craft_item", "INVALID_SKILL_ARGUMENT"), ("unregistered", "UNKNOWN_SKILL")):
            with self.subTest(name=name):
                state = RuntimeState()
                result = await self.dispatch(state, name=name)
                self.assertEqual(result["error"]["code"], code)
                self.assertEqual(state.tool_calls, 1)
                self.assertFalse(state.executing)
                self.assertFalse(state.effects_unsettled)
                self.runtime._stop_lifecycle(state, "waiting_player")
                self.assertTrue(state.lifecycle.effects_settled)
        self.executor.submit_program.assert_not_awaited()

    async def test_execution_errors_with_validation_like_codes_still_require_inspection(self):
        # Matching a code string alone cannot prove the game operation never started.
        for error in (LLMError(422, "INVALID_SKILL_ARGUMENT", "late rejection"),
                      LLMError(404, "UNKNOWN_SKILL", "late rejection"),
                      LLMError(504, "TOOL_API_TIMEOUT", "timeout"), RuntimeError("mock")):
            with self.subTest(error=type(error).__name__, code=getattr(error, "code", None)):
                self.executor.submit_program.side_effect = error
                state = RuntimeState()
                await self.dispatch(state, count=16)
                self.assertTrue(state.effects_unsettled)
                self.runtime._stop_lifecycle(state, "tool_failure")
                self.assertEqual(state.lifecycle.state, "needs_inspection")

    async def test_rejection_and_later_success_do_not_clear_prior_unknown(self):
        state = RuntimeState(effects_unsettled=True)
        await self.dispatch(state)
        success = await self.dispatch(state, count=16, identity="valid")
        self.assertTrue(success["success"])
        self.assertTrue(state.effects_unsettled)
        self.runtime._stop_lifecycle(state, "completed")
        self.assertEqual(state.lifecycle.state, "needs_inspection")

    async def test_rejection_type_after_execution_id_is_not_treated_as_local(self):
        self.executor.wait_settled.side_effect = SkillSubmissionRejected(422, "INVALID_SKILL_ARGUMENT", "late failure")
        state = RuntimeState()
        await self.dispatch(state, count=16)
        self.assertTrue(state.effects_unsettled)
        self.executor.cancel.assert_awaited_once()

    async def test_cancellation_during_submission_retains_inflight_barrier(self):
        entered = asyncio.Event()

        async def submitting(*_args, **_kwargs):
            entered.set()
            await asyncio.Event().wait()

        self.executor.submit_program.side_effect = submitting
        state = RuntimeState()
        task = asyncio.create_task(self.dispatch(state, count=16))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(state.executing)
        self.runtime._stop_lifecycle(state, "timeout")
        self.assertEqual(state.lifecycle.state, "needs_inspection")

    async def test_skill_ledger_records_request_status_execution_id_and_verification(self):
        state = RuntimeState()
        result = await self.dispatch(state, count=16)
        self.assertTrue(result["success"])
        self.assertEqual(len(state.operation_ledger), 1)
        entry = state.operation_ledger[0]
        self.assertEqual(entry["kind"], "skill")
        self.assertEqual(entry["name"], "craft_item")
        self.assertEqual(entry["status"], "completed")
        self.assertTrue(entry["operation_id"].startswith("runtime-skill-"))
        self.assertEqual(entry["execution_id"], "execution-1")
        self.assertTrue(entry["evidence"]["verification"]["verified"])

    async def test_ledger_hashes_large_arguments_and_keeps_unsettled_operations(self):
        large = begin_operation("r1", "tool", "place_block", {"text": "x" * 1500})
        self.assertNotIn("arguments", large)
        self.assertTrue(large["arguments_truncated"])
        unknown = settle_operation(large, "unknown", {
            "success": False, "data": {"status": "uncertain"}, "error": {"code": "TIMEOUT"}})
        settled = settle_operation(begin_operation("r2", "tool", "inspect_inventory", {}), "completed", {
            "success": True, "data": {"status": "completed"}, "error": None})
        ledger = [settled] * 40 + [unknown]
        bounded = checkpoint_entries(ledger)
        self.assertIn("r1", [entry["operation_id"] for entry in bounded])
        self.assertEqual(unresolved(bounded)[0]["status"], "unknown")
        self.assertEqual(len(upsert([], unknown)), 1)

    async def test_place_reconciliation_requires_matching_position_and_block(self):
        entry = begin_operation("place-1", "tool", "place_block", {
            "position": {"x": 2, "y": 64, "z": -3}, "block_name": "oak_planks"})
        entry = settle_operation(entry, "unknown", {"success": False, "data": {"status": "uncertain"},
                                                      "error": {"code": "TIMEOUT"}})
        same = reconcile_placed_block(entry, {"position": {"x": 2, "y": 64, "z": -3}, "name": "oak_planks"})
        self.assertEqual(same["status"], "completed")
        self.assertTrue(same["evidence"]["verified"])
        wrong_block = reconcile_placed_block(entry, {"position": {"x": 2, "y": 64, "z": -3}, "name": "dirt"})
        wrong_position = reconcile_placed_block(entry, {"position": {"x": 3, "y": 64, "z": -3}, "name": "oak_planks"})
        self.assertEqual(wrong_block["status"], "unknown")
        self.assertEqual(wrong_position["status"], "unknown")

    async def test_furnace_reconciliation_requires_exact_slot_delta_from_saved_pre_read(self):
        entry = begin_operation("furnace-1", "tool", "furnace_add_input", {
            "position": {"x": 1, "y": 64, "z": 2}, "item_name": "raw_iron", "count": 3})
        entry["pre_state"] = {"type": "furnace", "input": None, "fuel": None, "output": None}
        entry = settle_operation(entry, "unknown", {"success": False,
            "data": {"status": "uncertain"}, "error": {"code": "TOOL_API_TIMEOUT"}})
        confirmed = reconcile_furnace_load(entry, {"type": "furnace",
            "input": {"name": "raw_iron", "count": 3}, "fuel": None, "output": None})
        self.assertEqual(confirmed["status"], "completed")
        self.assertEqual(confirmed["evidence"]["reconciled_by"], "open_furnace_slot_delta")
        for current in (
            {"type": "furnace", "input": {"name": "raw_iron", "count": 2}, "fuel": None},
            {"type": "furnace", "input": {"name": "raw_iron", "count": 4}, "fuel": None},
            {"type": "furnace", "input": None, "fuel": None},
        ):
            with self.subTest(current=current):
                self.assertEqual(reconcile_furnace_load(entry, current)["status"], "unknown")

    async def test_furnace_reconciliation_rejects_missing_baseline(self):
        entry = begin_operation("furnace-2", "tool", "furnace_add_input", {
            "position": {"x": 1, "y": 64, "z": 2}, "item_name": "raw_iron", "count": 1})
        self.assertEqual(reconcile_furnace_load(entry, {"type": "furnace"})["status"], "dispatching")

    async def test_container_transfer_reconciliation_requires_exact_opposite_deltas_and_same_identity(self):
        entry = begin_operation("transfer-1", "tool", "transfer_item", {
            "position": {"x": 1, "y": 64, "z": 2}, "direction": "withdraw",
            "item_name": "iron_ingot", "count": 3})
        entry["pre_state"] = {"containerId": "chest:1,64,2",
            "containerItems": [{"name": "iron_ingot", "count": 8}],
            "inventoryItems": [{"name": "iron_ingot", "count": 2}]}
        entry = settle_operation(entry, "unknown", {"success": False,
            "data": {"status": "uncertain"}, "error": {"code": "TOOL_API_TIMEOUT"}})
        container = {"containerId": "chest:1,64,2", "inventoryObserved": True,
                     "items": [{"name": "iron_ingot", "count": 5}]}
        inventory = {"available": True, "items": [{"name": "iron_ingot", "count": 5}]}
        reconciled = reconcile_container_transfer(entry, container, inventory)
        self.assertEqual(reconciled["status"], "completed")
        self.assertEqual(reconciled["evidence"]["reconciled_by"], "container_inventory_opposite_delta")

        for bad_container, bad_inventory in (
            ({**container, "items": [{"name": "iron_ingot", "count": 6}]}, inventory),
            (container, {"available": True, "items": [{"name": "iron_ingot", "count": 4}]}),
            ({**container, "containerId": "chest:1,64,2|3,64,2"}, inventory),
            ({**container, "inventoryObserved": False}, inventory),
        ):
            with self.subTest(container=bad_container, inventory=bad_inventory):
                self.assertEqual(reconcile_container_transfer(entry, bad_container, bad_inventory)["status"], "unknown")

    async def test_container_transfer_reconciliation_does_not_settle_partial_contract(self):
        entry = begin_operation("transfer-2", "tool", "transfer_item", {
            "position": {"x": 1, "y": 64, "z": 2}, "direction": "deposit",
            "item_name": "oak_log", "count": 12, "allow_partial": True})
        entry["pre_state"] = {"containerId": "barrel:1,64,2", "containerItems": [],
                              "inventoryItems": [{"name": "oak_log", "count": 20}]}
        entry["status"] = "unknown"
        after_container = {"containerId": "barrel:1,64,2", "inventoryObserved": True,
                           "items": [{"name": "oak_log", "count": 5}]}
        after_inventory = {"available": True, "items": [{"name": "oak_log", "count": 15}]}
        self.assertEqual(reconcile_container_transfer(entry, after_container, after_inventory)["status"], "unknown")
