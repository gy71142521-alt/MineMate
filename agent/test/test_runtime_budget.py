"""Budget-boundary tests use the real Runtime with mock model/game HTTP."""

import asyncio
import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock

from app.config import load_settings
from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import DeterministicSummarizer, InMemoryEventStore, MemoryConfig, MemoryManager
from app.orchestration import AgentRuntime, PlanDecision
from skills.catalog import create_skill_registry


def call(name, arguments=None, identity="action"):
    return {"id": identity, "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments or {}),
    }}


def finish(status="completed"):
    return {"tool_calls": [call("finish_task", {"status": status, "summary": "核对好了。"}, "finish")]}


def snapshot(count=0):
    return {"availability": {"player": "available", "inventory": "available"},
            "player": {"alive": True, "dimension": "overworld"},
            "inventory": [{"name": "iron_ingot", "count": count, "slot": 9}] if count else []}


class RuntimeBudgetTests(unittest.IsolatedAsyncioTestCase):
    def setup_runtime(self, **overrides):
        limits = {"task_timeout": 5, "task_max_steps": 6, "task_max_tool_calls": 1}
        limits.update(overrides)
        settings = replace(load_settings({}), llm_api_key="unit-placeholder", llm_model="mock", **limits)
        llm, client, planner = AsyncMock(), AsyncMock(), AsyncMock()
        client.catalog.return_value = ({"demo": {
            "name": "demo", "description": "mock game action", "mutates": True,
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}}, 1)
        client.request.return_value = snapshot()
        client.execute.return_value = {"success": True, "tool": "demo",
                                       "data": {"status": "completed"}, "error": None}
        planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "action"})
        runtime = AgentRuntime(settings, llm, client, planner=planner)
        llm.tool_completion.side_effect = [{"tool_calls": [call("demo")]}, finish()]
        return runtime, llm, client, planner

    async def run_task(self, runtime):
        return await runtime.run(MessageRequest(player="Steve", message="执行游戏任务"))

    def assert_closing_schema(self, llm):
        request = llm.tool_completion.call_args
        self.assertEqual([t["function"]["name"] for t in request.args[1]], ["finish_task"])
        self.assertFalse(request.kwargs["final"])
        self.assertTrue(any("[编排器预算收尾]" in str(m.get("content")) for m in request.args[0]))

    async def test_last_tool_slot_can_finish_with_real_final_inventory(self):
        runtime, llm, client, planner = self.setup_runtime()
        planner.decide.return_value = PlanDecision(mode="direct", outcome={
            "kind": "inventory", "verify_inventory": [{"item": "iron_ingot", "count": 1, "mode": "increase"}]})
        client.request.side_effect = [snapshot(), snapshot(1)]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await self.run_task(runtime)
        self.assertEqual(result["reply"], "核对好了。")
        self.assertEqual(runtime.progress("Steve")["task"]["status"], "completed")
        self.assertEqual(client.request.await_count, 2)
        client.execute.assert_awaited_once()
        self.assertEqual(llm.tool_completion.await_count, 2)
        self.assert_closing_schema(llm)
        self.assertTrue(any("进入预算收尾" in line and "reason=tool_limit" in line for line in logs.output))

    async def test_last_model_step_is_reserved_without_extra_steps(self):
        runtime, llm, client, _ = self.setup_runtime(task_max_steps=2, task_max_tool_calls=20)
        await self.run_task(runtime)
        self.assert_closing_schema(llm)
        client.execute.assert_awaited_once()
        self.assertEqual(llm.tool_completion.await_count, 2)
        self.assertEqual(runtime.progress("Steve")["task"]["model_steps"], 2)

    async def test_partial_budget_finish_has_resumable_budget_reason(self):
        runtime, llm, client, _ = self.setup_runtime()
        llm.tool_completion.side_effect = [{"tool_calls": [call("demo")]}, finish("partial")]
        await self.run_task(runtime)
        lifecycle = runtime.progress("Steve")["task"]["lifecycle"]
        self.assertEqual(lifecycle["stop_reason"], "budget")
        self.assertEqual(lifecycle["resume_policy"], "continue")
        self.assertTrue(lifecycle["effects_settled"])
        client.execute.assert_awaited_once()

    async def test_single_model_step_cannot_start_game_actions(self):
        runtime, llm, client, _ = self.setup_runtime(task_max_steps=1)
        result = await self.run_task(runtime)
        self.assertIn("先停", result["reply"])
        self.assert_closing_schema(llm)
        client.execute.assert_not_awaited()
        self.assertEqual(llm.tool_completion.await_count, 1)

    async def test_forged_actions_skills_replans_and_mixed_batches_never_execute(self):
        forbidden = [
            [call("demo", identity="extra")],
            [call("execute_skill", {"skill": "craft_item", "arguments": {"item_name": "stick"}})],
            [call("update_plan", {"steps": [{"title": "more", "success_criteria": "more"}]})],
            [finish()["tool_calls"][0], call("demo", identity="extra")],
            [finish()["tool_calls"][0], finish()["tool_calls"][0]],
        ]
        for calls in forbidden:
            with self.subTest(calls=[c["function"]["name"] for c in calls]):
                runtime, llm, client, _ = self.setup_runtime()
                skills = AsyncMock()
                skills.registry = create_skill_registry()
                runtime.skill_manager = skills
                llm.tool_completion.side_effect = [{"tool_calls": [call("demo")]}, {"tool_calls": calls}]
                result = await self.run_task(runtime)
                self.assertIn("先停", result["reply"])
                client.execute.assert_awaited_once()
                skills.submit.assert_not_awaited()
                self.assertEqual(llm.tool_completion.await_count, 2)
                self.assertEqual(runtime.progress("Steve")["task"]["plan_version"], 1)

    async def test_malformed_or_text_closing_responses_have_no_retry_or_false_success(self):
        malformed = [None, [], {}, {"content": "已经完成了！"}, {"tool_calls": "bad"},
                     {"tool_calls": []}, {"tool_calls": [None]},
                     {"tool_calls": [{"id": "bad", "type": "function", "function": {
                         "name": "finish_task", "arguments": "{invalid json"}}]},
                     {"tool_calls": [call("finish_task", {"status": "completed"})]}]
        for response in malformed:
            with self.subTest(response=response):
                runtime, llm, client, _ = self.setup_runtime()
                llm.tool_completion.side_effect = [{"tool_calls": [call("demo")]}, response]
                result = await self.run_task(runtime)
                self.assertIn("先停", result["reply"])
                self.assertEqual(runtime.progress("Steve")["task"]["status"], "failed")
                client.execute.assert_awaited_once()
                self.assertEqual(llm.tool_completion.await_count, 2)

    async def test_closing_model_failure_returns_honest_fallback(self):
        runtime, llm, client, _ = self.setup_runtime()
        llm.tool_completion.side_effect = [
            {"tool_calls": [call("demo")]}, LLMError(502, "LLM_UNAVAILABLE", "unavailable")]
        result = await self.run_task(runtime)
        self.assertIn("先停", result["reply"])
        client.execute.assert_awaited_once()
        self.assertEqual(llm.tool_completion.await_count, 2)

    async def test_failed_or_uncertain_last_action_cannot_finish_completed(self):
        for receipt in [
            {"success": False, "tool": "demo", "data": None, "error": {"code": "FAILED"}},
            {"success": True, "tool": "demo", "data": {"status": "uncertain"}, "error": None},
            {"success": False, "tool": "demo", "data": None, "error": {"code": "BOT_NOT_READY"}},
        ]:
            with self.subTest(receipt=receipt):
                runtime, _, client, _ = self.setup_runtime()
                client.execute.return_value = receipt
                result = await self.run_task(runtime)
                self.assertIn("还没确认完成", result["reply"])
                self.assertEqual(runtime.progress("Steve")["task"]["status"], "partial")

    async def test_pending_action_is_not_success_and_is_cancelled(self):
        runtime, _, client, _ = self.setup_runtime()
        client.execute.return_value = {"success": True, "tool": "demo",
                                       "data": {"status": "pending", "taskId": 42}, "error": None}
        result = await self.run_task(runtime)
        self.assertIn("还没确认完成", result["reply"])
        self.assertEqual(runtime.progress("Steve")["task"]["status"], "partial")
        client.cancel.assert_awaited_once()

    async def test_unavailable_or_insufficient_final_snapshot_cannot_confirm_inventory(self):
        for final in (snapshot(), {}, LLMError(503, "NODE_UNAVAILABLE", "offline")):
            with self.subTest(final=final):
                runtime, _, client, planner = self.setup_runtime()
                planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "inventory",
                    "verify_inventory": [{"item": "iron_ingot", "count": 1, "mode": "increase"}]})
                client.request.side_effect = [snapshot(), final]
                result = await self.run_task(runtime)
                self.assertIn("还没确认完成", result["reply"])
                self.assertEqual(runtime.progress("Steve")["task"]["status"], "partial")

    async def test_late_steering_cannot_reopen_game_actions(self):
        runtime, llm, client, _ = self.setup_runtime()
        async def complete(*_args, **_kwargs):
            if llm.tool_completion.await_count == 1:
                return {"tool_calls": [call("demo")]}
            self.assertTrue(runtime.steer("Steve", "换个目标再做一次"))
            return finish()
        llm.tool_completion.side_effect = complete
        result = await self.run_task(runtime)
        self.assertIn("先停", result["reply"])
        client.execute.assert_awaited_once()
        self.assertEqual(llm.tool_completion.await_count, 2)

    async def test_total_timeout_still_interrupts_closing_model(self):
        runtime, llm, client, _ = self.setup_runtime(task_timeout=0.08)
        async def complete(*_args, **_kwargs):
            if llm.tool_completion.await_count == 1:
                return {"tool_calls": [call("demo")]}
            await asyncio.sleep(1)
            return finish()
        llm.tool_completion.side_effect = complete
        result = await self.run_task(runtime)
        self.assertIn("先停", result["reply"])
        client.execute.assert_awaited_once()
        self.assertEqual(llm.tool_completion.await_count, 2)

    async def test_cancel_during_closing_still_cleans_pending_operation(self):
        runtime, llm, client, _ = self.setup_runtime()
        entered = asyncio.Event()
        client.execute.return_value = {"success": True, "tool": "demo",
                                       "data": {"status": "pending", "taskId": 42}, "error": None}
        async def complete(*_args, **_kwargs):
            if llm.tool_completion.await_count == 1:
                return {"tool_calls": [call("demo")]}
            entered.set()
            await asyncio.Event().wait()
        llm.tool_completion.side_effect = complete
        work = asyncio.create_task(self.run_task(runtime))
        await asyncio.wait_for(entered.wait(), 1)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        client.cancel.assert_awaited_once()
        self.assertEqual(runtime.progress("Steve")["task"]["status"], "cancelled")

    async def test_skill_keeps_internal_budget_and_can_finish_at_round_limit(self):
        runtime, llm, client, planner = self.setup_runtime()
        skills = AsyncMock()
        skills.registry = create_skill_registry()
        skills.submit.return_value = {"execution_id": "skill-1", "skill": "craft_item",
            "status": "completed", "success": True, "data": {}, "error": None,
            "verification": {"verified": True}, "steps": [], "calls": 100}
        runtime.skill_manager = skills
        planner.decide.return_value = PlanDecision(mode="direct", outcome={
            "kind": "action", "required_skill": "craft_item"})
        llm.tool_completion.side_effect = [{"tool_calls": [call("execute_skill", {
            "skill": "craft_item", "arguments": {"item_name": "stick", "count": 4}})]}, finish()]
        result = await self.run_task(runtime)
        self.assertEqual(result["reply"], "核对好了。")
        self.assertEqual(skills.submit.call_args.args[0].max_tool_calls, runtime.settings.skill_max_tool_calls)
        self.assertEqual(runtime.progress("Steve")["task"]["tool_calls"], 1)
        client.execute.assert_not_awaited()
        self.assert_closing_schema(llm)

    async def test_memory_turn_and_tool_protocol_close_on_success_and_invalid_finish(self):
        for closing in (finish(), {"tool_calls": [call("finish_task", {"status": "invalid"})]}):
            with self.subTest(closing=closing):
                runtime, llm, _, _ = self.setup_runtime()
                memory = MemoryManager(InMemoryEventStore(), MemoryConfig(), DeterministicSummarizer())
                await memory.startup()
                self.addAsyncCleanup(memory.close)
                memory.record_assistant = AsyncMock(wraps=memory.record_assistant)
                memory.record_tool_result = AsyncMock(wraps=memory.record_tool_result)
                memory.end_turn = AsyncMock(wraps=memory.end_turn)
                runtime.memory = memory
                llm.tool_completion.side_effect = [{"tool_calls": [call("demo")]}, closing]
                await self.run_task(runtime)
                memory.end_turn.assert_awaited_once()
                self.assertTrue(memory.end_turn.call_args.args[0].closed)
                declared = [c["id"] for a in memory.record_assistant.call_args_list for c in a.args[2]]
                settled = [a.args[1] for a in memory.record_tool_result.call_args_list]
                self.assertCountEqual(declared, settled)
                messages = llm.tool_completion.call_args.args[0]
                action_index = next(i for i, m in enumerate(messages) if m.get("tool_calls"))
                self.assertEqual(messages[action_index + 1]["role"], "tool")
                self.assertEqual(messages[action_index + 1]["tool_call_id"], "action")


if __name__ == "__main__":
    unittest.main()
