"""Active-turn compression preserves protocol, user constraints and evidence."""
import copy
import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock

from app.config import load_settings
from app.intent import MessageRequest
from app.memory import DeterministicSummarizer, InMemoryEventStore, MemoryConfig, MemoryManager
from app.orchestration import AgentRuntime, PlanDecision
from app.orchestration.context import ActiveContext, STATE_PREFIX, SUMMARY_PREFIX
from app.orchestration.runtime import RuntimeState


def batch(identity, result=None, *, name="inspect_inventory", arguments=None):
    return [
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": identity, "type": "function", "function": {
                "name": name, "arguments": json.dumps(arguments if arguments is not None else {"target": identity})}}]},
        {"role": "tool", "tool_call_id": identity, "content": json.dumps(result or {
            "success": True, "tool": name,
            "data": {"status": "completed", "count": 3, "details": "x" * 8000}, "error": None})},
    ]


def paired(test, messages):
    pending = set()
    for message in messages:
        if message.get("tool_calls"):
            test.assertFalse(pending)
            pending = {call["id"] for call in message["tool_calls"]}
        elif message["role"] == "tool":
            test.assertIn(message["tool_call_id"], pending)
            pending.remove(message["tool_call_id"])
        else:
            test.assertFalse(pending)
    test.assertFalse(pending)


class ContextTests(unittest.TestCase):
    def messages(self):
        return [{"role": "system", "content": "system rules"},
                {"role": "user", "content": "只用背包材料，不要挖矿。"}] + [
                    message for i in range(7) for message in batch(f"call-{i}")]

    def context(self, **overrides):
        return ActiveContext(prefix_size=2, threshold_tokens=10000, output_reserve=100, **overrides)

    def test_compression_preserves_recent_protocol_and_exact_arguments(self):
        messages = self.messages()
        prefix, recent = copy.deepcopy(messages[:2]), copy.deepcopy(messages[-8:])
        context = self.context()
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            model = context.prepare(messages, [], {"task_id": "test", "original_goal": "不要挖矿"})
        self.assertEqual(messages[:2], prefix)
        self.assertEqual(model[-9:-1], recent)
        self.assertTrue(model[-1]["content"].startswith(STATE_PREFIX))
        self.assertEqual(context.compacted_batches, 3)
        receipts = [json.loads(m["content"][len(SUMMARY_PREFIX):])["receipts"][0]
                    for m in model if str(m.get("content")).startswith(SUMMARY_PREFIX)]
        self.assertEqual([r["call_id"] for r in receipts], ["call-0", "call-1", "call-2"])
        self.assertEqual(receipts[0]["function"]["arguments"], '{"target": "call-0"}')
        self.assertTrue(receipts[0]["result"]["_context_truncated"])
        self.assertTrue(any("活动上下文已压缩" in line for line in logs.output))
        self.assertNotIn("xxxxxxxx", str(logs.output))
        paired(self, model)

    def test_failures_pending_uncertain_and_nested_errors_stay_verbatim(self):
        for result in (
            {"success": False, "data": None, "error": {"code": "NO_PATH"}},
            {"success": True, "data": {"status": "pending", "taskId": 91}},
            {"success": True, "data": {"status": "uncertain"}},
            {"success": True, "data": {"status": "partial"}},
            {"success": True, "data": {"status": "new_unrecognized_state"}},
            {"success": True, "data": {"status": "completed", "verification": {"verified": False}}},
            {"success": True, "data": {"status": "completed", "steps": [{"error": {"code": "TIMEOUT"}}]}},
        ):
            with self.subTest(result=result):
                messages = self.messages()
                original = batch("pinned", result)
                messages[2:2] = copy.deepcopy(original)
                model = self.context().prepare(messages, [], {"task_id": "test"})
                for message in original:
                    self.assertIn(message, model)
                paired(self, model)

    def test_all_user_steering_and_hints_remain_in_order(self):
        messages = self.messages()
        steering = {"role": "user", "content": "[玩家插话] 不要再制作，先停下。"}
        messages.insert(4, steering)
        model = self.context().prepare(messages, [], {"task_id": "test"})
        self.assertIn(steering, model)
        self.assertGreater(model.index(steering), 2)
        paired(self, model)

    def test_partial_or_invalid_batches_are_never_summarized(self):
        for broken in (batch("broken")[:1], [batch("broken")[0], batch("wrong")[1]],
                       batch("broken", {"success": True}) + [batch("duplicate")[1]],
                       [batch("broken")[0], {"role": "tool", "tool_call_id": "broken", "content": "invalid"}]):
            messages = self.messages()
            messages[2:2] = copy.deepcopy(broken)
            model = self.context().prepare(messages, [], {})
            for message in broken:
                self.assertIn(message, model)

    def test_state_is_refreshed_and_summaries_are_not_repeated(self):
        messages = self.messages()
        context = self.context()
        context.prepare(messages, [], {"task_id": "test", "plan_version": 1})
        messages.extend(batch("next"))
        model = context.prepare(messages, [], {"task_id": "test", "plan_version": 2})
        headers = [m for m in model if str(m.get("content")).startswith(STATE_PREFIX)]
        self.assertEqual(len(headers), 1)
        self.assertIn('"plan_version": 2', headers[0]["content"])
        self.assertEqual(context.compacted_batches, 4)
        all_ids = []
        for message in model:
            if str(message.get("content")).startswith(SUMMARY_PREFIX):
                all_ids.extend(r["call_id"] for r in json.loads(message["content"][len(SUMMARY_PREFIX):])["receipts"])
            elif message.get("tool_calls"):
                all_ids.extend(c["id"] for c in message["tool_calls"])
        self.assertEqual(len(all_ids), len(set(all_ids)))
        self.assertEqual(len(all_ids), 8)
        paired(self, model)

    def test_refreshed_state_follows_old_plan_and_keeps_pending_steering(self):
        messages = self.messages()
        messages.insert(6, {"role": "user", "content": "[当前计划] 旧的计划"})
        messages.append({"role": "user", "content": "[玩家插话] 改做木剑"})
        state = {"plan_version": 2, "steering_pending": True, "plan": {"goal": "尚未更新"}}
        model = self.context().prepare(messages, [], state)
        self.assertTrue(model[-1]["content"].startswith(STATE_PREFIX))
        self.assertIn('"steering_pending": true', model[-1]["content"])
        self.assertIn("玩家最新插话优先", model[-1]["content"])
        self.assertEqual(model[-2]["content"], "[玩家插话] 改做木剑")
        paired(self, model)

    def test_disabled_or_under_budget_is_unchanged(self):
        for context in (self.context(enabled=False), ActiveContext(2, 100000, 100)):
            messages = self.messages()
            before = copy.deepcopy(messages)
            self.assertIs(context.prepare(messages, [], {}), messages)
            self.assertEqual(messages, before)

    def test_output_reserve_and_tool_schema_count_toward_threshold(self):
        messages = self.messages()
        context = ActiveContext(2, 100000, 100000)
        context.prepare(messages, [{"schema": "x" * 1000}], {})
        self.assertEqual(context.compacted_batches, 6)

    def test_latest_large_failure_remains_even_over_budget(self):
        messages = self.messages()[:2] + batch("timeout", {
            "success": False, "data": {"details": "x" * 50000}, "error": {"code": "TIMEOUT"}})
        before = copy.deepcopy(messages)
        context = self.context()
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            context.prepare(messages, [], {})
        self.assertEqual(messages, before)
        self.assertIn("上下文仍超过压缩阈值", str(logs.output))


    def test_skill_receipt_keeps_parameters_and_marks_omitted_observations(self):
        result = {"success": True, "tool": "execute_skill", "error": None, "data": {
            "status": "completed", "skill": "craft_item", "execution_id": "craft-42",
            "data": {"item_name": "iron_chestplate", "actualIncrease": 1},
            "verification": {"verified": True, "before": {"inventory": [
                {"name": "iron_ingot", "count": 8}]}, "after": {"inventory": [
                {"name": "iron_chestplate", "count": 1}]}},
            "steps": [{"tool": "inspect_inventory", "result": {"success": True,
                       "data": {"inventory": [{"name": "stone", "count": 64}] * 40}}}] * 30}}
        args = {"skill": "craft_item", "arguments": {"item_name": "iron_chestplate", "count": 1}}
        messages = self.messages()
        messages[2:4] = batch("craft-42", result, name="execute_skill", arguments=args)
        model = self.context().prepare(messages, [], {})
        summary = next(m["content"] for m in model if str(m.get("content")).startswith(SUMMARY_PREFIX))
        receipt = json.loads(summary[len(SUMMARY_PREFIX):])["receipts"][0]
        self.assertEqual(json.loads(receipt["function"]["arguments"]), args)
        historical = receipt["result"]["historical_observation"]
        self.assertTrue(receipt["result"]["_context_truncated"])
        self.assertEqual(historical["data"]["data"]["actualIncrease"], 1)
        self.assertTrue(historical["data"]["verification"]["verified"])
        self.assertEqual(historical["data"]["execution_id"], "craft-42")

    def test_small_receipts_are_not_expanded_into_larger_summaries(self):
        messages = self.messages()[:2] + [m for i in range(6) for m in batch(str(i), {"success": True})]
        before = copy.deepcopy(messages)
        context = ActiveContext(2, 10, 100)
        context.prepare(messages, [], {})
        self.assertEqual(messages, before)
        self.assertEqual(context.compacted_batches, 0)

    def test_estimated_budget_logs_once_without_reporting_execution_failure(self):
        messages = self.messages()[:2] + batch("recent")
        context = ActiveContext(2, 1000, 100, window_tokens=10000)
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            context.prepare(messages, [], {})
        self.assertTrue(all(record.levelno == 20 for record in logs.records))
        messages.extend(batch("large", {"success": False, "error": {"code": "TIMEOUT"},
                                         "data": {"detail": "x" * 50000}}))
        with self.assertLogs("minemate.orchestration", level="INFO") as later:
            context.prepare(messages, [], {})
        self.assertTrue(all(record.levelno == 20 for record in later.records))
        self.assertFalse(any("仍超过压缩阈值" in line for line in later.output))

    def test_large_successes_reduce_retention_but_keep_latest_batch(self):
        messages = self.messages()
        latest = copy.deepcopy(messages[-2:])
        context = ActiveContext(2, 4000, 100, window_tokens=10000)
        model = context.prepare(messages, [], {})
        self.assertGreater(context.compacted_batches, 3)
        self.assertEqual(model[-3:-1], latest)
        paired(self, model)


class RuntimeContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_runtime_compacts_without_mutating_events_or_passing_false_completion(self):
        settings = replace(load_settings({}), llm_api_key="unit-placeholder", llm_model="mock",
                           task_timeout=10, task_max_steps=12, task_max_tool_calls=12,
                           memory_context_window=4096)
        store = InMemoryEventStore()
        memory = MemoryManager(store, MemoryConfig(auto_compact=False), DeterministicSummarizer())
        await memory.startup()
        self.addAsyncCleanup(memory.close)
        schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
        client, llm, planner = AsyncMock(), AsyncMock(), AsyncMock()
        client.catalog.return_value = ({"inspect_inventory": {
            "name": "inspect_inventory", "description": "inventory", "parameters": schema, "mutates": False}}, 1)
        world = {"availability": {"player": "available", "inventory": "available"},
                 "player": {"alive": True, "dimension": "overworld"}, "inventory": []}
        client.request.return_value = world
        client.execute.return_value = {"success": True, "tool": "inspect_inventory",
                                       "data": {"status": "completed", "details": "original-receipt-" * 400}, "error": None}
        planner.decide.return_value = PlanDecision.model_validate({"mode": "direct", "outcome": {
            "kind": "inventory", "verify_inventory": [{"item": "iron_chestplate", "count": 1, "mode": "increase"}]}})
        runtime = AgentRuntime(settings, llm, client, memory=memory, planner=planner)
        async def query(*_args, **_kwargs):
            # Inject after a query has executed, so this compaction test keeps
            # seven real receipts. In-flight model steering is tested separately.
            if client.execute.await_count == 6:
                runtime.steer("Steve", "只能用已有材料，不要采集。")
            return client.execute.return_value
        client.execute.side_effect = query
        seen = []
        async def answer(messages, *_args, **_kwargs):
            seen.append(copy.deepcopy(messages))
            if len(seen) < 8:
                return {"tool_calls": batch(f"query-{len(seen)}", arguments={})[0]["tool_calls"]}
            return {"tool_calls": batch("finish", name="finish_task", arguments={
                "status": "completed", "summary": "做好了。"})[0]["tool_calls"]}
        llm.tool_completion.side_effect = answer
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await runtime.run(MessageRequest(player="Steve", message="用已有材料制作铁胸甲，不要采集。"))
        self.assertTrue(any("活动上下文已压缩" in line for line in logs.output))
        self.assertTrue(any(str(m.get("content")).startswith(SUMMARY_PREFIX) for m in seen[-1]))
        self.assertTrue(any("只能用已有材料，不要采集" in str(m.get("content")) for m in seen[-1]))
        header = next(m["content"] for m in seen[-1] if str(m.get("content")).startswith(STATE_PREFIX))
        self.assertIn('"initial_inventory": []', header)
        self.assertIn('"plan_version": 1', header)
        self.assertIn("还没确认完成", result["reply"])
        self.assertEqual(client.execute.await_count, 7)
        self.assertEqual(llm.tool_completion.await_count, 8)
        self.assertEqual(client.request.await_count, 2)  # initial + real final verification
        for messages in seen:
            paired(self, messages)
        events = store.load_events(store.latest_session("Steve").id)
        receipts = [e for e in events if e.type.value == "tool/result" and e.data.get("tool") == "inspect_inventory"]
        self.assertEqual(len(receipts), 7)
        self.assertTrue(all(e.data["result"] == client.execute.return_value for e in receipts))

    def test_state_includes_updated_plan_pending_and_original_baseline(self):
        runtime = AgentRuntime(load_settings({}), AsyncMock(), AsyncMock())
        state = RuntimeState(goal_text="原始目标和约束", plan_version=2)
        state.plan = PlanDecision.model_validate({"mode": "plan", "goal": "新计划", "steps": [
            {"title": "已做", "success_criteria": "核验", "status": "done"},
            {"title": "未做", "success_criteria": "核验"}]})
        state.evidence.initial = {"inventory": [{"name": "iron_ingot", "count": 4}], "player": {"dimension": "overworld"}}
        state.uncertain.add("request-1")
        state.pending_task = 42
        state.blocked_skills = {"craft_item": "TIMEOUT"}
        before = copy.deepcopy(state)
        context = runtime._context_state(state)
        self.assertEqual(context["original_goal"], "原始目标和约束")
        self.assertEqual(context["initial_inventory"][0]["count"], 4)
        self.assertEqual(context["plan"]["steps"][0]["status"], "done")
        self.assertEqual(context["plan"]["steps"][1]["status"], "pending")
        self.assertEqual(context["pending_task"], 42)
        self.assertEqual(context["uncertain_requests"], ["request-1"])
        self.assertEqual(state, before)
