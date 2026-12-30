import asyncio
import copy
import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import httpx

from app import main
from app.config import load_settings
from app.intent import MessageRequest
from app.llm_client import LLMError
from app.orchestration import AgentRuntime, PlanDecision
from app.orchestration.progress import RuntimeProgress
from app.orchestration.runtime import RuntimeState
from app.tool_loop import ToolCall
from skills.catalog import create_skill_registry


def call(name, arguments):
    return {"tool_calls": [{"id": "call", "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments)}}]}


class ProgressStoreTests(unittest.TestCase):
    def test_skill_counts_exclude_text_steps_and_preserve_original_totals(self):
        store = RuntimeProgress()
        state = RuntimeState(plan=PlanDecision.model_validate({"mode": "plan", "goal": "test", "steps": [
            {"title": "查配方", "success_criteria": "观察"},
            {"title": "做木板", "skill": "craft_item", "success_criteria": "新增", "status": "done"},
            {"title": "放工作台", "success_criteria": "放好"},
            {"title": "做石镐", "skill": "craft_item", "success_criteria": "新增"}]}))
        store.begin("Steve", state)
        state.verified_step_ids.add("step_2")
        view = store.view("Steve")["task"]
        self.assertEqual((view["verified_steps"], view["total_steps"]), (1, 4))
        self.assertEqual((view["verified_skill_steps"], view["total_skill_steps"]), (1, 2))

    def test_text_only_and_direct_plans_have_no_skill_denominator(self):
        store = RuntimeProgress()
        for plan in (PlanDecision(mode="direct"), PlanDecision.model_validate({
            "mode": "plan", "goal": "text", "steps": [{"title": "观察", "success_criteria": "查看"}]})):
            state = RuntimeState(task_decision=plan)
            store.begin("Steve", state)
            task = store.view("Steve")["task"]
            self.assertEqual((task["verified_skill_steps"], task["total_skill_steps"]), (0, 0))

    def test_empty_isolation_and_detached_views(self):
        store = RuntimeProgress()
        state = RuntimeState(goal_text="test")
        store.begin("Steve", state)
        self.assertIsNone(store.view("Alex")["task"])
        view = store.view("sTeVe")
        view["task"]["goal"] = "changed"
        self.assertEqual(store.view("Steve")["task"]["goal"], "test")
        self.assertEqual(state.goal_text, "test")

    def test_model_done_or_restored_steps_require_actual_verification(self):
        store = RuntimeProgress()
        state = RuntimeState(plan=PlanDecision.model_validate({"mode": "plan", "goal": "test", "steps": [
            {"title": "declared done", "success_criteria": "check", "status": "done"}]}))
        store.begin("Steve", state)
        view = store.view("Steve")["task"]
        self.assertEqual(view["verified_steps"], 0)
        self.assertEqual(view["steps"][0]["status"], "unverified")
        state.verified_step_ids.add("step_1")
        self.assertEqual(store.view("Steve")["task"]["verified_steps"], 1)

    def test_terminal_history_bounded_and_old_close_cannot_replace_new_task(self):
        store = RuntimeProgress(recent_limit=2)
        old, new = RuntimeState(), RuntimeState()
        store.begin("Steve", old)
        store.begin("Steve", new)
        store.close("Steve", old)
        self.assertEqual(store.view("Steve")["task"]["task_id"], new.task_id)
        for name in ("Steve", "Alex", "Other"):
            state = new if name == "Steve" else RuntimeState()
            if name != "Steve":
                store.begin(name, state)
            state.task_status = "completed"
            store.close(name, state)
        self.assertIsNone(store.view("Steve")["task"])
        self.assertFalse(store.view("Other")["active"])
        self.assertEqual(store.view("Other")["task"]["status"], "completed")

    def test_credentials_are_not_exposed_and_ended_view_is_immutable(self):
        store = RuntimeProgress(api_key="unit-placeholder")
        state = RuntimeState(goal_text="unit-placeholder")
        store.begin("Steve", state)
        state.task_status = "waiting_player"
        store.close("Steve", state)
        state.task_status = "completed"
        view = store.view("Steve")
        self.assertNotIn("unit-placeholder", json.dumps(view))
        self.assertEqual(view["task"]["status"], "waiting_player")
        self.assertTrue(view["task"]["waiting_for_player"])
        self.assertIsNone(view["task"]["current_operation"])


class RuntimeProgressTests(unittest.IsolatedAsyncioTestCase):
    def setup_runtime(self, **overrides):
        settings = replace(load_settings({}), llm_api_key="unit-placeholder", llm_model="mock",
                           task_timeout=5, **overrides)
        client, llm, planner = AsyncMock(), AsyncMock(), AsyncMock()
        schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
        client.catalog.return_value = ({"inspect_inventory": {
            "name": "inspect_inventory", "description": "read", "parameters": schema, "mutates": False}}, 1)
        client.request.return_value = {"availability": {"player": "available", "inventory": "available"},
                                       "player": {"alive": True, "dimension": "overworld"}, "inventory": []}
        planner.decide.return_value = PlanDecision(mode="direct", outcome={"kind": "query"})
        return AgentRuntime(settings, llm, client, planner=planner), llm, client, planner

    async def test_read_while_model_waits_does_not_start_or_steer_another_turn(self):
        runtime, llm, client, _ = self.setup_runtime()
        entered, release = asyncio.Event(), asyncio.Event()
        async def complete(*_args, **_kwargs):
            entered.set()
            await release.wait()
            return call("finish_task", {"status": "completed", "summary": "查好了。"})
        llm.tool_completion.side_effect = complete
        work = asyncio.create_task(runtime.run(MessageRequest(player="Steve", message="看状态")))
        await asyncio.wait_for(entered.wait(), 1)
        before = (llm.tool_completion.await_count, client.request.await_count, client.execute.await_count)
        for _ in range(5):
            view = runtime.progress("Steve")
            self.assertTrue(view["active"])
            self.assertEqual(view["task"]["phase"], "thinking")
            self.assertIsNone(runtime.progress("Alex")["task"])
        self.assertEqual(before, (llm.tool_completion.await_count, client.request.await_count, client.execute.await_count))
        self.assertEqual(runtime._steering, {})
        release.set()
        await work
        final = runtime.progress("Steve")
        self.assertFalse(final["active"])
        self.assertEqual(final["task"]["status"], "completed")
        self.assertEqual(final["task"]["task_id"], view["task"]["task_id"])

    async def test_active_tool_is_visible_until_its_real_result_arrives(self):
        runtime, llm, client, _ = self.setup_runtime()
        entered, release = asyncio.Event(), asyncio.Event()
        async def execute(*_args, **_kwargs):
            entered.set()
            await release.wait()
            return {"success": True, "data": {"status": "completed"}, "error": None}
        client.execute.side_effect = execute
        llm.tool_completion.side_effect = [call("inspect_inventory", {}),
            call("finish_task", {"status": "completed", "summary": "查好了。"})]
        work = asyncio.create_task(runtime.run(MessageRequest(player="Steve", message="看背包")))
        await asyncio.wait_for(entered.wait(), 1)
        view = runtime.progress("Steve")["task"]
        self.assertEqual(view["current_operation"], {"kind": "tool", "name": "inspect_inventory"})
        self.assertIsNone(view["last_result"])
        release.set()
        await work
        final = runtime.progress("Steve")["task"]
        self.assertIsNone(final["current_operation"])
        self.assertTrue(final["last_result"]["success"])

    async def test_verified_skill_advances_progress_only_after_evidence(self):
        runtime, llm, client, planner = self.setup_runtime()
        before = copy.deepcopy(client.request.return_value)
        after = {**copy.deepcopy(before), "inventory": [{"name": "oak_planks", "count": 4}]}
        planner.decide.return_value = PlanDecision.model_validate({"mode": "plan", "goal": "做木板", "steps": [
            {"title": "制作木板", "skill": "craft_item", "success_criteria": "新增4个",
             "verify_inventory": {"item": "oak_planks", "count": 4, "mode": "increase"}}]})
        skills = AsyncMock()
        skills.registry = create_skill_registry()
        entered, release = asyncio.Event(), asyncio.Event()
        async def submit(*_args, **_kwargs):
            entered.set()
            await release.wait()
            return {"execution_id": "skill1", "skill": "craft_item", "status": "completed", "success": True,
                    "data": {"item_name": "oak_planks"}, "error": None, "calls": 1, "steps": [],
                    "verification": {"verified": True, "before": before, "after": after}}
        skills.submit.side_effect = submit
        runtime.skill_manager = skills
        seen = []
        async def complete(*_args, **_kwargs):
            seen.append(runtime.progress("Steve"))
            if len(seen) == 1:
                return call("execute_skill", {"skill": "craft_item", "arguments": {"item_name": "oak_planks", "count": 4}})
            return call("finish_task", {"status": "completed", "summary": "做好了。"})
        llm.tool_completion.side_effect = complete
        work = asyncio.create_task(runtime.run(MessageRequest(player="Steve", message="制作4个木板")))
        await asyncio.wait_for(entered.wait(), 1)
        active = runtime.progress("Steve")["task"]
        self.assertEqual(active["verified_steps"], 0)
        self.assertEqual(active["current_operation"], {"kind": "skill", "name": "craft_item"})
        release.set()
        await work
        self.assertEqual(seen[1]["task"]["verified_steps"], 1)
        self.assertEqual(seen[1]["task"]["steps"][0]["status"], "done")

    async def test_cancellation_error_and_timeout_close_active_view(self):
        for mode in ("cancel", "timeout", "error"):
            with self.subTest(mode=mode):
                runtime, llm, _, _ = self.setup_runtime()
                runtime.settings = replace(runtime.settings, task_timeout=0.04 if mode == "timeout" else 5)
                entered = asyncio.Event()
                async def complete(*_args, **_kwargs):
                    entered.set()
                    if mode == "error":
                        raise LLMError(502, "LLM_ERROR", "test")
                    await asyncio.Event().wait()
                llm.tool_completion.side_effect = complete
                work = asyncio.create_task(runtime.run(MessageRequest(player="Steve", message="查看状态")))
                await asyncio.wait_for(entered.wait(), 1)
                if mode == "cancel":
                    work.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await work
                elif mode == "error":
                    with self.assertRaises(LLMError):
                        await work
                else:
                    await work
                view = runtime.progress("Steve")
                self.assertFalse(view["active"])
                self.assertEqual(view["task"]["status"], {"cancel": "cancelled", "timeout": "paused", "error": "failed"}[mode])

    async def test_http_progress_is_read_only_and_validates_player(self):
        runtime, llm, node, planner = self.setup_runtime()
        state = RuntimeState(player="Steve", task_status="running")
        runtime._progress.begin("Steve", state)
        with patch.object(main, "runtime", runtime):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as http:
                response = await http.get("/api/agent/runtime/Steve")
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()["data"]["active"])
                unknown = await http.get("/api/agent/runtime/Alex")
                self.assertIsNone(unknown.json()["data"]["task"])
                invalid = await http.get("/api/agent/runtime/a!")
                self.assertEqual(invalid.status_code, 400)
                self.assertFalse(invalid.json()["success"])
        with patch.object(main, "runtime", None):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as http:
                response = await http.get("/api/agent/runtime/Steve")
                self.assertEqual(response.json()["data"], {"enabled": False, "active": False, "task": None})
        llm.tool_completion.assert_not_awaited()
        node.request.assert_not_awaited()
        node.execute.assert_not_awaited()
        planner.decide.assert_not_awaited()

    async def test_plan_revision_clears_old_step_counts(self):
        runtime, _, _, _ = self.setup_runtime()
        state = RuntimeState(player="Steve", plan=PlanDecision.model_validate({
            "mode": "plan", "goal": "old", "steps": [{"title": "old step", "success_criteria": "done", "status": "done"}]}),
            verified_step_ids={"step_1"})
        runtime._progress.begin("Steve", state)
        self.assertEqual(runtime.progress("Steve")["task"]["verified_steps"], 1)
        arguments = {"goal": "new", "steps": [{"title": "new step", "success_criteria": "verify"}]}
        tool_call = ToolCall.model_validate(call("update_plan", arguments)["tool_calls"][0])
        await runtime._update_plan(MessageRequest(player="Steve", message="做新目标"), state, [], None, tool_call, arguments)
        task = runtime.progress("Steve")["task"]
        self.assertEqual(task["verified_steps"], 0)
        self.assertEqual(task["plan_version"], 2)
        self.assertEqual(task["steps"][0]["title"], "new step")

    async def test_unverified_skill_cannot_advance_step_progress(self):
        runtime, llm, _, planner = self.setup_runtime()
        planner.decide.return_value = PlanDecision.model_validate({"mode": "plan", "goal": "制作木板", "steps": [
            {"title": "木板", "skill": "craft_item", "success_criteria": "真实新增"}]})
        skills = AsyncMock()
        skills.registry = create_skill_registry()
        skills.submit.return_value = {"execution_id": "unverified", "skill": "craft_item", "success": True,
            "status": "completed", "verification": {"verified": False}, "data": {}, "steps": [], "calls": 1}
        runtime.skill_manager = skills
        llm.tool_completion.side_effect = [call("execute_skill", {"skill": "craft_item",
            "arguments": {"item_name": "oak_planks", "count": 4}}),
            call("finish_task", {"status": "blocked", "summary": "产物尚未确认。"})]
        await runtime.run(MessageRequest(player="Steve", message="制作木板"))
        task = runtime.progress("Steve")["task"]
        self.assertEqual(task["verified_steps"], 0)
        self.assertNotEqual(task["status"], "completed")
