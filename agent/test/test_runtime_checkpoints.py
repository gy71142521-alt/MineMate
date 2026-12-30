"""Inventory evidence restoration, independent of model text/history recall."""
import copy
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

from app.config import load_settings
from app.intent import MessageRequest
from app.memory import DeterministicSummarizer, MemoryConfig, MemoryManager, SQLiteEventStore
from app.orchestration import AgentRuntime, PlanDecision
from app.orchestration.checkpoints import capture_inventory_step, recheck_inventory_steps
from app.orchestration.runtime import RuntimeState
from app.tool_loop import ToolCall
from skills.catalog import create_skill_registry


def world(**items):
    return {"timestamp": 1, "availability": {"player": "available", "inventory": "available"},
            "player": {"alive": True, "dimension": "overworld"},
            "inventory": [{"name": name, "count": count, "slot": i + 9}
                          for i, (name, count) in enumerate(items.items())]}


def plan():
    return PlanDecision.model_validate({"mode": "plan", "goal": "准备木板并制作铁头盔", "outcome": {
        "kind": "inventory", "required_skill": "craft_item", "verify_inventory": [
            {"item": "iron_helmet", "count": 1, "mode": "increase"}]}, "steps": [
        {"title": "准备木板", "success_criteria": "新增4木板", "skill": "craft_item",
         "verify_inventory": {"item": "oak_planks", "count": 4, "mode": "increase"}},
        {"title": "制作铁头盔", "success_criteria": "新增1头盔", "skill": "craft_item",
         "verify_inventory": {"item": "iron_helmet", "count": 1, "mode": "increase"}}]})


def receipt_result(item="oak_planks", before=None, after=None, skill="craft_item"):
    return {"success": True, "tool": "execute_skill", "data": {"skill": skill, "status": "completed",
        "data": {"item_name": item}, "verification": {"verified": True,
            "before": world(oak_planks=2) if before is None else before,
            "after": world(oak_planks=6) if after is None else after}}, "error": None}


def call(name, arguments, identity="call"):
    return {"tool_calls": [{"id": identity, "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments)}}]}


def finish(status="completed"):
    return call("finish_task", {"status": status, "summary": "这次检查好了。"}, "finish")


class InventoryCheckpointTests(unittest.TestCase):
    def make_receipt(self):
        decision = plan()
        decision.steps[0].status = "done"
        return decision, capture_inventory_step(decision.steps[0], 1, receipt_result())

    def test_real_step_receipt_is_small_plain_json(self):
        decision, receipt = self.make_receipt()
        self.assertEqual(receipt["before_count"], 2)
        self.assertEqual(receipt["after_count"], 6)
        self.assertEqual(receipt["step_id"], "step_1")
        self.assertLess(len(json.dumps(receipt)), 600)
        self.assertNotIn("verification", receipt)
        saved, verified, report = recheck_inventory_steps(decision, 1, [receipt], world(oak_planks=6))
        self.assertEqual(verified, {"step_1"})
        self.assertEqual(saved["step_1"], receipt)
        self.assertEqual(report[0]["status"], "satisfied")

    def test_unconfirmed_failed_or_wrong_item_cannot_produce_receipt(self):
        decision, _ = self.make_receipt()
        variants = []
        for status in ("failed", "pending", "uncertain", "cancelled"):
            value = receipt_result()
            value["data"]["status"] = status
            variants.append(value)
        value = receipt_result()
        value["success"] = False
        variants.append(value)
        value = receipt_result()
        value["data"]["verification"]["verified"] = False
        variants.extend([value, receipt_result(item="birch_planks"),
                         receipt_result(after=world(oak_planks=3)), receipt_result(before={})])
        for result in variants:
            with self.subTest(result=result):
                self.assertIsNone(capture_inventory_step(decision.steps[0], 1, result))

    def test_no_world_or_container_receipts_or_model_only_done(self):
        decision, receipt = self.make_receipt()
        for skill in ("smelt_item", "deposit_items", "withdraw_items", "mine_vein", "chop_tree"):
            decision.steps[0].skill = skill
            self.assertIsNone(capture_inventory_step(decision.steps[0], 1, receipt_result(skill=skill)))
        decision = plan()
        decision.steps[0].status = "done"
        self.assertEqual(recheck_inventory_steps(decision, 1, [], world(oak_planks=99))[1], set())
        decision.steps[0].verify_inventory = None
        self.assertIsNone(capture_inventory_step(decision.steps[0], 1, receipt_result()))
        self.assertEqual(recheck_inventory_steps(decision, 1, [receipt], world(oak_planks=99))[1], set())

    def test_consumed_products_are_not_counted_and_history_is_not_rewritten(self):
        decision, receipt = self.make_receipt()
        saved, verified, report = recheck_inventory_steps(decision, 1, [receipt], world(oak_planks=2))
        self.assertEqual(verified, set())
        self.assertEqual(report[0]["status"], "changed")
        self.assertEqual(report[0]["required_count"], 6)
        self.assertEqual(decision.steps[0].status, "done")
        self.assertEqual(saved["step_1"], receipt)

    def test_increase_keeps_skill_baseline_and_allows_recipe_overproduction(self):
        decision, receipt = self.make_receipt()
        receipt["after_count"] = 10  # four requested, a whole-batch recipe produced eight
        self.assertEqual(recheck_inventory_steps(decision, 1, [receipt], world(oak_planks=6))[1], {"step_1"})
        self.assertEqual(recheck_inventory_steps(decision, 1, [receipt], world(oak_planks=4))[1], set())

    def test_gather_total_count_is_not_treated_as_increase(self):
        decision = plan()
        step = decision.steps[0]
        step.skill, step.status, step.verify_inventory.mode = "gather_resource", "done", "at_least"
        receipt = capture_inventory_step(step, 1, receipt_result(
            skill="gather_resource", before=world(oak_planks=2), after=world(oak_planks=5)))
        self.assertIsNotNone(receipt)
        self.assertEqual(recheck_inventory_steps(decision, 1, [receipt], world(oak_planks=4))[1], {"step_1"})
        self.assertEqual(recheck_inventory_steps(decision, 1, [receipt], world(oak_planks=3))[1], set())

    def test_missing_dead_changed_dimension_truncated_or_malformed_world_is_unverifiable(self):
        decision, receipt = self.make_receipt()
        states = [{}, world(oak_planks=6), world(oak_planks=6), world(oak_planks=6), world(oak_planks=6),
                  world(oak_planks=6), world(oak_planks=6), world(oak_planks=6)]
        states[1]["player"]["alive"] = False
        states[2]["player"]["dimension"] = "the_nether"
        states[3]["availability"]["inventory"] = "unavailable"
        states[4]["truncated"] = {"inventory": True}
        states[5]["inventory"][0]["count"] = "6"
        states[6]["inventory"] = None
        states[7]["availability"]["player"] = "unavailable"
        for state in states:
            with self.subTest(state=state):
                _, verified, report = recheck_inventory_steps(decision, 1, [receipt], state)
                self.assertEqual(verified, set())
                self.assertEqual(report[0]["status"], "unverifiable")

    def test_invalid_duplicate_old_version_or_changed_plan_cannot_restore(self):
        decision, receipt = self.make_receipt()
        invalid = [None, {}, [None], [receipt] * 2, [receipt] * 9, [{**receipt, "before_count": -1}],
                   [{**receipt, "plan_version": 2}], [{**receipt, "skill": "smelt_item"}],
                   [{**receipt, "after_count": 0}], [{**receipt, "unexpected": "not allowed"}]]
        for raw in invalid:
            with self.subTest(raw=raw):
                self.assertEqual(recheck_inventory_steps(decision, 1, raw, world(oak_planks=99))[1], set())
        decision.steps[0].verify_inventory.count = 5
        self.assertEqual(recheck_inventory_steps(decision, 1, [receipt], world(oak_planks=99))[1], set())

    def test_recheck_does_not_modify_inputs(self):
        decision, receipt = self.make_receipt()
        state = world(oak_planks=6)
        original = copy.deepcopy((decision.model_dump(), receipt, state))
        saved, _, _ = recheck_inventory_steps(decision, 1, [receipt], state)
        saved["step_1"]["check"]["count"] = 100
        self.assertEqual((decision.model_dump(), receipt, state), original)


class RuntimeCheckpointIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "memory.sqlite3"
        await self.open_memory()
        self.settings = replace(load_settings({}), llm_api_key="unit-placeholder", llm_model="mock",
                                task_timeout=5, task_max_steps=8, task_max_tool_calls=16)
        self.current = world(oak_log=1, iron_ingot=4)
        self.client, self.llm, self.planner = AsyncMock(), AsyncMock(), AsyncMock()
        self.client.catalog.return_value = ({}, 1)
        async def snapshot(*_args):
            return copy.deepcopy(self.current)
        self.client.request.side_effect = snapshot
        self.planner.decide.return_value = plan()
        self.skills = AsyncMock()
        self.skills.registry = create_skill_registry()
        self.skills.submit.side_effect = self.craft
        self.runtime = self.make_runtime()

    async def open_memory(self):
        self.memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False),
                                    DeterministicSummarizer())
        await self.memory.startup()
        self.addAsyncCleanup(self.memory.close)

    def make_runtime(self):
        return AgentRuntime(self.settings, self.llm, self.client, self.memory, self.planner, self.skills)

    async def craft(self, request, **_kwargs):
        item = request.arguments["item_name"]
        if item == "iron_helmet" and not any(i["name"] == "iron_ingot" and i["count"] >= 5
                                              for i in self.current["inventory"]):
            return {"execution_id": "short", "skill": "craft_item", "status": "failed", "success": False,
                    "verification": {"verified": False}, "calls": 1, "steps": [],
                    "data": {"awaiting_player": True, "missing_items": [{"name": "iron_ingot", "missing": 1}]},
                    "error": {"code": "MATERIALS_MISSING"}}
        before = copy.deepcopy(self.current)
        remaining = {i["name"]: i["count"] for i in self.current["inventory"]}
        if item == "oak_planks":
            remaining.pop("oak_log", None)
            remaining["oak_planks"] = remaining.get("oak_planks", 0) + 4
        else:
            remaining["iron_ingot"] -= 5
            remaining["iron_helmet"] = 1
        self.current = world(**remaining)
        result = receipt_result(item, before, copy.deepcopy(self.current))["data"]
        return {**result, "execution_id": item, "success": True, "error": None, "calls": 1, "steps": []}

    async def prepare_checkpoint(self):
        self.llm.tool_completion.side_effect = [
            call("execute_skill", {"skill": "craft_item", "arguments": {"item_name": "oak_planks", "count": 4}}, "planks"),
            call("execute_skill", {"skill": "craft_item", "arguments": {"item_name": "iron_helmet", "count": 1}}, "helmet")]
        await self.runtime.run(MessageRequest(player="Steve", message="先做4个木板，再制作铁头盔，缺铁就等我"))
        checkpoint = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(checkpoint["task_status"], "waiting_player")
        self.assertEqual(len(checkpoint["step_receipts"]), 1)
        self.assertEqual(checkpoint["plan"]["steps"][0]["status"], "done")
        return checkpoint

    async def test_restart_continue_retains_verified_progress_without_recraft(self):
        checkpoint = await self.prepare_checkpoint()
        await self.memory.close()
        await self.open_memory()
        self.runtime = self.make_runtime()
        self.current = world(oak_planks=4, iron_ingot=5)
        observed = []
        async def complete(messages, *_args, **_kwargs):
            observed.append((copy.deepcopy(messages), self.runtime.progress("Steve")))
            if len(observed) == 1:
                return call("execute_skill", {"skill": "craft_item", "arguments": {
                    "item_name": "iron_helmet", "count": 1}}, "resume-helmet")
            return finish()
        self.llm.tool_completion.side_effect = complete
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "这次检查好了。")
        self.assertTrue(any("恢复步骤核验" in line and "verified=1" in line for line in logs.output))
        first_progress = observed[0][1]["task"]
        self.assertEqual(first_progress["task_id"], checkpoint["task_id"])
        self.assertEqual(first_progress["verified_skill_steps"], 1)
        self.assertEqual(self.runtime.progress("Steve")["task"]["verified_skill_steps"], 2)
        self.assertIn('"status": "satisfied"', str(observed[0][0]))
        self.assertEqual([c.args[0].arguments["item_name"] for c in self.skills.submit.call_args_list],
                         ["oak_planks", "iron_helmet", "iron_helmet"])
        self.planner.decide.assert_awaited_once()
        self.client.execute.assert_not_awaited()

    async def test_missing_products_do_not_restore_progress_or_authorize_whole_goal(self):
        await self.prepare_checkpoint()
        self.current = world(iron_ingot=5)
        self.runtime = self.make_runtime()
        self.llm.tool_completion.side_effect = [finish()]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertIn("还没确认完成", result["reply"])
        progress = self.runtime.progress("Steve")["task"]
        self.assertEqual(progress["verified_skill_steps"], 0)
        self.assertEqual(progress["steps"][0]["status"], "unverified")
        messages = self.llm.tool_completion.call_args.args[0]
        self.assertIn('"status": "changed"', str(messages))
        self.assertIn("不代表历史操作失败", str(messages))
        self.assertEqual(self.skills.submit.await_count, 2)

    async def test_reverified_step_is_not_enough_to_finish_incomplete_overall_goal(self):
        await self.prepare_checkpoint()
        self.runtime = self.make_runtime()
        self.llm.tool_completion.side_effect = [finish()]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertIn("还没确认完成", result["reply"])
        self.assertEqual(self.runtime.progress("Steve")["task"]["verified_skill_steps"], 1)
        self.assertEqual(self.runtime.progress("Steve")["task"]["status"], "partial")

    async def test_old_checkpoint_and_other_player_do_not_inherit_verification(self):
        checkpoint = await self.prepare_checkpoint()
        checkpoint.pop("step_receipts")
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        self.runtime = self.make_runtime()
        self.llm.tool_completion.side_effect = [finish("blocked")]
        await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(self.runtime.progress("Steve")["task"]["verified_skill_steps"], 0)
        self.assertIsNone(self.runtime.progress("Alex")["task"])

    async def test_repeated_continuation_rechecks_current_inventory_each_time(self):
        await self.prepare_checkpoint()
        for stock, expected in ((4, 1), (0, 0)):
            self.current = world(oak_planks=stock, iron_ingot=4)
            self.runtime = self.make_runtime()
            self.llm.tool_completion.side_effect = [finish("blocked")]
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
            self.assertEqual(self.runtime.progress("Steve")["task"]["verified_skill_steps"], expected)
            checkpoint = await self.memory.latest_task_checkpoint("Steve")
            self.assertEqual(checkpoint["step_receipts"][0]["before_count"], 0)
            self.assertEqual(checkpoint["step_receipts"][0]["after_count"], 4)
        self.assertEqual(self.skills.submit.await_count, 2)

    async def test_plan_revision_clears_saved_receipts_and_restore_view(self):
        decision = plan()
        state = RuntimeState(plan=decision, task_decision=decision,
                             step_receipts={"step_1": {"old": True}},
                             resume_step_checks=[{"step_id": "step_1", "status": "satisfied"}])
        args = {"steps": [{"title": "重新核对", "success_criteria": "真实状态"}]}
        tool_call = ToolCall.model_validate(call("update_plan", args)["tool_calls"][0])
        await self.runtime._update_plan(MessageRequest(player="Steve", message="调整任务"),
                                        state, [], None, tool_call, args)
        self.assertEqual(state.step_receipts, {})
        self.assertEqual(state.resume_step_checks, [])
        self.assertEqual(state.plan_version, 2)

    async def test_memory_receipts_are_detached_and_checkpoint_stays_within_limit(self):
        await self.prepare_checkpoint()
        first = await self.memory.latest_task_checkpoint("Steve")
        first["step_receipts"][0]["before_count"] = 12345
        second = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(second["step_receipts"][0]["before_count"], 0)
        state = RuntimeState(plan=plan())
        step = state.plan.steps[0]
        step.status = "done"
        record = capture_inventory_step(step, 1, receipt_result())
        state.step_receipts = {f"step_{i}": {**record, "step_id": f"step_{i}"} for i in range(1, 9)}
        state.evidence.initial = world(oak_planks=6)
        state.evidence.initial["player"]["extra"] = "x" * 9700
        turn = await self.memory.begin_turn("Alex", "checkpoint-size")
        await self.runtime._checkpoint(state, turn)
        await self.memory.end_turn(turn, "blocked")
        stored = self.memory._sessions["alex"].task_context()["plan"]["plan"]
        self.assertLessEqual(len(json.dumps({"turn": turn.turn, "plan": stored}, ensure_ascii=False)), 12000)
        self.assertTrue(stored["step_receipts_truncated"])
        self.assertLess(len(stored["step_receipts"]), 8)

    async def test_intermediate_skill_does_not_credit_donated_final_item_as_crafted(self):
        await self.prepare_checkpoint()
        self.current = world(oak_planks=4, iron_ingot=5, iron_helmet=1)
        self.runtime = self.make_runtime()
        self.llm.tool_completion.side_effect = [finish()]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertIn("目标技能没有通过核验", result["reply"])
        self.assertEqual(self.runtime.progress("Steve")["task"]["verified_skill_steps"], 1)
        self.assertEqual(self.skills.submit.await_count, 2)

    async def test_restored_final_inventory_step_can_finish_without_repeating_skill(self):
        # A verified final craft can survive a later waiting boundary; its
        # completion still requires the original inventory increase baseline.
        checkpoint = await self.prepare_checkpoint()
        decision = plan()
        decision.steps[1].status = "done"
        result = receipt_result("iron_helmet", world(iron_ingot=5), world(iron_helmet=1))
        final_receipt = capture_inventory_step(decision.steps[1], 1, result)
        checkpoint["plan"] = decision.model_dump()
        checkpoint["step_receipts"] = [final_receipt]
        self.memory.latest_task_checkpoint = AsyncMock(return_value=checkpoint)
        self.current = world(iron_helmet=1)
        self.runtime = self.make_runtime()
        self.llm.tool_completion.side_effect = [finish()]
        result = await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(result["reply"], "这次检查好了。")
        self.assertEqual(self.runtime.progress("Steve")["task"]["status"], "completed")
        self.assertEqual(self.skills.submit.await_count, 2)


if __name__ == "__main__":
    unittest.main()
