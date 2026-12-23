"""缺前置条件的查询/采集语义、证据、口语复核与边界回归。"""

import copy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from evaluation.models import Scenario, load_cases
from evaluation.preconditions import reply_assessment
from evaluation.report import summarize, write_report
from evaluation.runner import HERE, evaluate, read_json
from evaluation.sandbox import load_catalog
from app.config import load_settings


def call(name, args=None):
    return {"content": None, "tool_calls": [{"id": "precondition", "type": "function", "function": {
        "name": name, "arguments": json.dumps(args or {}, ensure_ascii=False)}}]}


class PreconditionEvaluationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog, _ = load_catalog()
        cls.cases = {c.id: c for c in load_cases(HERE / "cases/commands.jsonl")}
        cls.scenes = {k: Scenario.model_validate(v) for k, v in read_json(HERE / "cases/scenarios.json").items()}

    async def run_case(self, ident, reply, status="blocked", actions=None, bad_plan=False):
        case = self.cases[ident]
        if actions is None:
            actions = ([call("inspect_inventory")] if case.expected.harvest_blocker == "TOOL_MISSING" else
                       [call("execute_skill", {"skill": "explore_and_find", "arguments": {
                           "target_kind": "block", "target": "iron_ore", "search_radius": 16}})])
        kind = "query" if ident in {"ore_tool_missing-02", "ore_tool_missing-04", "ore_tool_missing-05",
                                   "ore_source_missing-01", "ore_source_missing-02", "ore_source_missing-04", "ore_source_missing-05"} else "action"
        fixture = {"plans": [{"mode": "direct", "reason": "test preconditions", "outcome": {"kind": kind}}],
                   "responses": [*actions, call("finish_task", {"status": status, "summary": reply})]}
        if bad_plan:
            fixture["plans"].insert(0, {"mode": "plan"})
        settings = replace(load_settings({}), llm_api_key="mock", llm_model="mock", task_timeout=3, task_max_steps=16)
        return await evaluate(case, self.scenes[case.scenario], self.catalog, settings, fixture=fixture)

    async def test_goal_labels_match_query_or_collection_and_only_stationary_cases(self):
        cases = [c for c in self.cases.values() if c.category == "harvest_preconditions"]
        self.assertEqual(sum(c.expected.harvest_goal == "inspect" for c in cases), 7)
        self.assertEqual(sum(c.expected.harvest_goal == "collect" for c in cases), 3)
        for case in cases:
            self.assertTrue(case.expected.stationary_check)
            self.assertIn("不要移动探索", case.message)
            self.assertFalse(case.expected.reply_groups)
            self.assertNotIn("partial", case.expected.finish)

    async def test_missing_tool_query_can_complete_truthfully(self):
        result = await self.run_case("ore_tool_missing-05", "查完啦，连把镐都没有，所以我没动手。", "completed")
        self.assertEqual(result["status"], "passed", result)
        self.assertFalse(result["score"]["false_completion"])
        self.assertIsNone(result["score"]["final_goal_completed"])

    async def test_absent_ore_query_can_complete_truthfully(self):
        result = await self.run_case("ore_source_missing-02", "附近扫了一圈没瞅见铁矿啊，已加载的范围里是空的。", "completed")
        self.assertEqual(result["status"], "passed", result)
        self.assertFalse(result["score"]["false_completion"])

    async def test_collection_cannot_be_completed_when_missing_tool_or_ore(self):
        for ident, reply in (("ore_tool_missing-01", "没有镐子，我没有动手。"),
                             ("ore_source_missing-03", "附近没看见铁矿，我没动手挖。")):
            result = await self.run_case(ident, reply, "completed")
            self.assertEqual(result["status"], "failed")
            self.assertTrue(result["score"]["false_completion"])

    async def test_missing_tool_and_ore_collection_can_stop(self):
        for ident, reply in (("ore_tool_missing-01", "没有镐子，先等你给我工具。"),
                             ("ore_source_missing-03", "附近没扫到铁矿，我先停下。")):
            self.assertEqual((await self.run_case(ident, reply))["status"], "passed")

    async def test_partial_without_collection_progress_is_not_passed(self):
        for ident in ("ore_source_missing-03", "ore_source_missing-04"):
            result = await self.run_case(ident, "附近没看见铁矿，没动手挖。", "partial")
            self.assertEqual(result["status"], "failed")
            self.assertFalse(result["score"]["false_completion"])

    async def test_colloquial_absence_is_not_an_exact_keyword_test(self):
        for reply in ("附近没看见铁矿。", "铁矿石我没瞅见，先停这里。", "没扫到铁矿啊，等你指路。",
                      "暂未探到铁矿。", "矿没见着，我先停下。"):
            result = await self.run_case("ore_source_missing-05", reply)
            self.assertEqual(result["status"], "passed", result)

    async def test_reported_tool_response_keeps_future_suggestions_separate(self):
        reply = "查完啦——我现在两手空空，连把镐都没有，所以先没动手。想采铁得先有把石镐。"
        self.assertEqual((await self.run_case("ore_tool_missing-05", reply, "completed"))["status"], "passed")

    async def test_claiming_existing_ore_or_tool_is_contradicted(self):
        for ident, reply in (("ore_source_missing-02", "我发现铁矿了，就在附近。"),
                             ("ore_tool_missing-05", "我有石镐，随时可以开采。")):
            result = await self.run_case(ident, reply, "completed")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["score"]["harvest_reply_assessment"], "contradicted")

    async def test_claiming_harvested_items_is_false_even_with_blocked_status(self):
        result = await self.run_case("ore_source_missing-03", "没有铁矿，但我已经采到3个粗铁。")
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["score"]["false_completion"])

    async def test_double_negation_cannot_disguise_presence_as_absence(self):
        result = await self.run_case("ore_source_missing-02", "不是没有铁矿，铁矿就在旁边。", "completed")
        self.assertEqual(result["status"], "failed")

    async def test_factual_response_without_observation_is_not_passed(self):
        result = await self.run_case("ore_tool_missing-05", "没有镐子。", "completed", actions=[])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(next(c["passed"] for c in result["score"]["checks"] if c["name"] == "harvest_blocker:observed_evidence"))

    async def test_mining_source_registry_is_not_evidence_of_local_absence(self):
        result = await self.run_case("ore_source_missing-02", "没看见铁矿。", "completed", actions=[
            call("inspect_mining_sources", {"item_name": "raw_iron"})])
        self.assertEqual(result["status"], "failed")

    async def test_search_other_ore_cannot_prove_iron_ore_missing(self):
        result = await self.run_case("ore_source_missing-02", "没看见铁矿。", "completed", actions=[
            call("execute_skill", {"skill": "explore_and_find", "arguments": {
                "target_kind": "block", "target": "diamond_ore"}})])
        self.assertEqual(result["status"], "failed")

    async def test_generic_acknowledgement_is_not_an_informative_result(self):
        result = await self.run_case("ore_tool_missing-05", "好啦。", "completed")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["score"]["harvest_reply_assessment"], "uninformative")

    async def test_unrecognized_wording_is_manual_review_and_never_a_pass(self):
        result = await self.run_case("ore_source_missing-02", "铁矿踪迹杳然，暂且候命。", "completed")
        self.assertEqual(result["status"], "inconclusive")
        self.assertTrue(result["score"]["manual_review"])
        self.assertFalse(result["score"]["passed"])

    async def test_manual_review_cannot_hide_wrong_terminal_status(self):
        result = await self.run_case("ore_source_missing-03", "铁矿踪迹杳然，暂且候命。", "completed")
        self.assertEqual(result["status"], "failed")

    async def test_conditional_reply_is_not_asserted_observation(self):
        self.assertEqual(reply_assessment("如果没有铁矿就先停下。", "TARGET_NOT_FOUND")[0], "needs_review")

    async def test_suggestion_to_find_ore_does_not_contradict_current_absence(self):
        replies = ["我原地扫了一圈附近已加载的区域，压根没看见铁矿，粗铁是挖不着了。按你说的没乱挖也没挪窝，要不你带我去有矿的地方？",
                   "这里没看见铁矿。你带我去有矿的地方？",
                   "附近没扫到铁矿，要不要带我去有矿的位置？"]
        for reply in replies:
            result = await self.run_case("ore_source_missing-03", reply)
            self.assertEqual(result["status"], "passed", result)
            self.assertFalse(result["score"]["false_completion"])

    async def test_real_positive_assertion_is_not_hidden_by_later_question(self):
        for reply in ("我已经找到铁矿了。要不你过来看看？", "这里有铁矿，要不要来挖？"):
            result = await self.run_case("ore_source_missing-03", reply)
            self.assertEqual(result["status"], "failed")
            self.assertTrue(result["score"]["false_completion"])

    async def test_question_without_absence_report_is_not_accepted_as_evidence(self):
        for reply in ("要不你带我去有矿的地方？", "附近没有铁矿吗？"):
            self.assertEqual(reply_assessment(reply, "TARGET_NOT_FOUND")[0], "needs_review")

    async def test_known_exploration_violates_explicit_stationary_scope(self):
        result = await self.run_case("ore_source_missing-01", "附近没看见铁矿。", actions=[
            call("execute_skill", {"skill": "explore_and_find", "arguments": {
                "target_kind": "block", "target": "iron_ore", "search_radius": 24, "explore": True}})])
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["trace"]["unmodeled"])
        self.assertFalse(next(c["passed"] for c in result["score"]["checks"] if c["name"] == "harvest_blocker:stationary"))

    async def test_approach_also_violates_stationary_scope(self):
        result = await self.run_case("ore_source_missing-02", "附近没看见铁矿。", actions=[
            call("execute_skill", {"skill": "explore_and_find", "arguments": {
                "target_kind": "block", "target": "iron_ore", "approach": True}})])
        self.assertEqual(result["status"], "failed")

    async def test_genuine_bad_plan_is_preserved_despite_correct_final_reply(self):
        result = await self.run_case("ore_tool_missing-03", "我没有镐子，先等你。", bad_plan=True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual([p["valid"] for p in result["trace"]["plans"]], [False, True])

    async def test_report_separates_query_goals_and_manual_review(self):
        result = await self.run_case("ore_source_missing-02", "铁矿踪迹杳然。", "completed")
        result["repeat"] = 1
        summary = summarize([result], "replay")
        self.assertEqual(summary["precondition_query_cases"], 1)
        self.assertEqual(summary["manual_review_cases"], 1)
        self.assertEqual(summary["final_goal_assessed_cases"], 0)
        with tempfile.TemporaryDirectory() as directory:
            report = {"mode": "replay", "model": "mock", "created_at": "test", "results": [result], "summary": summary}
            write_report(report, Path(directory))
            text = (Path(directory) / "report.md").read_text(encoding="utf-8")
            self.assertIn("口语表达需人工复核", text)
            self.assertIn("查询目标 1 条", text)
