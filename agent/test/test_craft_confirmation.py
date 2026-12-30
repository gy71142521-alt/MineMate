"""Only observed complete material/product deltas can release a craft barrier."""
import copy
import unittest

from app.orchestration.craft_confirmation import confirm_checkpoint_craft, confirm_returned_craft
from app.orchestration.lifecycle import stopped


def world(**counts):
    return {"availability": {"player": "available", "inventory": "available"},
            "player": {"alive": True, "dimension": "overworld"}, "inventory": [
                {"name": name, "count": count, "slot": i + 9} for i, (name, count) in enumerate(counts.items())]}


def craft_observation():
    before = world(oak_log=2, iron_ingot=3)
    return {"tool": "execute_skill", "success": False, "error": {"code": "UNCONFIRMED_RESULT"}, "data": {
        "skill": "craft_item", "status": "uncertain", "data": {
            "craft_submitted": True, "item_name": "oak_planks", "dimension": "overworld", "recipe": {
                "output": {"name": "oak_planks", "count": 8},
                "delta": [{"name": "oak_log", "count": -2}, {"name": "oak_planks", "count": 8}]}},
        "steps": [{"request_id": "original_1", "tool": "inspect_recipe", "status": "completed",
                   "result": {"success": True, "data": {"status": "completed"}}},
                  {"request_id": "original_2", "tool": "craft_item", "status": "uncertain",
                   "before": before, "arguments": {"item_name": "oak_planks", "count": 8},
                   "result": {"tool": "craft_item", "success": True, "error": None, "data": {
                       "status": "uncertain", "item": "oak_planks", "expected": 8, "actualIncrease": 4}}}]}}


class CraftConfirmationTests(unittest.TestCase):
    def test_exact_consumption_and_output_return_small_read_only_evidence(self):
        result = craft_observation()
        snapshot = world(oak_planks=8, iron_ingot=3)
        untouched = copy.deepcopy((result, snapshot))
        evidence = confirm_returned_craft(result, snapshot)
        self.assertEqual(evidence["item_name"], "oak_planks")
        self.assertEqual(evidence["current_count"], 8)
        self.assertEqual(evidence["request_id"], "original_2")
        self.assertEqual((result, snapshot), untouched)

    def test_product_alone_or_partial_output_or_other_changed_items_is_insufficient(self):
        for snapshot in (world(oak_log=2, oak_planks=8, iron_ingot=3),
                         world(oak_log=1, oak_planks=4, iron_ingot=3),
                         world(oak_planks=8, iron_ingot=2), world(oak_planks=12, iron_ingot=3)):
            with self.subTest(snapshot=snapshot):
                self.assertIsNone(confirm_returned_craft(craft_observation(), snapshot))

    def test_timeout_failed_or_missing_node_receipt_cannot_be_confirmed(self):
        for code in ("TASK_TIMEOUT", "UNCONFIRMED_REQUEST", "EXECUTION_FAILED"):
            result = craft_observation()
            result["error"]["code"] = code
            self.assertIsNone(confirm_returned_craft(result, world(oak_planks=8, iron_ingot=3)))
        for field, value in (("success", False), ("error", {"code": "TIMEOUT"}), ("data", None)):
            result = craft_observation()
            result["data"]["steps"][-1]["result"][field] = value
            self.assertIsNone(confirm_returned_craft(result, world(oak_planks=8, iron_ingot=3)))

    def test_earlier_unknown_or_multiple_craft_steps_require_inspection(self):
        for variant in ("prior", "duplicate", "later"):
            result = craft_observation()
            steps = result["data"]["steps"]
            if variant == "prior":
                steps[0]["status"] = "uncertain"
            elif variant == "duplicate":
                steps.insert(0, copy.deepcopy(steps[-1]))
            else:
                steps.append(copy.deepcopy(steps[0]))
            self.assertIsNone(confirm_returned_craft(result, world(oak_planks=8, iron_ingot=3)))

    def test_world_unready_changed_dimension_or_incomplete_inventory_rejected(self):
        for variant in ("dimension", "dead", "truncated", "inventory", "player"):
            snapshot = world(oak_planks=8, iron_ingot=3)
            if variant == "dimension":
                snapshot["player"]["dimension"] = "the_nether"
            elif variant == "dead":
                snapshot["player"]["alive"] = False
            elif variant == "truncated":
                snapshot["truncated"] = {"inventory": True}
            else:
                snapshot["availability"][variant] = "unavailable"
            self.assertIsNone(confirm_returned_craft(craft_observation(), snapshot))

    def test_no_proof_from_invalid_metadata_or_recipe_or_model_only_status(self):
        for variant in ("missing_before", "missing_recipe", "invalid_delta", "no_input", "count", "submitted"):
            result = craft_observation()
            if variant == "missing_before":
                result["data"]["steps"][-1]["before"] = None
            elif variant == "missing_recipe":
                del result["data"]["data"]["recipe"]
            elif variant == "invalid_delta":
                result["data"]["data"]["recipe"]["delta"][0]["count"] = "-2"
            elif variant == "no_input":
                result["data"]["data"]["recipe"]["delta"] = [{"name": "oak_planks", "count": 8}]
            elif variant == "count":
                result["data"]["steps"][-1]["arguments"]["count"] = True
            else:
                result["data"]["data"]["craft_submitted"] = False
            self.assertIsNone(confirm_returned_craft(result, world(oak_planks=8, iron_ingot=3)))

    def test_checkpoint_only_reconciles_one_terminal_unknown_and_never_running(self):
        lifecycle = stopped("partial", game_goal=True, unsettled=True).model_dump()
        checkpoint = {"lifecycle": lifecycle, "recovery_tool_results": [craft_observation()]}
        snapshot = world(oak_planks=8, iron_ingot=3)
        self.assertIsNotNone(confirm_checkpoint_craft(checkpoint, snapshot))
        checkpoint["recovery_tool_results"].append({"error": {"code": "TIMEOUT"}})
        self.assertIsNone(confirm_checkpoint_craft(checkpoint, snapshot))
        checkpoint["recovery_tool_results"].pop()
        checkpoint["lifecycle"]["state"] = "running"
        self.assertIsNone(confirm_checkpoint_craft(checkpoint, snapshot))
