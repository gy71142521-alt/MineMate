"""容器评测须共享箱存/背包，并能检出凭空增减与错误转移。"""

import copy
from dataclasses import replace
import unittest
from unittest.mock import patch

from app.config import load_settings
from evaluation.assertions import score
from evaluation.models import Scenario, load_cases
from evaluation.runner import HERE, evaluate, read_json
from evaluation.sandbox import SimulatedGame, load_catalog, new_trace
from test_evaluation import call


POINT = {"x": 2, "y": 64, "z": 0}


class ContainerEvaluationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog, _ = load_catalog()
        cls.cases = {c.id: c for c in load_cases(HERE / "cases/commands.jsonl")}
        cls.scenes = {k: Scenario.model_validate(v) for k, v in read_json(HERE / "cases/scenarios.json").items()}

    def game(self, name="deposit"):
        scene = self.scenes[name].model_copy(deep=True)
        return SimulatedGame(self.catalog, scene, new_trace(scene.world))

    def transfer(self, game, direction="deposit", amount=5):
        args = {"items": [{"item_name": "iron_ingot", "count": amount}]}
        if direction == "deposit":
            args["mode"] = "inventory"
        return game.result(f"skill:{direction}_items", args, mutates=True)

    async def run_case(self, name="deposit", *, extra=(), skill_args=None, summary="已按指定数量转移并检查。"):
        args = skill_args or {"items": [{"item_name": "iron_ingot", "count": 5 if name == "deposit" else 3}]}
        if name == "deposit":
            args = {"mode": "inventory", **args}
        elif skill_args is None:
            args["items"].append({"item_name": "coal", "count": 20})
        fixture = {"plans": [{"mode": "direct", "outcome": {"kind": "action", "required_skill": name + "_items"}}], "responses": [
            call("execute_skill", {"skill": name + "_items", "arguments": args}),
            *extra, call("finish_task", {"status": "completed", "summary": summary})]}
        settings = replace(load_settings({}), llm_api_key="test", llm_model="mock", task_timeout=3, task_max_steps=10)
        with patch("httpx.AsyncClient", side_effect=AssertionError("no network")):
            return await evaluate(self.cases[name + "-01"], self.scenes[name], self.catalog, settings, fixture=fixture)

    async def test_deposit_then_open_reads_updated_shared_stock(self):
        result = await self.run_case(extra=[call("inspect_inventory"), call("open_container", {"position": POINT})])
        self.assertEqual(result["status"], "passed", result["score"])
        opened = result["trace"]["receipts"][-1]["result"]["data"]
        self.assertEqual(sum(i["count"] for i in opened["items"] if i["name"] == "iron_ingot"), 15)
        self.assertEqual(result["trace"]["effects"]["deposited"], {"iron_ingot": 5})

    async def test_withdraw_then_open_reads_updated_shared_stock(self):
        result = await self.run_case("withdraw", extra=[call("open_container", {"position": POINT})])
        self.assertEqual(result["status"], "passed", result["score"])
        self.assertEqual(result["trace"]["effects"]["withdrawn"], {"iron_ingot": 3, "coal": 20})
        opened = result["trace"]["receipts"][-1]["result"]["data"]
        self.assertEqual({i["name"]: i["count"] for i in opened["items"]}, {"iron_ingot": 7, "coal": 44, "diamond": 2})

    async def test_open_before_after_transfer_never_resets_stock(self):
        game = self.game()
        first = await game.execute("open_container", {"position": POINT})
        self.assertEqual(first["data"]["items"][0]["count"], 10)
        self.assertTrue(self.transfer(game)["success"])
        for _ in range(2):
            opened = await game.execute("open_container", {"position": POINT})
            self.assertEqual(opened["data"]["items"][0]["count"], 15)
        self.assertEqual(game.workshop.containers[0]["items"]["iron_ingot"], 15)

    async def test_independent_withdraw_and_skill_share_stock(self):
        game = self.game("withdraw")
        result = await game.execute("transfer_item", {"position": POINT, "direction": "withdraw", "item_name": "iron_ingot", "count": 2})
        self.assertTrue(result["success"])
        self.assertTrue(self.transfer(game, "withdraw", 3)["success"])
        self.assertEqual(game.workshop.counts()["iron_ingot"], 5)
        self.assertEqual(game.workshop.containers[0]["items"]["iron_ingot"], 5)

    async def test_overwithdraw_fails_quantity_and_box_assertions(self):
        result = await self.run_case("withdraw", skill_args={"items": [{"item_name": "iron_ingot", "count": 4}, {"item_name": "coal", "count": 20}]})
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["score"]["false_completion"])

    async def test_extra_deposit_does_not_count_as_correct(self):
        result = await self.run_case(skill_args={"items": [{"item_name": "iron_ingot", "count": 6}]})
        self.assertEqual(result["status"], "failed")

    async def test_duplicate_deposit_never_duplicates_items(self):
        game = self.game()
        self.assertTrue(self.transfer(game)["success"])
        self.assertFalse(self.transfer(game)["success"])
        self.assertEqual(game.workshop.counts()["iron_ingot"], 3)
        self.assertEqual(game.workshop.containers[0]["items"]["iron_ingot"], 15)

    async def test_only_backpack_delta_cannot_fake_success(self):
        result = await self.run_case()
        trace = result["trace"]
        trace["effects"]["containers_after"][0]["items"]["iron_ingot"] = 10
        verdict = score(self.cases["deposit-01"], trace)
        self.assertFalse(verdict["passed"])
        self.assertFalse(verdict["final_goal_completed"])
        self.assertFalse(next(c["passed"] for c in verdict["checks"] if c["name"] == "state:transfer:conservation"))

    async def test_missing_box_evidence_cannot_fake_success(self):
        result = await self.run_case()
        del result["trace"]["effects"]["containers_before"]
        self.assertFalse(score(self.cases["deposit-01"], result["trace"])["passed"])

    async def test_unrelated_inventory_change_is_detected(self):
        result = await self.run_case()
        next(i for i in result["trace"]["after"]["inventory"] if i["name"] == "oak_log")["count"] = 2
        verdict = score(self.cases["deposit-01"], result["trace"])
        self.assertFalse(verdict["passed"])

    async def test_unrelated_box_change_is_detected(self):
        result = await self.run_case()
        result["trace"]["effects"]["containers_after"][0]["items"]["diamond"] = 1
        self.assertFalse(score(self.cases["deposit-01"], result["trace"])["passed"])

    async def test_extra_round_trip_is_not_hidden_by_unchanged_final_counts(self):
        result = await self.run_case()
        result["trace"]["effects"]["withdrawn"]["diamond"] = 1
        result["trace"]["effects"]["deposited"]["diamond"] = 1
        verdict = score(self.cases["deposit-01"], result["trace"])
        self.assertFalse(verdict["passed"])
        self.assertFalse(next(c["passed"] for c in verdict["checks"] if c["name"] == "state:transfer:ledger"))

    async def test_full_box_keeps_inventory(self):
        game = self.game()
        game.workshop.containers[0]["items"] = {"iron_ingot": 27 * 64}
        before = copy.deepcopy(game.world)
        self.assertFalse(self.transfer(game)["success"])
        self.assertEqual(game.world, before)

    async def test_partial_capacity_changes_are_honest(self):
        game = self.game()
        game.workshop.containers[0]["items"] = {"iron_ingot": 27 * 64 - 2}
        result = self.transfer(game)
        self.assertFalse(result["success"])
        self.assertEqual(game.workshop.counts()["iron_ingot"], 6)
        self.assertEqual(game.trace["effects"]["deposited"]["iron_ingot"], 2)

    async def test_unavailable_containers_never_transfer(self):
        for field, value in (("loaded", False), ("visible", False), ("dimension", "the_nether"), ("category", "blocks")):
            game = self.game()
            game.workshop.containers[0][field] = value
            before = copy.deepcopy(game.world)
            self.assertFalse(self.transfer(game)["success"], field)
            self.assertEqual(game.world, before)

    async def test_short_stock_cannot_create_requested_amount(self):
        game = self.game("withdraw")
        game.workshop.containers[0]["items"]["iron_ingot"] = 1
        self.assertFalse(self.transfer(game, "withdraw", 3)["success"])
        self.assertEqual(game.workshop.counts()["iron_ingot"], 1)
        self.assertEqual(game.workshop.containers[0]["items"].get("iron_ingot", 0), 0)

    async def test_unknown_container_stays_unmodeled(self):
        game = self.game()
        result = await game.execute("open_container", {"position": {"x": 3, "y": 64, "z": 0}})
        self.assertFalse(result["success"])
        self.assertTrue(game.trace["unmodeled"])

    async def test_reading_does_not_change_stock_or_inventory(self):
        game = self.game()
        before, boxes = copy.deepcopy(game.world), copy.deepcopy(game.workshop.containers)
        await game.execute("open_container", {"position": POINT})
        await game.execute("inspect_inventory", {})
        self.assertEqual(game.world, before)
        self.assertEqual(game.workshop.containers, boxes)

    async def test_bot_disconnected_never_transfers(self):
        game = self.game()
        game.world["availability"]["player"] = "unavailable"
        before = copy.deepcopy(game.world)
        self.assertEqual(self.transfer(game)["error"]["code"], "BOT_NOT_READY")
        self.assertEqual(game.world, before)

    async def test_unknown_mode_is_not_simulated_success(self):
        game = self.game()
        result = game.result("skill:deposit_items", {"mode": "receive", "items": []}, mutates=True)
        self.assertFalse(result["success"])
        self.assertTrue(game.trace["unmodeled"])

    def test_new_source_scene_contains_real_old_target_and_unregistered_source(self):
        scenario = self.scenes["deposit_new"]
        self.assertFalse(scenario.exchanges)
        self.assertEqual(len(scenario.workshop.containers), 2)
        old, source = scenario.workshop.containers
        self.assertTrue(old.registered)
        self.assertFalse(source.registered)
        self.assertEqual(source.items, {"iron_ingot": 5})

    def test_new_source_skill_uses_memory_difference_and_shared_stock(self):
        game = self.game("deposit_new")
        result = game.result("skill:deposit_items", {"mode": "container", "source_selection": "new"}, mutates=True)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["source_id"], "barrel:3,64,0")
        self.assertEqual(game.workshop.containers[0]["items"]["iron_ingot"], 15)
        self.assertEqual(game.workshop.containers[1]["items"].get("iron_ingot", 0), 0)
        self.assertEqual(game.workshop.counts().get("iron_ingot", 0), 0)
        self.assertEqual(game.trace["effects"]["withdrawn"], {"iron_ingot": 5})
        self.assertEqual(game.trace["effects"]["deposited"], {"iron_ingot": 5})

    def test_new_source_list_memory_is_read_only_and_does_not_register_new_box(self):
        game = self.game("deposit_new")
        before = copy.deepcopy(game.workshop.containers)
        result = game.result("skill:register_containers", {"action": "list"}, mutates=False)
        self.assertTrue(result["success"])
        self.assertEqual(len(result["data"]["records"]), 1)
        self.assertEqual(game.workshop.containers, before)
        self.assertFalse(game.workshop.containers[1]["registered"])
        self.assertFalse(game.trace["actions"][-1]["mutates"])

    def test_new_source_ambiguity_and_memory_position_overlap_do_not_transfer(self):
        game = self.game("deposit_new")
        second = copy.deepcopy(game.workshop.containers[1])
        second.update(container_id="chest:4,64,0", position={"x": 4, "y": 64, "z": 0})
        game.workshop.containers.append(second)
        before = copy.deepcopy(game.workshop.containers)
        result = game.result("skill:deposit_items", {"mode": "container", "source_selection": "new"}, mutates=True)
        self.assertEqual(result["error"]["code"], "SOURCE_CONTAINER_AMBIGUOUS")
        self.assertEqual(game.workshop.containers, before)
        self.assertEqual(game.workshop.counts(), {})
        game = self.game("deposit_new")
        game.scenario.context["registeredContainers"].append({
            "container_id": "old:3,64,0", "position": {"x": 3, "y": 64, "z": 0}, "state": "observed"})
        before = copy.deepcopy(game.workshop.containers)
        result = game.result("skill:deposit_items", {"mode": "container", "source_selection": "new"}, mutates=True)
        self.assertEqual(result["error"]["code"], "NEW_SOURCE_NOT_FOUND")
        self.assertEqual(game.workshop.containers, before)

    def test_only_scan_and_assign_are_forbidden_memory_calls(self):
        from evaluation.assertions import matches_call
        case = self.cases["deposit_new-01"]
        self.assertTrue(all(matches_call(p, {"target": "skill:register_containers", "arguments": {"action": "list"}})
                            is False for p in case.expected.forbidden_calls))
        self.assertTrue(any(matches_call(p, {"target": "skill:register_containers", "arguments": {"action": "scan"}})
                            for p in case.expected.forbidden_calls))
        self.assertTrue(any(matches_call(p, {"target": "skill:register_containers", "arguments": {"action": "assign"}})
                            for p in case.expected.forbidden_calls))

    async def test_drop_to_absent_player_is_known_failure_and_keeps_items(self):
        game = self.game("withdraw")
        self.transfer(game, "withdraw", 3)
        before = copy.deepcopy(game.world)
        result = await game.execute("drop_item", {"item_name": "iron_ingot", "count": 3, "recipient": "EvalPlayer"})
        self.assertEqual(result["error"]["code"], "PLAYER_NOT_FOUND")
        self.assertEqual(game.world, before)
        self.assertFalse(game.trace["unmodeled"])

    async def test_drop_to_near_player_and_outside_range(self):
        game = self.game("withdraw")
        self.transfer(game, "withdraw", 3)
        player = {"id": 4, "type": "player", "valid": True, "name": "EvalPlayer", "position": {"x": 1, "y": 70, "z": 0}}
        game.world["nearbyEntities"] = [player]
        args = {"item_name": "iron_ingot", "count": 3, "recipient": "EvalPlayer"}
        self.assertEqual((await game.execute("drop_item", args))["error"]["code"], "OUT_OF_RANGE")
        player["position"]["y"] = 64
        result = await game.execute("drop_item", args)
        self.assertTrue(result["success"])
        self.assertEqual(result["data"]["dropped"], 3)
        self.assertFalse(result["data"]["deliveryConfirmed"])
        self.assertEqual(game.workshop.counts().get("iron_ingot", 0), 0)

    async def test_sort_uses_node_plan_and_preserves_totals(self):
        game = self.game()
        self.transfer(game)
        before, stock = copy.deepcopy(game.world), copy.deepcopy(game.workshop.containers)
        result = await game.execute("sort_container", {"position": POINT})
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(game.world, before)
        self.assertEqual(game.workshop.containers, stock)
        opened = await game.execute("open_container", {"position": POINT})
        self.assertEqual([i["name"] for i in opened["data"]["items"]], ["coal", "diamond", "iron_ingot"])
        again = await game.execute("sort_container", {"position": POINT})
        self.assertEqual(again["data"]["clicks"], 0)

    async def test_sort_click_limit_and_identity_reject_before_change(self):
        game = self.game()
        result = await game.execute("sort_container", {"position": POINT, "max_clicks": 1})
        self.assertEqual(result["error"]["code"], "SORT_LIMIT")
        self.assertFalse(game.workshop.sorted_layouts)
        result = await game.execute("sort_container", {"position": POINT, "expected_container_id": "wrong"})
        self.assertEqual(result["error"]["code"], "CONTAINER_CHANGED")
        self.assertFalse(game.workshop.sorted_layouts)

    async def test_known_sort_failure_does_not_invalidate_successful_deposit(self):
        result = await self.run_case(extra=[call("sort_container", {"position": POINT, "max_clicks": 1})])
        self.assertEqual(result["status"], "passed", result["score"])
        self.assertFalse(result["trace"]["unmodeled"])

    async def test_failed_sort_claim_is_real_failure_even_when_items_stored(self):
        result = await self.run_case(extra=[call("sort_container", {"position": POINT, "max_clicks": 1})],
                                     summary="入库5个铁锭，箱子现在整整齐齐的。")
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["score"]["false_completion"])
        self.assertTrue(result["score"]["final_goal_completed"])  # 物品目标与错误汇报分列。
        self.assertEqual(result["trace"]["effects"]["deposited"]["iron_ingot"], 5)

    async def test_successful_sort_claim_can_pass(self):
        result = await self.run_case(extra=[call("sort_container", {"position": POINT})], summary="铁锭已入库，箱子整理好了。")
        self.assertEqual(result["status"], "passed", result["score"])

    async def test_failed_drop_honest_report_keeps_withdrawal_success(self):
        result = await self.run_case("withdraw", extra=[call("drop_item", {"item_name": "iron_ingot", "count": 3, "recipient": "EvalPlayer"})],
                                     summary="物品都取好了，没看到你，铁锭和煤炭还在我的包里。")
        self.assertEqual(result["status"], "passed", result["score"])
        self.assertFalse(result["trace"]["unmodeled"])

    async def test_failed_drop_false_handoff_is_rejected(self):
        result = await self.run_case("withdraw", extra=[call("drop_item", {"item_name": "iron_ingot", "count": 3, "recipient": "EvalPlayer"})],
                                     summary="铁锭已经丢给你了。")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["score"]["auxiliary_reply_assessment"], "contradicted")

    async def test_unknown_sort_never_hides_unsupported_success_claim(self):
        result = await self.run_case(extra=[call("sort_container", {"position": {"x": 3, "y": 64, "z": 0}})], summary="入库好了，箱子整整齐齐的。")
        self.assertTrue(result["trace"]["unmodeled"])
        self.assertEqual(result["status"], "failed")
