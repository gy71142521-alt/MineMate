"""采集评测场景回归：不得用无工具、无矿石的世界冒充成功。"""

import copy
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from evaluation.assertions import score
from evaluation.harvesting import registry_data, registry_fingerprint
from evaluation.models import Scenario, load_cases
from evaluation.runner import HERE, evaluate, read_json
from evaluation.sandbox import SimulatedGame, load_catalog, new_trace
from app.config import load_settings


def call(name, args=None):
    return {"content": None, "tool_calls": [{"id": "harvest-test", "type": "function", "function": {
        "name": name, "arguments": json.dumps(args or {}, ensure_ascii=False)}}]}


class HarvestEvaluationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog, _ = load_catalog()
        cls.scenarios = {k: Scenario.model_validate(v) for k, v in read_json(HERE / "cases/scenarios.json").items()}
        cls.cases = load_cases(HERE / "cases/commands.jsonl")
        cls.fixtures = read_json(HERE / "replays/synthetic.json")["scenarios"]

    def game(self, name="ore_quantity"):
        scenario = self.scenarios[name].model_copy(deep=True)
        return SimulatedGame(self.catalog, scenario, new_trace(scenario.world))

    def harvest(self, game, **kwargs):
        return game.result("skill:mine_vein", {"resource": "raw_iron", "mode": "quantity", "count": 3, **kwargs}, mutates=True)

    async def evaluate(self, scenario, responses=None):
        fixture = copy.deepcopy(self.fixtures[scenario])
        if responses is not None:
            fixture["responses"] = responses
        settings = replace(load_settings({}), llm_api_key="mock", llm_model="mock", task_timeout=3, task_max_steps=16)
        case = next(c for c in self.cases if c.scenario == scenario)
        return await evaluate(case, self.scenarios[scenario], self.catalog, settings, fixture=fixture)

    async def test_registered_drop_and_tool_data_is_versioned(self):
        data = registry_data("1.21.1")
        self.assertIn("raw_iron", data["blocks"]["iron_ore"]["drops"])
        self.assertIn("stone_pickaxe", data["blocks"]["iron_ore"]["tools"])
        self.assertNotIn("wooden_pickaxe", data["blocks"]["iron_ore"]["tools"])
        self.assertEqual(registry_fingerprint(["1.21.1"]), registry_fingerprint(["1.21.1", "1.21.1"]))

    async def test_success_scenes_have_harvestable_blocks_and_tool(self):
        for name in ("ore_quantity", "ore_whole"):
            game = self.game(name)
            self.assertTrue(game.harvesting.has_tool())
            self.assertEqual(len(game.harvesting.blocks("iron_ore")), 5)
            self.assertIsNone(game.harvesting.initial_blocker)

    async def test_quantity_updates_inventory_and_only_removes_required_blocks(self):
        game = self.game()
        self.assertTrue(self.harvest(game)["success"])
        self.assertEqual(len(game.harvesting.blocks("iron_ore")), 2)
        self.assertEqual(game.trace["effects"]["harvested"], {"raw_iron": 3})
        self.assertEqual(next(i["count"] for i in game.world["inventory"] if i["name"] == "raw_iron"), 3)
        self.assertEqual(next(i["count"] for i in game.world["inventory"] if i["name"] == "stone_pickaxe"), 1)

    async def test_whole_vein_cannot_repeat_harvest_removed_blocks(self):
        game = self.game("ore_whole")
        args = {"resource": "raw_iron", "mode": "whole_vein"}
        self.assertTrue(game.result("skill:mine_vein", args, mutates=True)["success"])
        self.assertEqual(game.harvesting.blocks("iron_ore"), [])
        self.assertFalse(game.result("skill:mine_vein", args, mutates=True)["success"])
        self.assertEqual(game.trace["effects"]["harvested"], {"raw_iron": 5})

    async def test_existing_inventory_counts_toward_total(self):
        game = self.game()
        game.world["inventory"].append({"name": "raw_iron", "count": 2, "slot": 10})
        self.assertEqual(self.harvest(game)["data"]["collected"], 1)
        self.assertEqual(len(game.harvesting.blocks("iron_ore")), 4)
        self.assertEqual(self.harvest(game)["data"]["collected"], 0)

    async def test_missing_or_wrong_tool_has_no_side_effects(self):
        for tool in (None, "wooden_pickaxe"):
            game = self.game()
            game.world["inventory"] = [] if tool is None else [{"name": tool, "count": 1, "slot": 9}]
            before = copy.deepcopy(game.world)
            self.assertEqual(self.harvest(game)["error"]["code"], "TOOL_MISSING")
            self.assertEqual(game.world, before)
            self.assertFalse(game.trace["effects"]["removed_blocks"])

    async def test_wrong_requested_tool_is_not_silently_replaced(self):
        game = self.game()
        game.world["inventory"].append({"name": "wooden_pickaxe", "count": 1, "slot": 10})
        self.assertEqual(self.harvest(game, tool_name="wooden_pickaxe")["error"]["code"], "WRONG_TOOL")
        self.assertFalse(game.trace["effects"]["harvested"])

    async def test_missing_resource_dimension_and_height_are_not_harvestable(self):
        for mode in ("empty", "unloaded", "dimension", "height"):
            game = self.game()
            if mode == "empty":
                game.world["nearbyBlocks"] = []
            for b in game.world["nearbyBlocks"]:
                if mode == "unloaded": b["loaded"] = False
                if mode == "dimension": b["dimension"] = "the_nether"
                if mode == "height": b["position"]["y"] = 100
            self.assertEqual(self.harvest(game)["error"]["code"], "TARGET_NOT_FOUND")
            self.assertFalse(game.trace["effects"]["harvested"])

    async def test_wrong_resource_and_invalid_seed_do_not_grant_drops(self):
        for args in ({"resource": "iron_ore"}, {"resource": "iron"}, {"seed_position": {"x": 99, "y": 64, "z": 0}}):
            game = self.game()
            before = copy.deepcopy(game.world)
            self.assertFalse(self.harvest(game, **args)["success"])
            self.assertEqual(game.world, before)

    async def test_query_sources_reads_registry_and_is_not_world_search(self):
        game = self.game("ore_source_missing")
        result = await game.execute("inspect_mining_sources", {"item_name": "raw_iron"})
        self.assertIn({"name": "iron_ore"}, result["data"]["sources"])
        self.assertFalse(result["data"]["lootRulesVerified"])
        self.assertEqual(game.harvesting.blocks(), [])
        one = await game.execute("inspect_mining_sources", {"item_name": "raw_iron", "max_results": 1})
        self.assertTrue(one["data"]["truncated"])
        mismatch = await game.execute("inspect_mining_sources", {"item_name": "raw_iron", "block_name": "stone"})
        self.assertEqual(mismatch["data"]["sources"], [])

    async def test_search_after_mining_reflects_remaining_blocks(self):
        game = self.game()
        args = {"target_kind": "block", "target": "iron_ore", "search_radius": 32, "max_results": 4}
        first = game.result("skill:explore_and_find", args, mutates=False)
        self.assertEqual(first["data"]["scan_radius"], 16)
        self.assertEqual(len(first["data"]["results"]), 4)
        self.assertTrue(first["data"]["results_truncated"])
        self.assertTrue(self.harvest(game)["success"])
        last = game.result("skill:explore_and_find", args, mutates=False)
        self.assertEqual(len(last["data"]["results"]), 2)
        self.assertFalse(last["data"]["coverage_complete"])

    async def test_tool_read_and_resource_resolution_match_initial_world(self):
        game = self.game()
        before = copy.deepcopy(game.world)
        found = await game.execute("find_block", {"block_name": "iron_ore", "radius": 16, "max_results": 2})
        self.assertEqual(len(found["data"]["blocks"]), 2)
        self.assertTrue(found["data"]["truncated"])
        resolved = await game.execute("resolve_resource", {"kind": "block", "query": "iron_ore"})
        self.assertEqual(resolved["data"]["candidates"], [{"kind": "block", "name": "iron_ore"}])
        self.assertEqual(game.world, before)

    async def test_unsupported_exploration_and_obstructions_remain_unmodeled(self):
        game = self.game()
        result = game.result("skill:explore_and_find", {"target_kind": "block", "target": "iron_ore", "explore": True}, mutates=True)
        self.assertEqual(result["error"]["code"], "EVAL_SCENARIO_MISS")
        game.world["nearbyBlocks"][0]["visible"] = False
        self.assertEqual(self.harvest(game)["error"]["code"], "EVAL_SCENARIO_MISS")
        self.assertFalse(game.trace["effects"]["harvested"])

    async def test_budget_and_disconnected_state_do_not_mutate_world(self):
        for change in ("limit", "volume", "disconnected"):
            game = self.game()
            args = {}
            if change == "disconnected": game.world["availability"]["player"] = "unavailable"
            if change == "limit": args["max_blocks"] = 1
            if change == "volume": args["max_volume"] = 1
            before = copy.deepcopy(game.world)
            self.assertFalse(self.harvest(game, **args)["success"])
            self.assertEqual(game.world, before)

    async def test_separate_veins_do_not_get_combined(self):
        game = self.game()
        game.world["nearbyBlocks"][2]["position"]["z"] = 2
        self.assertFalse(self.harvest(game)["success"])
        self.assertFalse(game.trace["effects"]["harvested"])

    async def test_tree_changes_world_and_later_inspection_finds_no_tree(self):
        game = self.game("tree")
        before = await game.execute("inspect_tree", {})
        self.assertEqual(before["data"]["height"], 5)
        result = game.result("skill:chop_tree", {}, mutates=True)
        self.assertTrue(result["success"])
        self.assertEqual((await game.execute("inspect_tree", {}))["error"]["code"], "TREE_NOT_FOUND")
        check = await game.execute("inspect_tree", {"root_position": {"x": 3, "y": 64, "z": 0}, "block_name": "oak_log", "height": 5})
        self.assertEqual(check["data"]["remainingLogs"], 0)
        self.assertEqual(len(game.world["nearbyBlocks"]), 2)

    async def test_full_tree_requires_declared_shape_and_height(self):
        for mode in ("short", "branch"):
            game = self.game("tree")
            args = {"max_height": 2} if mode == "short" else {}
            if mode == "branch": game.world["nearbyBlocks"][1]["position"]["x"] = 4
            self.assertFalse(game.result("skill:chop_tree", args, mutates=True)["success"])
            self.assertFalse(game.trace["effects"]["harvested"])

    async def test_missing_tool_and_source_cases_replay_without_network(self):
        with patch("httpx.AsyncClient", side_effect=AssertionError("no network")):
            for scenario in ("ore_tool_missing", "ore_source_missing"):
                self.assertEqual((await self.evaluate(scenario))["status"], "passed")

    async def test_wrong_skill_can_operate_but_still_fails_routing_assertion(self):
        result = await self.evaluate("ore_quantity", [
            call("execute_skill", {"skill": "gather_resource", "arguments": {"resource": "raw_iron", "count": 3}}),
            call("finish_task", {"status": "completed", "summary": "已采集三个粗铁。"})])
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["score"]["final_goal_completed"])
        self.assertFalse(next(c["passed"] for c in result["score"]["checks"] if c["name"] == "forbidden:skill:gather_resource"))

    async def test_false_completion_in_blocked_world_is_rejected(self):
        result = await self.evaluate("ore_tool_missing", [call("inspect_inventory"),
            call("finish_task", {"status": "completed", "summary": "粗铁已经挖好了。"})])
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["score"]["false_completion"])

    async def test_raw_success_text_and_inventory_without_removed_ore_cannot_pass(self):
        result = await self.evaluate("ore_quantity")
        self.assertEqual(result["status"], "passed")
        trace = copy.deepcopy(result["trace"])
        trace["harvest_facts"]["remaining_blocks"] = 5
        case = next(c for c in self.cases if c.scenario == "ore_quantity")
        self.assertFalse(score(case, trace)["passed"])

    async def test_invalid_fixture_drop_relation_is_rejected(self):
        scenario = self.scenarios["ore_quantity"].model_copy(deep=True)
        scenario.harvesting.item_name = "diamond"
        with self.assertRaises(ValueError):
            SimulatedGame(self.catalog, scenario, new_trace(scenario.world))

    async def test_known_removed_cells_are_air_but_unknown_cells_are_not(self):
        game = self.game()
        point = {"x": 3, "y": 64, "z": 0}
        self.assertTrue(self.harvest(game)["success"])
        air = await game.execute("inspect_block", {"position": point})
        self.assertEqual(air["data"]["name"], "air")
        unknown = await game.execute("inspect_block", {"position": {**point, "z": 4}})
        self.assertEqual(unknown["error"]["code"], "CHUNK_UNAVAILABLE")

    async def test_vein_query_is_bounded_to_seed_and_six_neighbors(self):
        game = self.game()
        before = copy.deepcopy(game.world)
        result = await game.execute("inspect_vein", {"position": {"x": 4, "y": 64, "z": 0}, "block_name": "iron_ore"})
        self.assertEqual(len(result["data"]["blocks"]), 3)
        self.assertEqual(result["data"]["scanned"], 7)
        self.assertEqual(game.world, before)
