"""Merge regressions: retain goal guards while adapting V1 observations."""

import copy
import unittest
from unittest.mock import AsyncMock

from app.intent import MessageRequest
from app.orchestration.checks import Evidence
from app.orchestration.models import Goal
from app.orchestration.runtime import RuntimeState
from evaluation.sandbox import ObservedPlanner, new_trace
import test_runtime as runtime_example


WORLD = {"availability": {"inventory": "available"}, "inventory": [],
         "player": {"dimension": "overworld"}}


def completed_skill(name):
    return {"success": True, "data": {"skill": name, "status": "completed",
            "verification": {"verified": True}}, "error": None}


class MergeCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    def evidence(self, goal):
        return Evidence(initial=copy.deepcopy(WORLD), goal=Goal.model_validate(goal))

    async def test_observed_planner_preserves_real_model_outcome(self):
        llm = AsyncMock()
        llm.plan.return_value = {"mode": "direct", "outcome": {
            "kind": "inventory", "verify_inventory": [
                {"item": "stone_pickaxe", "mode": "increase", "count": 1}]}}
        planner = ObservedPlanner(llm, new_trace(WORLD))
        decision = await planner.decide([{"role": "user", "content": "做一把石镐"}], [])
        self.assertEqual(decision.outcome.verify_inventory[0].item, "stone_pickaxe")
        self.assertEqual(decision.outcome.kind, "inventory")

    async def test_negative_search_completes_only_query_not_collection(self):
        result = {"success": False, "data": {"skill": "explore_and_find", "status": "failed",
            "data": {"found": False, "approach_requested": False}},
            "error": {"code": "TARGET_NOT_FOUND"}}
        query = self.evidence({"kind": "query"})
        query.observe("execute_skill", result, True)
        self.assertIsNone(query.check("查一下附近有没有铁矿", WORLD))
        self.assertFalse(query.verified_skills)
        collect = self.evidence({"kind": "action"})
        collect.observe("execute_skill", result, True)
        self.assertIsNotNone(collect.check("采集粗铁", WORLD))

    async def test_search_timeout_is_not_a_successful_query(self):
        query = self.evidence({"kind": "query"})
        result = {"success": False, "data": {"skill": "explore_and_find", "status": "uncertain",
            "data": {"found": False, "approach_requested": False}}, "error": {"code": "TIMEOUT"}}
        query.observe("execute_skill", result, True)
        self.assertIsNotNone(query.check("查一下附近有没有铁矿", WORLD))

    async def test_optional_sort_failure_keeps_confirmed_transfer_goal(self):
        evidence = self.evidence({"kind": "action", "required_skill": "deposit_items"})
        evidence.observe("execute_skill", completed_skill("deposit_items"), True)
        evidence.observe("sort_container", {"success": False, "error": {"code": "SORT_LIMIT"}}, True)
        self.assertIsNone(evidence.check("入库五个铁锭", WORLD))

    async def test_optional_failure_never_proves_missing_transfer_or_delivery_goal(self):
        for goal in ({"kind": "action", "required_skill": "withdraw_items"},
                     {"kind": "action"}):
            evidence = self.evidence(goal)
            if not goal.get("required_skill"):
                evidence.observe("execute_skill", completed_skill("withdraw_items"), True)
            evidence.observe("drop_item", {"success": False, "error": {"code": "PLAYER_NOT_FOUND"}}, True)
            self.assertIsNotNone(evidence.check("给我拿铁锭并递给我", WORLD))

    async def test_confirmed_skill_does_not_hide_later_failed_required_action(self):
        for name in ("execute_skill", "place_block", "goto_position"):
            evidence = self.evidence({"kind": "action", "required_skill": "deposit_items"})
            evidence.observe("execute_skill", completed_skill("deposit_items"), True)
            evidence.observe(name, {"success": False, "error": {"code": "TOOL_FAILED"}}, True)
            self.assertIsNotNone(evidence.check("入库铁锭", WORLD), name)

    async def test_inventory_requirement_survives_optional_sort_failure(self):
        evidence = self.evidence({"kind": "inventory", "required_skill": "withdraw_items",
            "verify_inventory": [{"item": "iron_ingot", "mode": "increase", "count": 3}]})
        evidence.observe("execute_skill", completed_skill("withdraw_items"), True)
        evidence.observe("sort_container", {"success": False, "error": {"code": "SORT_LIMIT"}}, True)
        self.assertIsNotNone(evidence.check("取三个铁锭", WORLD))

    async def test_no_collection_permission_does_not_require_pickup_after_crafting(self):
        evidence = self.evidence({"kind": "action"})
        evidence.observe("execute_skill", completed_skill("craft_item"), True)
        self.assertIsNone(evidence.check("用已有木板合成一个工作台，不要采集", WORLD))
        self.assertIsNotNone(evidence.check("先合成工作台，再采集木材", WORLD))

    async def test_shortage_fallback_keeps_detail_and_closes_memory_once(self):
        runtime, _, _ = runtime_example.RuntimeTests().runtime()
        runtime._end_memory = AsyncMock()
        state = RuntimeState(goal_text="制作铁护腿", consecutive_errors=1)
        state.evidence = self.evidence({"kind": "action"})
        summary = "还缺 iron_ingot × 2，请补充材料，我先等你的下一步指示。"
        result = await runtime._fallback(MessageRequest(player="Steve", message="制作铁护腿"),
                                         state, None, "awaiting_materials", summary)
        self.assertIn("iron_ingot × 2", result["reply"])
        runtime._end_memory.assert_awaited_once_with(None, "blocked")
