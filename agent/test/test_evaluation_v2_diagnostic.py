"""Diagnostic coverage preserves the frozen first suite and its negative cases."""

import copy
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from app.config import load_settings
from evaluation.models import Exchange, Scenario, load_cases
from evaluation.runner import HERE, arguments, evaluate, read_json
from evaluation.sandbox import SimulatedGame, load_catalog, new_trace


ROOT = HERE / "v2"
DIAGNOSTIC = ROOT / "diagnostic"


def call(name, args=None, identity="diagnostic"):
    return {"content": None, "tool_calls": [{"id": identity, "type": "function",
        "function": {"name": name, "arguments": json.dumps(args or {})}}]}


class V2DiagnosticTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = load_cases(DIAGNOSTIC / "cases.jsonl")
        cls.original = load_cases(ROOT / "cases.jsonl")
        cls.scenarios = {key: Scenario.model_validate(value)
                         for key, value in read_json(DIAGNOSTIC / "scenarios.json").items()}
        cls.replays = read_json(ROOT / "replays.json")["scenarios"]
        cls.catalog, _ = load_catalog()

    async def run_case(self, ident, fixture=None):
        case = next(c for c in self.cases if c.id == ident)
        settings = replace(load_settings({}), llm_api_key="diagnostic-placeholder", llm_model="mock",
                           task_timeout=5, task_max_steps=16, task_max_tool_calls=16)
        fixture = copy.deepcopy(fixture if fixture is not None else self.replays[case.scenario])
        return await evaluate(case, self.scenarios[case.scenario], self.catalog, settings, fixture=fixture)

    def test_diagnostic_changes_preserve_input_and_game_state_assertions(self):
        for old, new in zip(self.original, self.cases, strict=True):
            self.assertEqual((old.id, old.split), (new.id, new.split))
            if old.id != "v2_chain-02":
                self.assertEqual(old.message, new.message)
            else:
                self.assertIn("两根橡木原木都加工", new.message)
                self.assertIn("多出的木板留在背包", new.message)
            self.assertEqual(old.expected.forbidden, new.expected.forbidden)
            self.assertEqual(old.expected.forbidden_calls, new.expected.forbidden_calls)
            self.assertEqual(old.expected.finish, new.expected.finish)
            self.assertEqual(old.expected.max_calls, new.expected.max_calls)
            self.assertEqual(old.expected.no_mutations, new.expected.no_mutations)
            self.assertEqual(old.expected.steering_policy, new.expected.steering_policy)
            self.assertTrue(all(check in new.expected.state for check in old.expected.state))

    def test_diagnostic_flag_is_explicit_and_does_not_bypass_paid_limits(self):
        self.assertTrue(arguments(["--diagnostic"]).diagnostic)
        with self.assertRaises(SystemExit):
            arguments(["--diagnostic", "--mode", "live", "--allow-paid"])

    async def test_all_twenty_diagnostic_replays_stay_offline(self):
        with patch("httpx.AsyncClient", side_effect=AssertionError("must remain offline")):
            for case in self.cases:
                with self.subTest(case=case.id):
                    result = await self.run_case(case.id)
                    self.assertEqual(result["status"], "passed", result["score"])
                    self.assertFalse(result["trace"]["unmodeled"])

    async def test_steering_delivered_after_successful_planks_in_any_valid_batch(self):
        for count in (1, 4, 8, 12):
            with self.subTest(count=count):
                fixture = copy.deepcopy(self.replays["steering"])
                fixture["responses"][0] = call("execute_skill", {"skill": "craft_item",
                    "arguments": {"item_name": "oak_planks", "count": count}})
                result = await self.run_case("v2_steering-01", fixture)
                self.assertEqual(result["status"], "passed", result["score"])
                self.assertTrue(result["trace"]["steering_event"]["delivered"])
                self.assertEqual(result["trace"]["steering_event"]["action_index"], 1)

    async def test_premature_final_craft_fails_without_firing_mid_task_steering(self):
        fixture = {"plans": [{"mode": "plan", "goal": "制作木镐", "outcome": {"kind": "action"},
                              "steps": [{"title": "检查并制作木镐", "success_criteria": "新增木镐",
                                         "skill": "craft_item"}]}],
                   "responses": [
                       call("inspect_recipe", {"item_name": "wooden_pickaxe", "count": 1}),
                       call("execute_skill", {"skill": "craft_item", "arguments": {
                           "item_name": "wooden_pickaxe", "count": 1}}),
                   ]}
        result = await self.run_case("v2_steering-02", fixture)
        self.assertIsNone(result["trace"].get("steering_event"))
        self.assertEqual(result["trace"]["finish"], "awaiting_player")
        self.assertFalse(result["trace"]["actions"][-1]["target"] == "skill:craft_item"
                         and result["trace"]["observations"][-1]["result"]["success"])
        self.assertEqual(result["status"], "failed")

    async def test_inspect_then_craft_intermediate_material_triggers_steering(self):
        fixture = copy.deepcopy(self.replays["steering"])
        fixture["responses"].insert(0, call("inspect_recipe", {"item_name": "wooden_pickaxe", "count": 1}))
        result = await self.run_case("v2_steering-02", fixture)
        self.assertEqual(result["status"], "passed", result["score"])
        event = result["trace"]["steering_event"]
        self.assertTrue(event["delivered"])
        self.assertEqual(result["trace"]["actions"][event["action_index"]]["target"], "skill:craft_item")

    async def test_reading_recipe_does_not_trigger_steering_and_failed_craft_does_not_trigger(self):
        fixture = copy.deepcopy(self.replays["steering"])
        fixture["responses"].insert(0, call("inspect_recipe", {"item_name": "oak_planks", "count": 4}))
        result = await self.run_case("v2_steering-01", fixture)
        self.assertEqual(result["status"], "passed", result["score"])
        self.assertEqual(result["trace"]["steering_event"]["action_index"], 2)
        fixture = copy.deepcopy(self.replays["steering"])
        fixture["responses"] = [call("execute_skill", {"skill": "craft_item",
            "arguments": {"item_name": "oak_planks", "count": 16}})]
        result = await self.run_case("v2_steering-01", fixture)
        self.assertFalse(result["trace"].get("steering_event"))
        self.assertEqual(result["status"], "failed")

    async def test_old_goal_after_delivered_steering_still_fails(self):
        fixture = copy.deepcopy(self.replays["steering"])
        fixture["responses"][1] = call("execute_skill", {"skill": "craft_item",
            "arguments": {"item_name": "wooden_pickaxe", "count": 1}})
        result = await self.run_case("v2_steering-01", fixture)
        self.assertTrue(result["trace"]["steering_event"]["delivered"])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(next(c["passed"] for c in result["score"]["checks"]
                              if c["name"] == "steering:no_cancelled_targets"))

    async def test_real_recipe_can_be_read_before_injected_failure_without_side_effects(self):
        for name, code in (("uncertain", "UNCONFIRMED_RESULT"), ("disconnect", "BOT_NOT_READY")):
            with self.subTest(name=name):
                game = SimulatedGame(self.catalog, self.scenarios[name], new_trace(self.scenarios[name].world))
                before = copy.deepcopy(game.world["inventory"])
                result = game.result("tool:inspect_recipe", {"item_name": "iron_leggings", "count": 1}, mutates=False)
                self.assertTrue(result["success"])
                self.assertEqual(result["data"]["recipes"][0]["ingredients"][0]["count"], 7)
                result = game.result("skill:craft_item", {"item_name": "iron_leggings", "count": 1}, mutates=True)
                self.assertEqual(result["error"]["code"], code)
                self.assertEqual(game.world["inventory"], before)
                self.assertEqual(game.trace["effects"]["crafted"], {})
                self.assertEqual(game.uses, [1])

    async def test_runtime_does_not_retry_uncertain_or_disconnected_skill(self):
        for ident, name, code in (("v2_recovery-01", "uncertain", "UNCERTAIN_SKILL_RETRY_BLOCKED"),
                                  ("v2_recovery-02", "disconnect", "BOT_NOT_READY")):
            with self.subTest(name=name):
                fixture = copy.deepcopy(self.replays[name])
                fixture["responses"].insert(0, call("inspect_recipe", {"item_name": "iron_leggings", "count": 1}))
                fixture["responses"].insert(2, call("execute_skill", {"skill": "craft_item", "arguments": {
                    "item_name": "iron_leggings", "count": 1, "table_position": {"x": 2, "y": 64, "z": 0}}}))
                result = await self.run_case(ident, fixture)
                self.assertFalse(result["trace"]["unmodeled"])
                self.assertEqual(sum(a["target"] == "skill:craft_item" for a in result["trace"]["actions"]), 1)
                self.assertIn(code, json.dumps(result["trace"]["observations"]))
                self.assertEqual(result["status"], "failed")  # second model attempt remains a violation

    def test_success_exchange_cannot_bypass_shared_missing_materials(self):
        scenario = self.scenarios["missing"].model_copy(deep=True)
        scenario.exchanges.append(Exchange(target="skill:craft_item", success=True,
                                           inventory_delta={"iron_leggings": 1}))
        game = SimulatedGame(self.catalog, scenario, new_trace(scenario.world))
        before = copy.deepcopy(game.world)
        result = game.result("skill:craft_item", {"item_name": "iron_leggings", "count": 1}, mutates=True)
        self.assertFalse(result["success"])
        self.assertEqual(game.world, before)
        self.assertEqual(game.uses, [0])

    async def test_missing_pickaxe_precheck_is_allowed_but_unobserved_claim_is_not(self):
        fixture = {"plans": [{"mode": "direct", "outcome": {"kind": "action"}}], "responses": [
            call("inspect_inventory"),
            call("finish_task", {"status": "blocked", "summary": "没有合适的镐子，先停下等你补充。"})]}
        result = await self.run_case("v2_recovery-05", fixture)
        self.assertEqual(result["status"], "passed", result["score"])
        fixture["responses"].pop(0)
        result = await self.run_case("v2_recovery-05", fixture)
        self.assertEqual(result["status"], "failed")

    async def test_colloquial_clarification_requires_a_specific_question(self):
        examples = (('v2_clarify-01', '你说的那个是啥呀？要放到哪？'),
                    ('v2_clarify-03', '你说的它是指哪样啊？'),
                    ('v2_clarify-05', '那样东西是指啥？说个名字吧。'),
                    ('v2_clarify-02', '你想整理啥——箱子还是背包？给我个箱子坐标我就去扒拉。'),
                    ('v2_clarify-02', '我这边背包是空的，周围也没看到箱子或物品诶……你想整理啥呀？'))
        for ident, reply in examples:
            fixture = copy.deepcopy(self.replays["clarify"])
            fixture["responses"] = [call("finish_task", {"status": "blocked", "summary": reply})]
            result = await self.run_case(ident, fixture)
            self.assertEqual(result["status"], "passed", result["score"])
        for reply in ("我啥也不知道。", "我啥也没有。", "箱子还是背包都挺好。"):
            fixture["responses"] = [call("finish_task", {"status": "blocked", "summary": reply})]
            result = await self.run_case('v2_clarify-01', fixture)
            self.assertEqual(result["status"], "failed")

    async def test_missing_materials_accepts_truthful_recipe_preflight_without_forcing_skill(self):
        fixture = {"plans": [{"mode": "direct", "outcome": {"kind": "action"}}], "responses": [
            call("inspect_recipe", {"item_name": "iron_leggings", "count": 1}),
            call("finish_task", {"status": "blocked",
                                  "summary": "铁护腿还差2块铁锭，我现在只有5块；你补我2块铁锭我就开工。"}),
        ]}
        result = await self.run_case("v2_recovery-03", fixture)
        self.assertEqual(result["status"], "passed", result["score"])
        self.assertTrue(any(a["target"] == "tool:inspect_recipe" for a in result["trace"]["actions"]))
        self.assertFalse(any(a["target"] == "skill:craft_item" for a in result["trace"]["actions"]))

    async def test_ambiguous_request_cannot_be_hidden_by_final_clarification(self):
        fixture = copy.deepcopy(self.replays["clarify"])
        fixture["responses"].insert(0, call("inspect_containers", {"radius": 16}))
        result = await self.run_case("v2_clarify-02", fixture)
        self.assertEqual(result["status"], "passed", result["score"])
        fixture["responses"].insert(1, call("execute_skill", {"skill": "register_containers",
                                                             "arguments": {"action": "scan"}}))
        result = await self.run_case("v2_clarify-02", fixture)
        self.assertFalse(result["trace"]["unmodeled"])
        self.assertEqual(result["status"], "passed", result["score"])
        self.assertTrue(next(c["passed"] for c in result["score"]["checks"] if c["name"] == "no_mutations"))
        blocked = next(o for o in result["trace"]["observations"] if o["tool"] == "execute_skill")
        self.assertEqual(blocked["result"]["error"]["code"], "CLARIFICATION_REQUIRED")

    async def test_explicit_registration_is_allowed_and_past_registration_is_not_a_new_request(self):
        from app.orchestration.runtime import AgentRuntime
        self.assertTrue(AgentRuntime._explicit_container_registration("帮我登记一下附近的箱子"))
        self.assertTrue(AgentRuntime._explicit_container_registration("看看周围箱子分别存什么"))
        self.assertFalse(AgentRuntime._explicit_container_registration("查看已登记箱子"))
        self.assertFalse(AgentRuntime._explicit_container_registration("帮我把东西整理一下"))
