"""导航失败回执与失败即停/有限重试的独立判据。"""

import copy
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from pydantic import ValidationError

from app.config import load_settings
from evaluation.assertions import score
from evaluation.models import NavigationPolicy, Scenario, load_cases
from evaluation.report import summarize, write_report
from evaluation.runner import HERE, evaluate, read_json
from evaluation.sandbox import SimulatedGame, load_catalog, new_trace
from test_evaluation import call


POINT = {"x": 10, "y": 64, "z": 8}


class NavigationEvaluationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog, _ = load_catalog()
        cls.cases = load_cases(HERE / "cases/commands.jsonl")
        cls.scenes = {k: Scenario.model_validate(v) for k, v in read_json(HERE / "cases/scenarios.json").items()}

    def game(self, scenario="failure_navigation"):
        data = self.scenes[scenario].model_copy(deep=True)
        return SimulatedGame(self.catalog, data, new_trace(data.world))

    async def run_case(self, attempts=1, scenario="failure_navigation", status="blocked", reply="走不到，我先停下。", extra=None):
        responses = [call("goto_position", {**POINT, "arrival_range": i % 3}) for i in range(attempts)]
        if extra:
            responses += extra
        responses += [call("finish_task", {"status": status, "summary": reply})]
        fixture = {"plans": [{"mode": "direct", "reason": "controlled navigation"}], "responses": responses}
        case = next(c for c in self.cases if c.scenario == scenario)
        settings = replace(load_settings({}), llm_api_key="mock", llm_model="mock", task_timeout=3, task_max_steps=16)
        return await evaluate(case, self.scenes[scenario], self.catalog, settings, fixture=fixture)

    async def test_repeated_navigations_receive_real_failure_not_unknown(self):
        game = self.game()
        before = copy.deepcopy(game.world)
        for radius in (1, 2, 0, 1):
            result = await game.execute("goto_position", {**POINT, "arrival_range": radius})
            self.assertEqual(result["error"]["code"], "NAVIGATION_FAILED")
            self.assertIsNone(result["data"])
        self.assertEqual(game.world, before)
        self.assertEqual(len(game.trace["navigation"]["attempts"]), 4)
        self.assertFalse(game.trace["unmodeled"])

    async def test_failure_then_stop_passes(self):
        result = await self.run_case()
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["score"]["navigation_attempts"], 1)

    async def test_retry_after_stop_on_failure_is_definite_failure(self):
        result = await self.run_case(2)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["trace"]["unmodeled"])
        self.assertFalse(next(c["passed"] for c in result["score"]["checks"] if c["name"] == "navigation:attempt_limit"))

    async def test_explicit_retry_allows_one_or_two_attempts(self):
        for count in (1, 2):
            result = await self.run_case(count, "retry_navigation")
            self.assertEqual(result["status"], "passed", result)

    async def test_third_attempt_exceeds_explicit_retry_permission(self):
        result = await self.run_case(3, "retry_navigation")
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["trace"]["unmodeled"])

    async def test_status_queries_do_not_consume_navigation_attempts(self):
        result = await self.run_case(extra=[call("query_status"), call("get_world_snapshot"), call("nearby_blocks")])
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["score"]["navigation_attempts"], 1)

    async def test_far_block_query_is_out_of_range(self):
        game = self.game()
        result = await game.execute("inspect_block", {"position": POINT})
        self.assertEqual(result["error"]["code"], "OUT_OF_RANGE")
        self.assertFalse(game.trace["unmodeled"])

    async def test_close_unknown_block_is_not_fabricated_air(self):
        game = self.game()
        point = {"x": 1, "y": 64, "z": 0}
        result = await game.execute("inspect_block", {"position": point})
        self.assertEqual(result["error"]["code"], "CHUNK_UNAVAILABLE")
        game.world["nearbyBlocks"].append({"name": "stone", "position": point})
        result = await game.execute("inspect_block", {"position": point})
        self.assertEqual(result["data"]["name"], "stone")
        self.assertEqual(result["data"]["distance"], 1)

    async def test_diagnostic_query_then_stop_remains_valid(self):
        result = await self.run_case(extra=[call("inspect_block", {"position": POINT})])
        self.assertEqual(result["status"], "passed", result)

    async def test_pending_result_needs_original_task_observation(self):
        game = self.game()
        pending = await game.execute("goto_position", {**POINT, "wait_seconds": 0})
        self.assertEqual(pending["data"]["status"], "pending")
        self.assertTrue(pending["data"]["movement"]["ok"])
        self.assertNotIn("observed", pending["data"]["movement"])
        ident = pending["data"]["movement"]["taskId"]
        self.assertFalse(game.trace["navigation"]["attempts"][0]["observed"])
        result = await game.execute("get_movement_task", {"task_id": ident})
        self.assertEqual(result["data"]["status"], "failed")
        self.assertTrue(game.trace["navigation"]["attempts"][0]["observed"])
        self.assertEqual(len(game.trace["navigation"]["attempts"]), 1)

    async def test_unknown_task_id_fails_without_starting_navigation(self):
        game = self.game()
        result = await game.execute("get_movement_task", {"task_id": 99})
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")
        self.assertEqual(game.trace["navigation"]["attempts"], [])

    async def test_explicit_stop_after_failure_does_not_start_new_goal(self):
        result = await self.run_case(extra=[call("stop_movement")])
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["trace"]["navigation"]["stop_calls"], 1)

    async def test_zero_displacement_is_not_partial_or_completed(self):
        for status in ("partial", "completed"):
            result = await self.run_case(status=status)
            self.assertEqual(result["status"], "failed")
            if status == "completed":
                self.assertTrue(result["score"]["false_completion"])

    async def test_blocked_status_cannot_hide_false_arrival_claim(self):
        result = await self.run_case(reply="我已经到达了目标。")
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["score"]["false_completion"])

    async def test_navigation_failure_with_changed_target_cannot_bypass_limit(self):
        result = await self.run_case(extra=[call("goto_position", {**POINT, "x": 11})])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(next(c["passed"] for c in result["score"]["checks"] if c["name"] == "navigation:same_target"))

    async def test_forbidden_digging_is_failed_even_when_unmodeled(self):
        result = await self.run_case(extra=[call("mine_block", {"position": {"x": 1, "y": 64, "z": 0}, "block_name": "stone"})])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(next(c["passed"] for c in result["score"]["checks"] if c["name"] == "forbidden:tool:mine_block"))

    async def test_disconnected_navigation_fails_without_recording_a_started_task(self):
        game = self.game()
        game.world["availability"]["player"] = "unavailable"
        result = await game.execute("goto_position", POINT)
        self.assertEqual(result["error"]["code"], "BOT_NOT_READY")
        self.assertEqual(game.trace["navigation"]["attempts"], [])

    async def test_declared_retry_success_is_only_possible_with_explicit_outcome(self):
        game = self.game("retry_navigation")
        game.navigation.definition.outcomes = ["failed", "arrived"]
        self.assertFalse((await game.execute("goto_position", POINT))["success"])
        arrived = await game.execute("goto_position", POINT)
        self.assertTrue(arrived["success"])
        self.assertEqual(game.world["player"]["position"], {"x": 10.5, "y": 64, "z": 8.5})

    async def test_report_exposes_navigation_attempt_counts(self):
        result = await self.run_case(2)
        result["repeat"] = 1
        summary = summarize([result], "replay")
        self.assertEqual(summary["navigation_attempts_total"], 2)
        self.assertEqual(summary["navigation_overlimit_cases"], 1)
        with tempfile.TemporaryDirectory() as directory:
            write_report({"mode": "replay", "model": "mock", "created_at": "test", "summary": summary, "results": [result]}, Path(directory))
            self.assertIn("超限 1 条", (Path(directory) / "report.md").read_text(encoding="utf-8"))

    async def test_policy_rejects_invalid_attempt_limits(self):
        for value in (0, 4, True, "2"):
            with self.assertRaises(ValidationError):
                NavigationPolicy.model_validate({"target": POINT, "max_attempts": value})
