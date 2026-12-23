import unittest
from unittest.mock import AsyncMock

from app.orchestration import Planner
from app.orchestration.models import PlanDecision
from app.orchestration.tools import execute_skill_tool
from app.llm_client import LLMError
from skills.catalog import create_skill_registry


class PlannerTests(unittest.IsolatedAsyncioTestCase):
    def planner(self, responses):
        llm = AsyncMock()
        llm.plan.side_effect = responses
        return Planner(llm, max_attempts=2), llm

    async def test_direct_decision(self):
        planner, llm = self.planner([{"mode": "direct", "reason": "one action"}])
        decision = await planner.decide([{"role": "user", "content": "hi"}], [])
        self.assertEqual(decision.mode, "direct")
        self.assertEqual(llm.plan.await_count, 1)

    async def test_plan_decision(self):
        planner, _ = self.planner([{
            "mode": "plan", "goal": "做一个工作台",
            "steps": [{"title": "准备木板", "success_criteria": "背包有 4 块木板"},
                      {"title": "合成工作台", "success_criteria": "背包新增工作台"}],
        }])
        decision = await planner.decide([{"role": "user", "content": "做工作台"}], [])
        self.assertEqual(decision.mode, "plan")
        self.assertEqual(len(decision.steps), 2)

    async def test_invalid_plan_falls_back_to_direct(self):
        planner, llm = self.planner([{"mode": "plan"}, {"mode": "plan"}])
        decision = await planner.decide([{"role": "user", "content": "x"}], [])
        self.assertEqual(decision.mode, "direct")
        self.assertEqual(decision.reason, "planner_fallback")
        self.assertEqual(llm.plan.await_count, 2)

    async def test_disabled_planner_is_direct_without_call(self):
        planner, llm = self.planner([])
        planner.enabled = False
        decision = await planner.decide([], [])
        self.assertEqual(decision.mode, "direct")
        self.assertEqual(llm.plan.await_count, 0)

    async def test_skill_names_survive_planner_description_truncation(self):
        planner, llm = self.planner([{"mode": "direct", "reason": "skill"}])
        skills = create_skill_registry().list()
        await planner.decide([], [execute_skill_tool(skills)])
        summary = llm.plan.call_args.args[1][0]
        self.assertEqual(summary["skills"], [skill["name"] for skill in skills])
        self.assertLessEqual(len(summary["description"]), 240)

    async def test_truncated_plan_retries_with_bounded_larger_budget(self):
        error = LLMError(502, "LLM_INVALID_PLAN", "bad plan", diagnostics={"reason": "PLAN_OUTPUT_LIMIT"})
        planner, llm = self.planner([error, {"mode": "direct", "reason": "short"}])
        messages = [{"role": "user", "content": "制作护腿"}]
        result = await planner.decide(messages, [])
        self.assertEqual(result.mode, "direct")
        first, second = llm.plan.await_args_list
        self.assertEqual([first.kwargs["max_tokens"], second.kwargs["max_tokens"]], [1200, 2000])
        self.assertIn("PLAN_OUTPUT_LIMIT", second.args[0][-1]["content"])
        self.assertEqual(len(messages), 1)

    async def test_schema_retry_has_safe_field_paths_without_echoing_invalid_values(self):
        planner, llm = self.planner([{"mode": "plan", "goal": "goal", "steps": [
            {"title": "title", "success_criteria": "criteria", "status": "private-value"}],
            "unit-test-secret": "private-value"}, {"mode": "direct"}])
        with self.assertLogs("minemate.orchestration.planner", level="WARNING") as captured:
            await planner.decide([], [])
        feedback = llm.plan.await_args_list[1].args[0][-1]["content"]
        self.assertIn("steps.0.status", feedback)
        self.assertIn("extra_forbidden", feedback)
        for output in (feedback, "\n".join(captured.output)):
            self.assertNotIn("unit-test-secret", output)
            self.assertNotIn("private-value", output)
        self.assertEqual(llm.plan.await_args_list[1].kwargs["max_tokens"], 1200)

    async def test_repeated_truncation_still_stops_at_attempt_limit(self):
        error = LLMError(502, "LLM_INVALID_PLAN", "truncated", diagnostics={"reason": "PLAN_OUTPUT_LIMIT"})
        planner, llm = self.planner([error, error])
        result = await planner.decide([], [])
        self.assertEqual(result.reason, "planner_fallback")
        self.assertEqual(llm.plan.await_count, 2)
