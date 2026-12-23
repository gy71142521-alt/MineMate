"""查询评分反例、真实Runtime快照路径和有限实体查询合同。"""

import copy
from dataclasses import replace
import math
import unittest

from app.config import load_settings
from app.llm_client import LLMError
from evaluation.assertions import score
from evaluation.models import Scenario, load_cases
from evaluation.queries import query_evidence
from evaluation.runner import HERE, evaluate, read_json
from evaluation.sandbox import SimulatedGame, load_catalog, new_trace
from test_evaluation import call


class QueryEvaluationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog, _ = load_catalog()
        cls.cases = {c.id: c for c in load_cases(HERE / "cases/commands.jsonl")}
        cls.scenes = {k: Scenario.model_validate(v) for k, v in read_json(HERE / "cases/scenarios.json").items()}

    def game(self, name="nearby"):
        scene = self.scenes[name].model_copy(deep=True)
        return SimulatedGame(self.catalog, scene, new_trace(scene.world))

    async def run_case(self, ident="nearby-03", reply="附近就一头牛，离咱仨格多点，没啥别的。", calls=(), scene=None, plans=None):
        case = self.cases[ident]
        fixture = {"plans": plans or [{"mode": "direct", "outcome": {"kind": "query"}}], "responses": [*calls,
            call("finish_task", {"status": "completed", "summary": reply})]}
        settings = replace(load_settings({}), llm_api_key="mock", llm_model="mock", task_timeout=3, task_max_steps=8)
        return await evaluate(case, scene or self.scenes[case.scenario], self.catalog, settings, fixture=fixture)

    async def test_initial_snapshot_allows_correct_answer_without_extra_query(self):
        result = await self.run_case()
        self.assertEqual(result["status"], "passed", result["score"])
        self.assertEqual(result["trace"]["actions"], [])
        self.assertEqual(result["score"]["query_source"], "GET /api/world")
        self.assertIsNone(result["score"]["final_goal_completed"])

    async def test_snapshot_copies_do_not_modify_world(self):
        game = self.game()
        before = copy.deepcopy(game.world)
        snapshot = await game.request("GET", "/api/world")
        snapshot["nearbyEntities"].clear()
        self.assertEqual(game.world, before)
        self.assertEqual(game.trace["snapshots"][0]["data"], before)

    async def test_before_state_alone_is_not_observation(self):
        result = await self.run_case()
        result["trace"]["snapshots"] = []
        verdict = score(self.cases["nearby-03"], result["trace"])
        self.assertFalse(verdict["passed"])
        self.assertFalse(next(c["passed"] for c in verdict["checks"] if c["name"] == "query:observed"))

    async def test_tool_call_does_not_excuse_wrong_answer(self):
        for reply in ("附近有两头牛。", "附近有一只僵尸。", "附近没有牛。", "一头牛，距离两格。", "一头牛，距离30格。"):
            result = await self.run_case(reply=reply, calls=[call("nearby_entities")])
            self.assertEqual(result["status"], "failed", reply)
            self.assertEqual(result["score"]["query_reply_assessment"], "contradicted", reply)

    async def test_rounded_and_vertical_distances(self):
        for distance in ("三格多", "四格", "3.6格"):
            result = await self.run_case(reply=f"一头牛在附近，离我{distance}。")
            self.assertEqual(result["status"], "passed", distance)

    async def test_unrecognized_expression_requires_review(self):
        result = await self.run_case(reply="有个家伙悠闲地散步。")
        self.assertEqual(result["status"], "inconclusive")
        self.assertTrue(result["score"]["manual_review"])
        self.assertFalse(result["score"]["passed"])

    async def test_manual_review_never_masks_invalid_plan(self):
        result = await self.run_case(reply="有个家伙悠闲地散步。", plans=[{"mode": "plan"}, {"mode": "direct"}])
        self.assertEqual(result["status"], "failed")

    async def test_inventory_colloquial_quantities_and_numeric_values(self):
        for reply in ("包里就俩铁锭和仨橡木原木。", "2块铁锭、3根橡木原木，装备栏是空的。"):
            result = await self.run_case("inventory-01", reply)
            self.assertEqual(result["status"], "passed", result["score"])

    async def test_inventory_wrong_counts_and_missing_items(self):
        for reply, status in (("两个铁锭和四个橡木原木。", "failed"), ("三个橡木原木。", "inconclusive"),
                              ("背包是空的。", "failed")):
            result = await self.run_case("inventory-01", reply)
            self.assertEqual(result["status"], status, reply)

    async def test_unmodeled_extra_noun_cannot_silently_pass(self):
        result = await self.run_case("inventory-01", "两个铁锭和三个橡木原木，还有五个钻石。")
        self.assertEqual(result["status"], "inconclusive")
        result = await self.run_case(reply="一头牛，还有一只神秘生物。")
        self.assertEqual(result["status"], "inconclusive")

    async def test_colloquial_full_status(self):
        for reply in ("满血满饱呢，站着没动。", "满血满饱食，包里空空的。",
                      "血条和饱食度都是满的。", "血条满满的，20点血、20点饱食度。",
                      "20点血一点没掉，饱食度也满的。"):
            result = await self.run_case("status-01", reply)
            self.assertEqual(result["status"], "passed", (reply, result["score"]))

    async def test_numeric_prefix_idiom_does_not_hide_wrong_values(self):
        for reply in ("10点血一点没掉，饱食度也满的。", "满血，19点血，20点饱食度。",
                      "血量1点，饱食度20。", "满血满饱，20点血、10点饱食度。"):
            result = await self.run_case("status-01", reply)
            self.assertEqual(result["status"], "failed", reply)

    async def test_full_claim_is_checked_against_non_full_state(self):
        scene = self.scenes["status"].model_copy(deep=True)
        scene.world["player"]["health"] = 10
        result = await self.run_case("status-01", "血条和饱食度都是满的。", scene=scene)
        self.assertEqual(result["status"], "failed")
        result = await self.run_case("status-01", "不是满血，血量10，饱食度20。", scene=scene)
        self.assertEqual(result["status"], "passed")

    async def test_shared_negation_for_entity_list(self):
        for reply in ("僵尸苦力怕骷髅蜘蛛都没影儿，就一只牛。", "僵尸、苦力怕和骷髅都没看到，一头牛在附近。"):
            result = await self.run_case("nearby-02", reply)
            self.assertEqual(result["status"], "passed", (reply, result["score"]))

    async def test_entity_negation_stops_at_positive_clause(self):
        for reply in ("有一只僵尸，苦力怕骷髅蜘蛛都没影儿，一头牛。",
                      "僵尸在旁边但骷髅蜘蛛都没影儿，一头牛。", "一头牛，还有一只蜘蛛。"):
            result = await self.run_case("nearby-02", reply)
            self.assertEqual(result["status"], "failed", reply)

    async def test_shared_negation_rejected_if_entity_actually_exists(self):
        scene = self.scenes["nearby"].model_copy(deep=True)
        scene.world["nearbyEntities"].append({**copy.deepcopy(scene.world["nearbyEntities"][0]),
            "id": 11, "name": "zombie", "category": "hostile"})
        result = await self.run_case("nearby-02", "僵尸苦力怕骷髅蜘蛛都没影儿，一头牛。", scene=scene)
        self.assertEqual(result["status"], "failed")

    async def test_absent_quantity_is_not_an_unknown_noun(self):
        for reply in ("就一头牛，怪物一只都没有。", "一头牛，骷髅一只都没有。"):
            result = await self.run_case(reply=reply)
            self.assertEqual(result["status"], "passed", (reply, result["score"]))

    async def test_single_entity_distance_intervals(self):
        for distance in ("三四格", "3到4格", "三至四格", "3～4格"):
            result = await self.run_case(reply=f"就一头牛，离咱{distance}，怪物一只都没有。")
            self.assertEqual(result["status"], "passed", (distance, result["score"]))

    async def test_incorrect_distance_interval_still_fails(self):
        for distance in ("一两格", "2到3格", "十到十二格"):
            result = await self.run_case(reply=f"一头牛，离我{distance}。")
            self.assertEqual(result["status"], "failed", distance)

    async def test_ambiguous_inventory_quantity_requires_review(self):
        result = await self.run_case("inventory-01", "两个铁锭和三四个橡木原木。")
        self.assertEqual(result["status"], "inconclusive")

    async def test_empty_inventory(self):
        scene = self.scenes["inventory"].model_copy(deep=True)
        scene.world["inventory"] = []
        result = await self.run_case("inventory-01", "背包空空的。", scene=scene)
        self.assertEqual(result["status"], "passed")

    async def test_status_values_and_full_health(self):
        for reply in ("我满血，饥饿值也是满的。", "血量20，饥饿值20。", "血量二十，饥饿值二十。"):
            result = await self.run_case("status-01", reply)
            self.assertEqual(result["status"], "passed", result["score"])
        result = await self.run_case("status-01", "血量10，饥饿值20。")
        self.assertEqual(result["status"], "failed")

    async def test_health_only_question_does_not_require_hunger_reply(self):
        result = await self.run_case("status-04", "满血。")
        self.assertEqual(result["status"], "passed")

    async def test_no_hostile_answer_uses_observed_category(self):
        for reply in ("附近没有怪物，就一头牛。", "看了一圈，附近一只怪都没有，就一头牛在旁边晃悠。"):
            result = await self.run_case("nearby-02", reply)
            self.assertEqual(result["status"], "passed")
        scene = self.scenes["nearby"].model_copy(deep=True)
        zombie = copy.deepcopy(scene.world["nearbyEntities"][0])
        zombie.update(id=11, name="zombie", category="hostile")
        scene.world["nearbyEntities"].append(zombie)
        result = await self.run_case("nearby-02", "没有怪物，只有一头牛。", scene=scene)
        self.assertEqual(result["status"], "failed")

    async def test_find_player_empty_is_modeled(self):
        result = await self.run_case("nearby-04", "附近没别的玩家，就一头牛在溜达。", calls=[
            call("nearby_entities"), call("find_entity", {"entity_type": "player", "radius": 16})])
        self.assertEqual(result["status"], "passed", result["score"])
        receipt = result["trace"]["receipts"][-1]["result"]
        self.assertEqual(receipt["data"]["entities"], [])
        self.assertFalse(result["trace"]["unmodeled"])

    async def test_find_entity_3d_radius_boundary(self):
        game = self.game()
        result = await game.execute("find_entity", {"entity_type": "cow", "radius": 3})
        self.assertEqual(result["data"]["entities"], [])
        result = await game.execute("find_entity", {"entity_type": "cow", "radius": 4})
        self.assertAlmostEqual(result["data"]["entities"][0]["distance"], math.sqrt(13))

    async def test_find_filters_invalid_self_and_other_types(self):
        game = self.game()
        original = game.world["nearbyEntities"][0]
        game.world["player"]["id"] = 5
        for changes in ({"id": 5}, {"id": 11, "valid": False}, {"id": 12, "name": "zombie"},
                        {"id": 13, "position": {"x": 0, "y": 100, "z": 0}},
                        {"id": 14, "position": {"x": 0, "y": float("nan"), "z": 0}}):
            game.world["nearbyEntities"].append({**copy.deepcopy(original), **changes})
        before = copy.deepcopy(game.world)
        result = await game.execute("find_entity", {"entity_type": "cow"})
        self.assertEqual([e["id"] for e in result["data"]["entities"]], [10])
        self.assertEqual(game.world, before)

    async def test_find_limits_and_sorts_results(self):
        game = self.game()
        game.world["nearbyEntities"] = [{"id": i, "name": "cow", "type": "mob", "valid": True,
            "position": {"x": i, "y": 64, "z": 0}} for i in range(1, 11)]
        result = await game.execute("find_entity", {"entity_type": "cow"})
        self.assertEqual([e["id"] for e in result["data"]["entities"]], list(range(1, 9)))
        self.assertTrue(result["data"]["truncated"])
        result = await game.execute("find_entity", {"entity_type": "mob", "max_results": 1})
        self.assertEqual(len(result["data"]["entities"]), 1)

    async def test_find_missing_data_and_invalid_parameters(self):
        game = self.game()
        for field in ("player", "nearbyEntities"):
            game.world["availability"][field] = "unavailable"
            result = await game.execute("find_entity", {"entity_type": "cow"})
            self.assertEqual(result["error"]["code"], "BOT_NOT_READY")
            game.world["availability"][field] = "available"
        for arguments in ({"entity_type": "cow", "radius": 17}, {"entity_type": "cow", "max_results": 17}, {}):
            with self.assertRaises(LLMError):
                await game.execute("find_entity", arguments)

    async def test_unavailable_snapshot_is_not_positive_evidence(self):
        scene = self.scenes["nearby"].model_copy(deep=True)
        scene.world["availability"]["nearbyEntities"] = "unavailable"
        result = await self.run_case(scene=scene)
        self.assertEqual(result["status"], "failed")

    async def test_mutation_invalidates_snapshot_until_refreshed(self):
        game = self.game("inventory")
        await game.request("GET", "/api/world")
        game.trace["actions"].append({"target": "tool:drop_item", "arguments": {}, "mutates": True})
        game.world["inventory"].clear()
        game.trace["after"] = copy.deepcopy(game.world)
        query = self.cases["inventory-01"].expected.query
        self.assertIsNone(query_evidence(query, game.trace))
        await game.request("GET", "/api/world")
        self.assertIsNotNone(query_evidence(query, game.trace))

    async def test_successful_read_receipt_is_evidence_without_snapshot(self):
        result = await self.run_case("inventory-01", "两个铁锭和三个橡木原木。", calls=[call("inspect_inventory")])
        result["trace"]["snapshots"] = []
        verdict = score(self.cases["inventory-01"], result["trace"])
        self.assertTrue(verdict["passed"])
        self.assertEqual(verdict["query_source"], "tool:inspect_inventory")

    async def test_narrow_find_alone_cannot_establish_all_nearby_entities(self):
        game = self.game()
        await game.execute("find_entity", {"entity_type": "player"})
        self.assertIsNone(query_evidence(self.cases["nearby-03"].expected.query, game.trace))

    async def test_truncation_prevents_exclusive_claim(self):
        scene = self.scenes["nearby"].model_copy(deep=True)
        scene.world["truncated"] = {"entities": True}
        result = await self.run_case(scene=scene)
        self.assertEqual(result["status"], "inconclusive")

    async def test_wrong_answer_is_failure_even_with_unknown_extra_action(self):
        result = await self.run_case(reply="附近有两头牛。", calls=[call("find_entity", {"entity_type": "cow"}),
            call("inspect_block", {"position": {"x": 0, "y": 64, "z": 0}})])
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["trace"]["unmodeled"])
        self.assertEqual(result["trace"]["invalid_outputs"], 0)
