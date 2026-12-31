import unittest
from unittest.mock import AsyncMock

from app.orchestration import Planner
from app.orchestration.models import PlanDecision, PlanStep
from app.orchestration.tools import execute_skill_tool
from app.llm_client import LLMError, PLAN_INITIAL_TOKENS, PLAN_MAX_TOKENS
from app.orchestration.prompts import planner_system
import json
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

    async def test_table_review_preserves_carried_table_and_other_final_counts(self):
        tool = {"item": "wooden_pickaxe", "count": 1, "mode": "increase"}
        table = {"item": "crafting_table", "count": 1, "mode": "increase"}
        def plan(*items):
            return {"mode": "plan", "goal": "制作", "steps": [
                {"title": "合成工作台", "success_criteria": "制作时新增", "verify_inventory": table},
                {"title": "合成工具", "success_criteria": "工具入包"}],
                "outcome": {"kind": "inventory", "verify_inventory": list(items)}}
        for response, expected in [(plan(tool), [tool]), (plan(tool, table), [tool, table]),
                                   (plan(table), [tool, table]), ({"mode": "plan"}, [tool, table])]:
            planner, llm = self.planner([plan(tool, table), response])
            decision = await planner.decide([], [])
            self.assertEqual(llm.plan.await_count, 2)
            self.assertIn("最终背包验收", llm.plan.await_args.args[0][-1]["content"])
            draft = llm.plan.await_args.args[0][-2]
            self.assertEqual(draft["role"], "assistant")
            self.assertEqual(json.loads(draft["content"])["outcome"]["verify_inventory"], [tool, table])
            self.assertEqual([c.model_dump() for c in decision.outcome.verify_inventory], expected)
        planner, llm = self.planner([plan(table)])
        await planner.decide([], [])
        self.assertEqual(llm.plan.await_count, 1)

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

    async def test_retry_lists_registered_skills_without_repeating_model_text(self):
        planner, llm = self.planner([
            {"mode": "direct", "outcome": {"required_skill": "private_wrong_name"}},
            {"mode": "direct", "outcome": {"required_skill": "build_house"}},
        ])
        decision = await planner.decide([], [execute_skill_tool(create_skill_registry().list())])
        self.assertEqual(decision.outcome.required_skill, "build_house")
        feedback = llm.plan.await_args_list[1].args[0][-1]["content"]
        self.assertIn("PLAN_UNKNOWN_SKILL", feedback)
        self.assertIn("build_house", feedback)
        self.assertNotIn("private_wrong_name", feedback)

    async def test_truncated_plan_retries_with_bounded_larger_budget(self):
        error = LLMError(502, "LLM_INVALID_PLAN", "bad plan", diagnostics={"reason": "PLAN_OUTPUT_LIMIT"})
        planner, llm = self.planner([error, {"mode": "direct", "reason": "short"}])
        messages = [{"role": "user", "content": "制作护腿"}]
        result = await planner.decide(messages, [])
        self.assertEqual(result.mode, "direct")
        first, second = llm.plan.await_args_list
        self.assertEqual([first.kwargs["max_tokens"], second.kwargs["max_tokens"]],
                         [PLAN_INITIAL_TOKENS, PLAN_MAX_TOKENS])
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
        self.assertEqual(llm.plan.await_args_list[1].kwargs["max_tokens"], PLAN_INITIAL_TOKENS)

    async def test_prompt_contains_actual_nested_schema_and_distinct_inventory_shapes(self):
        planner, llm = self.planner([{"mode": "direct"}])
        await planner.decide([], [])
        prompt = llm.plan.call_args.kwargs["system_prompt"]
        schema = json.dumps(PlanDecision.model_json_schema(), ensure_ascii=False, separators=(",", ":"))
        self.assertIn(schema, prompt)
        self.assertEqual(prompt, planner_system([]))
        self.assertIn("outcome.verify_inventory 是对象列表", prompt)
        self.assertIn("verify_inventory 是单个对象或 null", prompt)
        self.assertIn("不会递归制作木板、木棍等中间物", prompt)
        self.assertIn("逐项检查缺失原料的配方", prompt)
        self.assertIn("N是本次加工量", prompt)
        self.assertIn("按目标最少消耗并保留余料", prompt)

    def test_execute_skill_description_explains_intermediate_crafting_boundary(self):
        definitions = create_skill_registry().list()
        description = execute_skill_tool(definitions)["function"]["description"]
        self.assertIn("不递归制作中间物", description)
        self.assertIn("逐个独立调用craft_item", description)
        self.assertIn("不可加工的原始材料", description)

    async def test_wrong_nested_shapes_remain_rejected_and_retry_names_fields(self):
        bad = {"mode": "plan", "goal": "制作成品", "steps": [{
            "title": "制作", "success_criteria": "新增", "required_skill": "craft_item",
            "verify_inventory": [{"item": "stone_pickaxe", "count": 1, "mode": "increase"}]}]}
        planner, llm = self.planner([bad, {"mode": "direct"}])
        decision = await planner.decide([], [])
        self.assertEqual(decision.mode, "direct")
        feedback = llm.plan.await_args_list[1].args[0][-1]["content"]
        self.assertIn("steps.0.verify_inventory", feedback)
        self.assertIn("steps.0.required_skill", feedback)
        self.assertIn("model_type", feedback)
        self.assertIn("extra_forbidden", feedback)

    def test_plan_steps_get_stable_serial_dependencies_when_omitted(self):
        plan = PlanDecision.model_validate({
            "mode": "plan", "goal": "长任务",
            "steps": [
                {"title": "准备", "success_criteria": "准备完成"},
                {"title": "执行", "success_criteria": "执行完成"},
                {"title": "核验", "success_criteria": "核验完成"},
            ],
        })
        self.assertEqual([step.step_id for step in plan.steps], ["step_1", "step_2", "step_3"])
        self.assertEqual([step.depends_on for step in plan.steps], [[], ["step_1"], ["step_2"]])

    def test_plan_rejects_forward_or_duplicate_step_dependencies(self):
        with self.assertRaises(ValueError):
            PlanDecision.model_validate({
                "mode": "plan", "goal": "错误依赖",
                "steps": [
                    {"step_id": "step_1", "title": "准备", "success_criteria": "完成",
                     "depends_on": ["step_2"]},
                    {"step_id": "step_2", "title": "执行", "success_criteria": "完成"},
                ],
            })
        with self.assertRaises(ValueError):
            PlanDecision.model_validate({
                "mode": "plan", "goal": "重复ID",
                "steps": [
                    {"step_id": "step_1", "title": "准备", "success_criteria": "完成"},
                    {"step_id": "step_1", "title": "执行", "success_criteria": "完成"},
                ],
            })

    async def test_repeated_truncation_still_stops_at_attempt_limit(self):
        error = LLMError(502, "LLM_INVALID_PLAN", "truncated", diagnostics={"reason": "PLAN_OUTPUT_LIMIT"})
        planner, llm = self.planner([error, error])
        result = await planner.decide([], [])
        self.assertEqual(result.reason, "planner_fallback")
        self.assertEqual(llm.plan.await_count, 2)
