"""组合任务必须通过真实模拟状态守恒、依赖顺序及终态检查。"""

import copy
from dataclasses import replace
import unittest
from unittest.mock import patch

from app.config import load_settings
from evaluation.assertions import score
from evaluation.models import Scenario, load_cases
from evaluation.runner import HERE, evaluate, read_json
from evaluation.sandbox import SimulatedGame, load_catalog
from test_evaluation import call


class PlanningEvaluationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog, _ = load_catalog()
        cls.cases = load_cases(HERE / "cases/commands.jsonl")
        cls.scenarios = {k: Scenario.model_validate(v) for k, v in read_json(HERE / "cases/scenarios.json").items()}
        cls.replays = read_json(HERE / "replays/synthetic.json")["scenarios"]

    def game(self, name="plan_gather_deposit"):
        from evaluation.sandbox import new_trace
        scene = self.scenarios[name].model_copy(deep=True)
        return SimulatedGame(self.catalog, scene, new_trace(scene.world))

    def case(self, name):
        return next(c for c in self.cases if c.scenario == name)

    async def run_case(self, name, fixture=None):
        settings = replace(load_settings({}), llm_api_key="test", llm_model="mock", task_max_steps=16, task_timeout=3)
        return await evaluate(self.case(name), self.scenarios[name], self.catalog, settings,
                              fixture=fixture or copy.deepcopy(self.replays[name]))

    def gather(self, game):
        return game.result("skill:gather_resource", {"resource": "oak_log", "count": 4}, mutates=True)

    def deposit(self, game, name="oak_log", count=4, **args):
        return game.result("skill:deposit_items", {"mode": "inventory", "items": [{"item_name": name, "count": count}], **args}, mutates=True)

    async def test_short_chain_direct_and_plan_both_keep_correct_order(self):
        for mode in ("direct", "plan"):
            fixture = copy.deepcopy(self.replays["plan_craft_chain"])
            if mode == "direct":
                fixture["plans"] = [{"mode": "direct", "reason": "two crafts"}]
            result = await self.run_case("plan_craft_chain", fixture)
            self.assertEqual(result["status"], "passed", result)
            self.assertTrue(result["score"]["final_goal_completed"])

    async def test_reversed_short_chain_cannot_create_workbench_without_planks(self):
        fixture = copy.deepcopy(self.replays["plan_craft_chain"])
        fixture["responses"][0], fixture["responses"][1] = fixture["responses"][1], fixture["responses"][0]
        result = await self.run_case("plan_craft_chain", fixture)
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("crafting_table", result["trace"]["effects"]["crafted"])

    async def test_gather_deposit_updates_shared_container_and_inventory(self):
        game = self.game()
        point = {"x": 2, "y": 64, "z": 0}
        self.assertEqual((await game.execute("open_container", {"position": point}))["data"]["items"], [])
        self.assertTrue(self.gather(game)["success"])
        self.assertTrue(self.deposit(game)["success"])
        opened = await game.execute("open_container", {"position": point})
        self.assertEqual(opened["data"]["items"][0]["count"], 4)
        self.assertEqual(opened["data"]["items"][0]["category"], "blocks")
        self.assertEqual(game.world["warehouse_oak_log"], 4)
        self.assertEqual(game.world["inventory"], [])

    async def test_reported_post_deposit_verification_tools_are_modeled(self):
        fixture = copy.deepcopy(self.replays["plan_gather_deposit"])
        fixture["responses"].insert(1, call("classify_container_item", {"item_name": "oak_log"}))
        fixture["responses"][-1:-1] = [call("open_container", {"position": {"x": 2, "y": 64, "z": 0}}),
                                         call("inspect_containers", {"position": {"x": 2, "y": 64, "z": 0}})]
        result = await self.run_case("plan_gather_deposit", fixture)
        self.assertEqual(result["status"], "passed", result)
        self.assertFalse(result["trace"]["unmodeled"])

    async def test_classification_uses_existing_node_rule(self):
        game = self.game("plan_warehouse_pickaxe")
        for name, category in (("oak_log", "blocks"), ("wooden_pickaxe", "equipment"), ("stick", "misc")):
            before = copy.deepcopy(game.world)
            result = await game.execute("classify_container_item", {"item_name": name})
            self.assertEqual(result["data"]["category"], category)
            self.assertEqual(game.world, before)
        self.assertEqual((await game.execute("classify_container_item", {"item_name": "fake_item"}))["error"]["code"], "UNKNOWN_ITEM")

    async def test_duplicate_deposit_cannot_duplicate_stock(self):
        game = self.game()
        self.gather(game)
        self.assertTrue(self.deposit(game)["success"])
        self.assertFalse(self.deposit(game)["success"])
        self.assertEqual(game.workshop.containers[0]["items"]["oak_log"], 4)

    async def test_deposit_before_gathering_does_not_modify_container(self):
        game = self.game()
        before = copy.deepcopy(game.world)
        self.assertEqual(self.deposit(game)["error"]["code"], "INSUFFICIENT_ITEMS")
        self.assertEqual(game.world, before)
        self.assertEqual(game.workshop.containers[0]["items"], {})

    async def test_full_container_keeps_items_in_inventory(self):
        game = self.game()
        self.gather(game)
        game.workshop.containers[0]["items"]["oak_log"] = 27*64
        result = self.deposit(game)
        self.assertEqual(result["error"]["code"], "DEPOSIT_INCOMPLETE")
        self.assertEqual(game.workshop.counts()["oak_log"], 4)

    async def test_partial_stack_capacity_and_partial_failure_are_accounted(self):
        game = self.game()
        self.gather(game)
        game.workshop.containers[0]["items"]["oak_log"] = 27*64-2
        result = self.deposit(game)
        self.assertFalse(result["success"])
        self.assertEqual(game.workshop.counts()["oak_log"], 2)
        self.assertEqual(game.workshop.containers[0]["items"]["oak_log"], 27*64)
        self.assertEqual(game.trace["effects"]["deposited"]["oak_log"], 2)

    async def test_full_box_moves_to_another_matching_box(self):
        game = self.game()
        self.gather(game)
        first = game.workshop.containers[0]
        first["items"]["oak_log"] = 27*64
        second = {**copy.deepcopy(first), "container_id": "second", "position": {"x": -2, "y": 64, "z": 0}, "items": {}}
        game.workshop.containers.append(second)
        self.assertTrue(self.deposit(game)["success"])
        self.assertEqual(second["items"]["oak_log"], 4)

    async def test_wrong_category_or_unavailable_box_never_gets_inventory(self):
        for key, value in (("category", "minerals"), ("dimension", "the_nether"), ("loaded", False), ("visible", False)):
            game = self.game()
            self.gather(game)
            game.workshop.containers[0][key] = value
            self.assertFalse(self.deposit(game)["success"])
            self.assertEqual(game.workshop.counts()["oak_log"], 4)
            self.assertEqual(game.workshop.containers[0]["items"], {})

    async def test_direct_transfer_deposit_and_open_share_same_stock(self):
        game = self.game()
        self.gather(game)
        result = await game.execute("transfer_item", {"position": {"x": 2, "y": 64, "z": 0},
            "direction": "deposit", "item_name": "oak_log", "count": 4})
        self.assertEqual(result["data"]["inventoryDelta"], -4)
        self.assertEqual(game.workshop.containers[0]["items"]["oak_log"], 4)

    async def test_long_chain_produces_and_stores_real_pickaxe(self):
        with patch("httpx.AsyncClient", side_effect=AssertionError("no network")):
            result = await self.run_case("plan_warehouse_pickaxe")
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["trace"]["effects"]["crafted"]["wooden_pickaxe"], 1)
        self.assertEqual(result["trace"]["effects"]["deposited"]["wooden_pickaxe"], 1)
        self.assertTrue(result["score"]["final_goal_completed"])

    async def test_long_chain_still_requires_explicit_plan(self):
        fixture = copy.deepcopy(self.replays["plan_warehouse_pickaxe"])
        fixture["plans"] = [{"mode": "direct", "reason": "test incorrect route"}]
        result = await self.run_case("plan_warehouse_pickaxe", fixture)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["score"]["final_goal_completed"])
        self.assertEqual([c["name"] for c in result["score"]["checks"] if not c["passed"]], ["plan_mode"])

    async def test_long_chain_wrong_order_and_omitted_intermediate_material_fail(self):
        fixture = copy.deepcopy(self.replays["plan_warehouse_pickaxe"])
        fixture["responses"][2], fixture["responses"][3] = fixture["responses"][3], fixture["responses"][2]
        result = await self.run_case("plan_warehouse_pickaxe", fixture)
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("wooden_pickaxe", result["trace"]["effects"]["crafted"])

    async def test_changed_container_stock_prevents_false_completion(self):
        result = await self.run_case("plan_gather_deposit")
        trace = copy.deepcopy(result["trace"])
        trace["effects"]["containers_after"][0]["items"]["oak_log"] = 0
        verdict = score(self.case("plan_gather_deposit"), trace)
        self.assertFalse(verdict["passed"])
        self.assertTrue(verdict["false_completion"])

    async def test_success_text_without_deposit_cannot_complete(self):
        fixture = copy.deepcopy(self.replays["plan_gather_deposit"])
        fixture["responses"].pop(1)
        result = await self.run_case("plan_gather_deposit", fixture)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["score"]["false_completion"])

    async def test_exact_transfer_over_capacity_is_atomic(self):
        game = self.game()
        self.gather(game)
        game.workshop.containers[0]["items"]["oak_log"] = 27*64-2
        result = await game.execute("transfer_item", {"position": {"x": 2, "y": 64, "z": 0},
            "direction": "deposit", "item_name": "oak_log", "count": 4})
        self.assertEqual(result["error"]["code"], "NO_SPACE")
        self.assertEqual(game.workshop.counts()["oak_log"], 4)

    async def test_multi_item_chain_does_not_deposit_unrequested_leftovers(self):
        result = await self.run_case("plan_warehouse_pickaxe")
        counts = {i["name"]: i["count"] for i in result["trace"]["after"]["inventory"]}
        self.assertEqual(counts, {"oak_planks": 7, "stick": 2})
        self.assertEqual(result["trace"]["effects"]["deposited"], {"wooden_pickaxe": 1})

    async def test_nonavailable_and_distant_deposit_do_not_move_items(self):
        for kind in ("disconnected", "far"):
            game = self.game()
            self.gather(game)
            if kind == "disconnected":
                game.world["availability"]["player"] = "unavailable"
            else:
                game.workshop.containers[0]["position"]["x"] = 40
            before = copy.deepcopy(game.world)
            self.assertFalse(self.deposit(game)["success"])
            self.assertEqual(game.world, before)

    async def test_deposit_container_limit_and_transfer_budget_are_respected(self):
        game = self.game()
        self.gather(game)
        first = game.workshop.containers[0]
        first["items"]["oak_log"] = 27*64-2
        second = {**copy.deepcopy(first), "container_id": "second", "position": {"x": -3, "y": 64, "z": 0}, "items": {}}
        game.workshop.containers.append(second)
        result = self.deposit(game, max_transfers=1)
        self.assertFalse(result["success"])
        self.assertEqual(game.workshop.counts()["oak_log"], 2)
        self.assertEqual(second["items"], {})

    async def test_unmodeled_receipt_mode_does_not_fabricate_success(self):
        game = self.game()
        result = game.result("skill:deposit_items", {"mode": "receive"}, mutates=True)
        self.assertFalse(result["success"])
        self.assertEqual(result["error"]["code"], "EVAL_SCENARIO_MISS")

    async def test_versioned_bad_category_and_overfilled_fixture_are_rejected(self):
        from evaluation.sandbox import new_trace
        for kind in ("category", "capacity"):
            scene = self.scenarios["plan_gather_deposit"].model_copy(deep=True)
            if kind == "category":
                scene.workshop.containers[0].category = "not_real_category"
            else:
                scene.workshop.containers[0].items = {"wooden_pickaxe": 28}
            with self.assertRaises(ValueError):
                SimulatedGame(self.catalog, scene, new_trace(scene.world))
