"""One control policy across cancellation, steering, restart and budgets."""
import asyncio
import copy
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from app import main
from app.intent import MessageRequest
from app.llm_client import LLMError
from app.orchestration.execution_ledger import begin_operation, reconcile_craft
from app.orchestration.lifecycle import resume_policy, unknown_effects
from app.orchestration.progress import RuntimeProgress
from app.orchestration.runtime import AgentRuntime, RuntimeState
import test_runtime as runtime_fixture
import test_task_resume as resume_fixture


class ControlPolicyTests(unittest.TestCase):
    def test_cancelled_and_timed_out_nested_receipts_never_certify_settlement(self):
        for result in ({"data": {"status": "cancelled"}}, {"error": {"code": "CANCELLED"}},
                       {"error": {"code": "TASK_TIMEOUT"}}):
            self.assertTrue(unknown_effects(result))
            self.assertTrue(unknown_effects({"data": {"steps": [{"result": result}]}}))
        self.assertFalse(unknown_effects({"success": False, "error": {"code": "BOT_NOT_READY"}}))

    def test_unsettled_ledger_overrides_cleared_transient_flags_for_every_stop(self):
        for kind in ("tool", "skill"):
            for status in ("dispatching", "submitted", "unknown"):
                for reason in ("waiting_player", "partial", "budget", "model_error", "completed"):
                    state = RuntimeState(operation_ledger=[{"operation_id": "inflight", "kind": kind, "status": status}])
                    state.evidence.goal.kind = "action"
                    AgentRuntime._stop_lifecycle(None, state, reason)
                    self.assertEqual(state.lifecycle.state, "needs_inspection")
                    self.assertFalse(state.lifecycle.effects_settled)
                    self.assertEqual(state.lifecycle.resume_policy, "inspect")

    def test_cancellation_closes_authorization_even_when_ledger_is_unknown(self):
        state = RuntimeState(operation_ledger=[begin_operation("old", "skill", "craft_item", {})])
        state.evidence.goal.kind = "action"
        AgentRuntime._stop_lifecycle(None, state, "cancelled")
        self.assertEqual(state.lifecycle.state, "cancelled")
        self.assertFalse(state.lifecycle.effects_settled)
        self.assertEqual(state.lifecycle.resume_policy, "none")
        self.assertEqual(resume_policy({"lifecycle": state.lifecycle.model_dump()}), "none")

    def test_progress_does_not_hide_unsettled_effects_after_cleanup(self):
        for effect, ledger in ((True, []), (False, [begin_operation("old", "tool", "place_block", {})])):
            state = RuntimeState(effects_unsettled=effect, operation_ledger=ledger)
            store = RuntimeProgress()
            store.begin("Steve", state)
            self.assertTrue(store.view("Steve")["task"]["uncertain"])
            store.close("Steve", state)
            self.assertTrue(store.view("Steve")["task"]["uncertain"])

    def test_strict_craft_confirmation_settles_only_its_receipt_and_keeps_failed_skill_history(self):
        original = {"kind": "skill", "name": "craft_item", "operation_id": "craft", "status": "unknown",
                    "node_request_ids": ["actual-craft"], "evidence": {"success": False, "requires_inspection": True}}
        unrelated = {"kind": "skill", "operation_id": "other", "status": "unknown", "node_request_ids": ["other-node"]}
        proof = {"request_id": "actual-craft", "item_name": "oak_planks", "before_count": 0, "current_count": 8, "expected": 8}
        resolved = reconcile_craft(original, proof, preserve_skill_failure=True)
        self.assertEqual(resolved["status"], "failed")
        self.assertFalse(resolved["evidence"]["success"])
        self.assertFalse(resolved["evidence"]["skill_completed"])
        self.assertTrue(resolved["evidence"]["effects_settled"])
        self.assertEqual(reconcile_craft(unrelated, proof, preserve_skill_failure=True), unrelated)
        self.assertEqual(original["status"], "unknown")


class RuntimeControlTests(unittest.IsolatedAsyncioTestCase):
    runtime = runtime_fixture.RuntimeTests.runtime

    async def test_same_player_cannot_start_another_turn_even_after_steering_is_sealed(self):
        runtime, llm, client = self.runtime()
        entered, release = asyncio.Event(), asyncio.Event()
        async def model(*_args, **_kwargs):
            entered.set()
            await release.wait()
            return {"tool_calls": [runtime_fixture.finish_call("检查完成。", status="partial")]}
        llm.tool_completion.side_effect = model
        first = asyncio.create_task(runtime.run(MessageRequest(player="Steve", message="检查")))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            runtime._active.pop("steve")  # finish seals steering before final persistence/cleanup.
            with self.assertRaises(LLMError) as error:
                await runtime.run(MessageRequest(player="steve", message="另一任务"))
            self.assertEqual(error.exception.code, "PLAYER_BUSY")
            self.assertEqual(llm.tool_completion.await_count, 1)
        finally:
            release.set()
            await first
        llm.tool_completion.side_effect = None
        llm.tool_completion.return_value = {"tool_calls": [runtime_fixture.finish_call("新任务。", status="partial")]}
        self.assertEqual((await runtime.run(MessageRequest(player="Steve", message="新任务")))["reply"], "新任务。")
        self.assertFalse(runtime._inbox_locks)

    async def test_steering_during_model_wait_discards_old_action_before_dispatch(self):
        runtime, llm, client = self.runtime()
        entered, release = asyncio.Event(), asyncio.Event()
        seen = []
        async def model(messages, *_args, **_kwargs):
            seen.append(copy.deepcopy(messages))
            if len(seen) == 1:
                entered.set()
                await release.wait()
                return {"tool_calls": [runtime_fixture.tool_call("demo", identity="stale")]}
            return {"tool_calls": [runtime_fixture.finish_call("好，先等一下。", status="partial")]}
        llm.tool_completion.side_effect = model
        first = asyncio.create_task(runtime.run(MessageRequest(player="Steve", message="做旧目标")))
        await asyncio.wait_for(entered.wait(), 2)
        ack = await runtime.accept_steering(MessageRequest(player="Steve", message="改目标，先别操作"))
        self.assertTrue(ack["accepted"])
        release.set()
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            await first
        self.assertTrue(any("插话使旧决策失效" in line for line in logs.output))
        self.assertTrue(any("先别操作" in str(m.get("content", "")) for m in seen[1]))
        client.execute.assert_not_awaited()

    async def test_steering_waits_for_current_tool_settlement_and_does_not_repeat_it(self):
        runtime, llm, client = self.runtime()
        entered, release = asyncio.Event(), asyncio.Event()
        async def execute(*_args, **_kwargs):
            entered.set()
            await release.wait()
            return {"success": True, "tool": "demo", "data": {"status": "completed"}, "error": None}
        client.execute.side_effect = execute
        llm.tool_completion.side_effect = [{"tool_calls": [runtime_fixture.tool_call("demo")]},
            {"tool_calls": [runtime_fixture.finish_call("先停下。", status="partial")]}]
        first = asyncio.create_task(runtime.run(MessageRequest(player="Steve", message="旧任务")))
        await asyncio.wait_for(entered.wait(), 2)
        self.assertTrue(runtime.steer("Steve", "换个目标"))
        self.assertEqual(llm.tool_completion.await_count, 1)
        release.set()
        await first
        client.execute.assert_awaited_once()
        self.assertTrue(any("换个目标" in str(m.get("content", "")) for m in llm.tool_completion.await_args.args[0]))

    async def test_steering_cannot_bypass_last_model_budget_or_add_an_action(self):
        runtime, llm, client = self.runtime(task_max_steps=2)
        async def model(*_args, **_kwargs):
            runtime.steer("Steve", "换目标再挖一次")
            return {"tool_calls": [runtime_fixture.tool_call("demo")]}
        llm.tool_completion.side_effect = model
        result = await runtime.run(MessageRequest(player="Steve", message="旧目标"))
        client.execute.assert_not_awaited()
        self.assertLessEqual(llm.tool_completion.await_count, 2)
        self.assertIn("先停", result["reply"])

    async def test_disconnect_detection_cancels_http_worker_and_waits_for_cleanup(self):
        entered, cleaned = asyncio.Event(), asyncio.Event()
        class Handler:
            async def handle(self, _request):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaned.set()
        transport = AsyncMock()
        async def disconnected():
            await entered.wait()
            return True
        transport.is_disconnected.side_effect = disconnected
        with patch.object(main, "message_handler", Handler()):
            response = await main.agent_message(MessageRequest(player="Steve", message="旧任务"), transport)
        self.assertEqual(response.status_code, 499)
        self.assertTrue(cleaned.is_set())

    async def test_cancelled_tool_cannot_be_retried_in_the_same_round(self):
        runtime, llm, client = self.runtime()
        client.execute.return_value = {"success": False, "tool": "demo", "data": {"status": "cancelled"},
                                       "error": {"code": "CANCELLED"}}
        llm.tool_completion.side_effect = [{"tool_calls": [runtime_fixture.tool_call("demo", identity="first")]},
            {"tool_calls": [runtime_fixture.tool_call("demo", identity="retry")]},
            {"tool_calls": [runtime_fixture.finish_call("需要核对。", status="partial")]}]
        await runtime.run(MessageRequest(player="Steve", message="旧任务"))
        client.execute.assert_awaited_once()
        self.assertEqual(runtime.progress("Steve")["task"]["lifecycle"]["state"], "needs_inspection")

    async def test_nested_unknown_skill_cannot_retry_or_clear_barrier_with_a_later_read(self):
        runtime, _, _ = self.runtime()
        state = RuntimeState()
        raw = {"success": False, "data": {"skill": "craft_item", "status": "failed", "steps": [
            {"result": {"success": False, "data": {"status": "cancelled"}, "error": {"code": "CANCELLED"}}}]},
            "error": {"code": "SKILL_FAILED"}}
        await runtime._observe(state, raw, "execute_skill", "original")
        self.assertIn("original", state.uncertain)
        self.assertIn("craft_item", state.blocked_skills)
        await runtime._observe(state, {"success": True, "data": {"status": "completed"}, "error": None}, "inspect_inventory", "read")
        self.assertIn("original", state.uncertain)
        self.assertTrue(state.effects_unsettled)

    async def test_direct_runtime_admission_stays_closed_until_memory_cleanup_finishes(self):
        runtime, llm, client = self.runtime()
        entered, release = asyncio.Event(), asyncio.Event()
        runtime._initial_messages = AsyncMock(return_value=(SimpleNamespace(closed=False), []))
        async def close(*_args, **_kwargs):
            entered.set()
            await release.wait()
        runtime._end_memory = close
        llm.tool_completion.side_effect = LLMError(502, "LLM_UNAVAILABLE", "mock")
        task = asyncio.create_task(runtime.run(MessageRequest(player="Steve", message="旧任务")))
        await asyncio.wait_for(entered.wait(), 2)
        with self.assertRaises(LLMError) as error:
            await runtime.run(MessageRequest(player="Steve", message="新任务"))
        self.assertEqual(error.exception.code, "PLAYER_BUSY")
        release.set()
        with self.assertRaises(LLMError):
            await task
        self.assertFalse(runtime._inbox_locks)
        self.assertFalse(runtime._turns)

    async def test_completed_reply_is_rejected_if_only_the_durable_ledger_retains_unknown(self):
        runtime, llm, client = self.runtime()
        async def model(*_args, **_kwargs):
            state = runtime._progress._active["steve"].state
            state.operation_ledger = [begin_operation("orphaned-dispatch", "tool", "place_block", {})]
            self.assertFalse(state.effects_unsettled)
            return {"tool_calls": [runtime_fixture.finish_call("全部完成。") ]}
        llm.tool_completion.side_effect = model
        result = await runtime.run(MessageRequest(player="Steve", message="查看情况"))
        self.assertIn("尚未确认", result["reply"])
        self.assertEqual(runtime.progress("Steve")["task"]["status"], "partial")
        self.assertEqual(runtime.progress("Steve")["task"]["lifecycle"]["state"], "needs_inspection")
        client.execute.assert_not_awaited()


class PersistentControlTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = resume_fixture.TaskResumeTests.asyncSetUp
    make_runtime = resume_fixture.TaskResumeTests.make_runtime

    async def test_cancelled_skill_cannot_be_resumed_as_known_failure_after_restart(self):
        self.skills.submit.side_effect = None
        self.skills.submit.return_value = {"execution_id": "cancelled", "skill": "craft_item", "success": False,
            "status": "cancelled", "error": {"code": "CANCELLED"}, "data": {}, "verification": None, "steps": [], "calls": 1}
        self.llm.tool_completion.side_effect = [resume_fixture.response("execute_skill", {"skill": "craft_item",
            "arguments": {"item_name": "iron_chestplate", "count": 1}}, "skill"),
            resume_fixture.response("finish_task", {"status": "partial", "summary": "请先检查现场。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="制作铁胸甲"))
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["state"], "needs_inspection")
        self.assertEqual(saved["operation_ledger"][0]["status"], "unknown")
        self.runtime = self.make_runtime()
        self.llm.tool_completion.reset_mock(side_effect=True)
        with self.assertRaises(LLMError):
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.skills.submit.assert_awaited_once()
        self.llm.tool_completion.assert_not_awaited()

    async def test_explicit_cancellation_during_model_wait_closes_old_authorization(self):
        entered = asyncio.Event()
        async def model(*_args, **_kwargs):
            entered.set()
            await asyncio.Event().wait()
        self.llm.tool_completion.side_effect = model
        first = asyncio.create_task(self.runtime.run(MessageRequest(player="Steve", message="制作铁胸甲")))
        await asyncio.wait_for(entered.wait(), 2)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["state"], "cancelled")
        self.assertEqual(saved["lifecycle"]["resume_policy"], "none")
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player="Steve", message="继续"))
        self.assertEqual(error.exception.code, "RESUME_NOT_ALLOWED")
        self.skills.submit.assert_not_awaited()

    async def test_validation_like_error_after_submission_is_not_safe_to_retry(self):
        self.skills.submit.side_effect = LLMError(422, "INVALID_SKILL_ARGUMENT", "late error")
        payload = {"skill": "craft_item", "arguments": {"item_name": "iron_chestplate", "count": 1}}
        self.llm.tool_completion.side_effect = [resume_fixture.response("execute_skill", payload, "first"),
            resume_fixture.response("execute_skill", payload, "retry"),
            resume_fixture.response("finish_task", {"status": "partial", "summary": "需要核对。"}, "wait")]
        await self.runtime.run(MessageRequest(player="Steve", message="制作铁胸甲"))
        self.skills.submit.assert_awaited_once()
        saved = await self.memory.latest_task_checkpoint("Steve")
        self.assertEqual(saved["lifecycle"]["state"], "needs_inspection")
