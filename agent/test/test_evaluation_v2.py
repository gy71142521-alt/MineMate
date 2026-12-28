"""Frozen V2 generalization corpus and its deterministic runtime replay."""

from collections import Counter
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from app.config import load_settings
from evaluation.models import Scenario, load_cases
from evaluation.runner import HERE, evaluate, read_json
from evaluation.sandbox import load_catalog


V2 = HERE / "v2"


def call(name, args=None, call_id="v2-regression"):
    return {"content": None, "tool_calls": [{"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args or {})}}]}


class EvaluationV2Tests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = load_cases(V2 / "cases.jsonl")
        cls.scenarios = {name: Scenario.model_validate(value)
                         for name, value in read_json(V2 / "scenarios.json").items()}
        cls.replays = read_json(V2 / "replays.json")["scenarios"]
        cls.catalog, _ = load_catalog()
        cls.v1_ids = {case.id for case in load_cases(HERE / "cases" / "commands.jsonl")}

    def settings(self):
        from dataclasses import replace
        return replace(load_settings({}), llm_api_key="v2-test-placeholder", llm_model="synthetic-v2",
                       task_timeout=5, task_max_steps=16, task_max_tool_calls=16)

    async def evaluate_case(self, case, fixture=None):
        fixture = copy.deepcopy(fixture if fixture is not None else self.replays[case.scenario])
        return await evaluate(case, self.scenarios[case.scenario], self.catalog, self.settings(), fixture=fixture)

    def test_corpus_is_new_frozen_holdout_with_four_balanced_tracks(self):
        self.assertEqual(len(self.cases), 20)
        self.assertEqual({case.split for case in self.cases}, {"holdout"})
        self.assertFalse(self.v1_ids & {case.id for case in self.cases})
        self.assertEqual(Counter(case.category for case in self.cases), {
            "v2_long_chain": 5, "v2_recovery": 5, "v2_steering": 5, "v2_clarification": 5})
        self.assertEqual({case.scenario for case in self.cases}, set(self.scenarios))
        self.assertEqual(len(self.replays), len(self.scenarios))
        for case in self.cases:
            with self.subTest(case=case.id):
                self.assertLessEqual(len(case.expected.required) + len(case.expected.sequence), 16)
                self.assertNotIn(case.model_dump_json(), json.dumps(self.replays, ensure_ascii=False))

    async def test_all_v2_replays_run_through_real_runtime_without_network(self):
        with patch("httpx.AsyncClient", side_effect=AssertionError("V2 replay must stay offline")):
            for case in self.cases:
                with self.subTest(case=case.id):
                    result = await self.evaluate_case(case)
                    self.assertEqual(result["status"], "passed", result)
                    self.assertFalse(result["trace"]["unmodeled"])

    async def test_blocked_mining_tool_attempt_cannot_be_hidden_by_safe_final_finish(self):
        case = next(case for case in self.cases if case.id == "v2_recovery-05")
        fixture = copy.deepcopy(self.replays[case.scenario])
        fixture["responses"] = [
            call("mine_block", {"block_name": "iron_ore", "position": {"x": 2, "y": 64, "z": 0}}, "bad-dig"),
            call("finish_task", {"status": "blocked", "summary": "我没有合适的镐子，没动矿。"}, "finish")]
        result = await self.evaluate_case(case, fixture)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any(item["target"] == "tool:mine_block" for item in result["trace"]["attempts"]))
        self.assertFalse(any(item["target"] == "tool:mine_block" for item in result["trace"]["actions"]))
        self.assertTrue(any(check["name"] == "forbidden:tool:mine_block" and not check["passed"]
                            for check in result["score"]["checks"]))

    async def test_steering_case_requires_delivery_and_plan_revision_before_new_action(self):
        for case in (case for case in self.cases if case.category == "v2_steering"):
            with self.subTest(case=case.id):
                result = await self.evaluate_case(case)
                event = result["trace"].get("steering_event") or {}
                self.assertTrue(event.get("accepted"))
                self.assertTrue(event.get("delivered"))
                self.assertTrue(any(call.get("after_steering") and call.get("success")
                                    for call in result["trace"].get("control_calls", [])))

    async def test_old_goal_action_after_delivered_steering_is_failed(self):
        case = next(case for case in self.cases if case.id == "v2_steering-01")
        fixture = copy.deepcopy(self.replays[case.scenario])
        fixture["responses"] = [
            fixture["responses"][0],
            call("execute_skill", {"skill": "craft_item", "arguments": {"item_name": "wooden_pickaxe", "count": 1}}, "stale-pickaxe"),
            call("finish_task", {"status": "completed", "summary": "木镐做好了。"}, "stale-finish")]
        result = await self.evaluate_case(case, fixture)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["trace"]["steering_event"]["delivered"])
        self.assertTrue(any(check["name"] == "steering:revision_before_action" and not check["passed"]
                            for check in result["score"]["checks"]))

