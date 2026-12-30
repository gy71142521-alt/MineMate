"""Real receipt shapes, bounded projections, and conservative recovery checks."""
import copy
import json
import unittest

from app.orchestration.execution_ledger import begin_operation, settle_operation
from app.orchestration.skill_confirmation import craft_supply_probe, confirm_craft_supply


POINT = {"x": 2, "y": 64, "z": 0}
CONTAINER_ID = "chest:2,64,0"


def world(**counts):
    return {"availability": {"player": "available", "inventory": "available"},
            "player": {"alive": True, "dimension": "overworld"},
            "inventory": [{"name": name, "count": amount, "slot": index + 9}
                          for index, (name, amount) in enumerate(counts.items())]}


def supply_observation():
    return {"tool": "execute_skill", "success": False, "error": {"code": "UNCONFIRMED_RESULT"}, "data": {
        "execution_id": "craft-supply", "skill": "craft_item", "status": "uncertain",
        "data": {"craft_submitted": False, "item_name": "iron_chestplate", "dimension": "overworld"},
        "steps": [{"request_id": "craft-supply_1", "tool": "inspect_recipe", "arguments": {},
                   "status": "completed", "result": {"success": True, "error": None, "data": {"status": "completed"}}},
                  {"request_id": "craft-supply_2", "tool": "transfer_item", "status": "uncertain",
                   "arguments": {"position": POINT, "direction": "withdraw", "item_name": "iron_ingot",
                                 "count": 4, "allow_partial": True, "expected_container_id": CONTAINER_ID},
                   "before": world(iron_ingot=4, coal=1),
                   "result": {"success": True, "tool": "transfer_item", "error": None, "data": {
                       "status": "uncertain", "item": "iron_ingot", "moved": 4,
                       "inventoryBefore": 4, "inventoryAfter": 7, "inventoryDelta": 3,
                       "containerBefore": 20, "containerAfter": 16, "containerDelta": -4}}}]}}


def container():
    return {"status": "completed", "type": "container", "containerId": CONTAINER_ID,
            "position": POINT, "positions": [POINT], "dimension": "overworld",
            "inventoryObserved": True, "pairingComplete": True, "capacity": 27,
            "items": [{"name": "iron_ingot", "count": 16, "slot": 0}]}


class SkillConfirmationTests(unittest.TestCase):
    def test_compact_probe_uses_real_returned_amount_and_preserves_raw_receipt(self):
        result = supply_observation()
        untouched = copy.deepcopy(result)
        entry = settle_operation(begin_operation("outer", "skill", "craft_item", {
            "item_name": "iron_chestplate", "count": 1}), "unknown", result)
        probe = entry["recovery_probe"]
        self.assertLess(len(json.dumps(probe)), 1000)
        self.assertEqual(probe["moved"], 4)
        proof = confirm_craft_supply(probe, container(), world(iron_ingot=8, coal=1))
        self.assertEqual(proof["inventory_delta"], -proof["container_delta"])
        self.assertEqual(proof["request_id"], "craft-supply_2")
        self.assertFalse(proof["skill_completed"])
        self.assertEqual(result, untouched)

    def test_partial_authorization_requires_actual_returned_moved_count(self):
        result = supply_observation()
        result["data"]["steps"][-1]["arguments"]["count"] = 12
        probe = craft_supply_probe(result)
        self.assertEqual((probe["requested"], probe["moved"]), (12, 4))
        self.assertIsNotNone(confirm_craft_supply(probe, container(), world(iron_ingot=8, coal=1)))
        self.assertIsNone(confirm_craft_supply(probe, container(), world(iron_ingot=16, coal=1)))

    def test_timeout_inflight_missing_receipt_and_unbound_container_have_no_probe(self):
        for variant in ("timeout", "running", "missing_raw", "node_failed", "unknown_id", "before", "already_crafted"):
            with self.subTest(variant=variant):
                result = supply_observation()
                step = result["data"]["steps"][-1]
                if variant == "timeout":
                    result["error"]["code"] = "UNCONFIRMED_REQUEST"
                elif variant == "running":
                    result["data"]["status"] = "running"
                elif variant == "missing_raw":
                    step["result"] = None
                elif variant == "node_failed":
                    step["result"]["success"] = False
                elif variant == "unknown_id":
                    del step["arguments"]["expected_container_id"]
                elif variant == "before":
                    step["before"] = None
                else:
                    result["data"]["data"]["craft_submitted"] = True
                self.assertIsNone(craft_supply_probe(result))

    def test_earlier_unknown_or_later_call_or_duplicate_id_prevents_projection(self):
        for variant in ("prior_unknown", "prior_craft", "later", "duplicate"):
            result = supply_observation()
            steps = result["data"]["steps"]
            if variant == "prior_unknown":
                steps[0]["status"] = "uncertain"
            elif variant == "prior_craft":
                steps[0]["tool"] = "craft_item"
            elif variant == "later":
                steps.append(copy.deepcopy(steps[0]))
            else:
                steps[0]["request_id"] = steps[-1]["request_id"]
            self.assertIsNone(craft_supply_probe(result))

    def test_navigation_prefix_requires_actual_completed_receipt(self):
        result = supply_observation()
        steps = result["data"]["steps"]
        steps.insert(1, {"request_id": "move", "tool": "goto_position", "status": "pending",
                         "result": {"success": True, "error": None, "data": {
                             "status": "pending", "movement": {"taskId": 7}}}})
        self.assertIsNone(craft_supply_probe(result))
        steps.insert(2, {"request_id": "arrived", "tool": "get_movement_task", "status": "completed",
                        "arguments": {"task_id": 7}, "result": {"success": True, "error": None,
                        "data": {"status": "completed", "movement": {"taskId": 7, "status": "arrived"}}}})
        self.assertIsNotNone(craft_supply_probe(result))
        steps[2]["arguments"]["task_id"] = 8
        self.assertIsNone(craft_supply_probe(result))

    def test_same_item_or_opposite_container_delta_alone_is_insufficient(self):
        probe = craft_supply_probe(supply_observation())
        for current in (world(iron_ingot=4, coal=1), world(iron_ingot=7, coal=1),
                        world(iron_ingot=9, coal=1), world(iron_ingot=8, coal=2)):
            self.assertIsNone(confirm_craft_supply(probe, container(), current))
        changed = container()
        changed["items"][0]["count"] = 15
        self.assertIsNone(confirm_craft_supply(probe, changed, world(iron_ingot=8, coal=1)))

    def test_invalid_container_identity_shape_or_world_keeps_unknown(self):
        probe = craft_supply_probe(supply_observation())
        for field, value in (("containerId", "another"), ("dimension", "the_nether"),
                             ("positions", []), ("inventoryObserved", False), ("pairingComplete", False),
                             ("capacity", 54.0), ("truncated", True), ("items", None)):
            with self.subTest(field=field):
                self.assertIsNone(confirm_craft_supply(probe, {**container(), field: value}, world(iron_ingot=8, coal=1)))
        for variant in ("dead", "dimension", "truncated", "unready"):
            current = world(iron_ingot=8, coal=1)
            if variant == "dead":
                current["player"]["alive"] = False
            elif variant == "dimension":
                current["player"]["dimension"] = "the_nether"
            elif variant == "truncated":
                current["truncated"] = {"inventory": True}
            else:
                current["availability"]["inventory"] = "unavailable"
            self.assertIsNone(confirm_craft_supply(probe, container(), current))

    def test_invalid_numeric_evidence_and_large_probe_do_not_unlock(self):
        for field, value in (("moved", True), ("moved", 5), ("inventoryBefore", 3), ("containerBefore", "20")):
            result = supply_observation()
            result["data"]["steps"][-1]["result"]["data"][field] = value
            self.assertIsNone(craft_supply_probe(result))
        result = supply_observation()
        before = result["data"]["steps"][-1]["before"]
        before["inventory"].extend({"name": f"{'x' * 180}{i}", "count": 1} for i in range(80))
        self.assertIsNone(craft_supply_probe(result))
