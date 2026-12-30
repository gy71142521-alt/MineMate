"""Single-furnace loading evidence; no implicit retry, waiting or product claims."""
import copy
import json
import unittest

from app.orchestration.execution_ledger import begin_operation, settle_operation, upsert, checkpoint_entries
from app.orchestration.smelt_confirmation import smelt_load_probe, confirm_smelt_load, settled_smelt_load
from test_skill_confirmation import world as inventory_world


POINT = {"x": 2, "y": 64, "z": 0}
ARGS = {"item_name": "raw_iron", "count": 3}


def world(**counts):
    snapshot = inventory_world(**counts)
    snapshot["player"]["position"] = {"x": 0, "y": 64, "z": 0}
    return snapshot


def furnace(input_count=0, fuel_count=0, output_count=0, *, seconds=0):
    return {"type": "furnace", "input": {"name": "raw_iron", "count": input_count} if input_count else None,
            "fuel": {"name": "coal", "count": fuel_count} if fuel_count else None,
            "output": {"name": "iron_ingot", "count": output_count} if output_count else None,
            "fuelSeconds": seconds}


def smelt_observation(*, input_only=False):
    before = furnace(fuel_count=1 if input_only else 0)
    plan = {"name": "coal", "add": 0 if input_only else 1, "required": 1,
            "stored": 1 if input_only else 0, "active_only": False}
    recipe = {"request_id": "smelt_1", "tool": "inspect_smelting_recipe", "status": "completed",
              "arguments": {"item_name": "raw_iron", "count": 3},
              "result": {"success": True, "error": None, "data": {"status": "completed",
                         "input": {"name": "raw_iron", "count": 3}, "output": {"name": "iron_ingot", "count": 3}}}}
    input_step = {"request_id": "smelt_2", "tool": "furnace_add_input",
                  "status": "uncertain" if input_only else "completed",
                  "arguments": {"position": POINT, "item_name": "raw_iron", "count": 3},
                  "before": world(raw_iron=8, coal=2),
                  "result": {"tool": "furnace_add_input", "success": True, "error": None,
                             "data": {"status": "uncertain" if input_only else "completed",
                                      "operation": "add_input", "item": "raw_iron", "requested": 3,
                                      "before": before, "furnace": furnace(3, plan["stored"])}}}
    steps = [recipe, input_step]
    if not input_only:
        steps.append({"request_id": "smelt_3", "tool": "furnace_add_fuel", "status": "uncertain",
            "arguments": {"position": POINT, "fuel_name": "coal", "count": 1},
            "before": world(raw_iron=5, coal=2),
            "result": {"tool": "furnace_add_fuel", "success": True, "error": None, "data": {
                "status": "uncertain", "operation": "add_fuel", "item": "coal", "requested": 1,
                "automaticSelection": False, "burnObserved": False,
                "before": furnace(3), "furnace": furnace(3, 1)}}})
    return {"success": False, "tool": "execute_skill", "error": {"code": "UNCONFIRMED_RESULT"}, "data": {
        "execution_id": "smelt", "skill": "smelt_item", "status": "uncertain", "steps": steps, "data": {
            "dimension": "overworld", "input_name": "raw_iron", "output_name": "iron_ingot", "requested_input": 3,
            "stage": "adding_input" if input_only else "adding_fuel", "completion_scope": "furnace_loading",
            "input_submitted_count": 0 if input_only else 3, "remaining_input": 3 if input_only else 0,
            "furnace_position": POINT, "furnaces": [{"position": POINT, "before_furnace": before,
                "fuel_plan": plan, "output_per_input": 1, "input_submitted_count": 0 if input_only else 3,
                "fuel_added": 0, "loaded_furnace": None}]}}}


class SmeltConfirmationTests(unittest.TestCase):
    def test_final_fuel_receipt_reuses_all_skill_criteria_without_mutating_history(self):
        result = smelt_observation()
        original = copy.deepcopy(result)
        entry = settle_operation(begin_operation("outer", "skill", "smelt_item", ARGS), "unknown", result)
        probe = entry["recovery_probe"]
        self.assertLess(len(json.dumps(probe)), 6500)
        proof = confirm_smelt_load(probe, furnace(3, 1), world(raw_iron=5, coal=1))
        self.assertTrue(proof["skill_completed"])
        self.assertEqual(proof["completion_scope"], "furnace_loading")
        self.assertFalse(proof["smelting_completed"])
        self.assertEqual(len(proof["verification"]["checks"]), 4)
        self.assertTrue(all(check["passed"] for check in proof["verification"]["checks"]))
        self.assertEqual(result, original)

    def test_uncertain_input_is_eligible_only_when_no_fuel_addition_is_needed(self):
        result = smelt_observation(input_only=True)
        probe = smelt_load_probe(result, ARGS)
        self.assertIsNotNone(confirm_smelt_load(probe, furnace(3, 1), world(raw_iron=5, coal=2)))
        result["data"]["data"]["furnaces"][0]["fuel_plan"]["add"] = 1
        self.assertIsNone(smelt_load_probe(result, ARGS))

    def test_processing_can_change_input_and_output_but_cannot_create_material_mass(self):
        probe = smelt_load_probe(smelt_observation(), ARGS)
        self.assertIsNotNone(confirm_smelt_load(probe, furnace(2, 1, 1), world(raw_iron=5, coal=1)))
        for state in (furnace(2, 1), furnace(3, 1, 1), furnace(4, 1), furnace(0, 1, 2)):
            self.assertIsNone(confirm_smelt_load(probe, state, world(raw_iron=5, coal=1)))

    def test_consumed_fuel_requires_original_node_burn_evidence(self):
        result = smelt_observation()
        raw = result["data"]["steps"][-1]["result"]["data"]
        current = furnace(2, 0, 1, seconds=70)
        self.assertIsNone(confirm_smelt_load(smelt_load_probe(result, ARGS), current, world(raw_iron=5, coal=1)))
        raw.update(burnObserved=True, furnace=furnace(3, seconds=80))
        probe = smelt_load_probe(result, ARGS)
        self.assertIsNotNone(confirm_smelt_load(probe, current, world(raw_iron=5, coal=1)))
        probe["tail_after"]["fuelSeconds"] = 0
        self.assertIsNone(confirm_smelt_load(probe, current, world(raw_iron=5, coal=1)))

    def test_exact_inventory_consumption_including_unrelated_items_is_required(self):
        probe = smelt_load_probe(smelt_observation(), ARGS)
        for current in (world(raw_iron=8, coal=1), world(raw_iron=5, coal=2), world(raw_iron=5, coal=0),
                        world(raw_iron=4, coal=1), world(raw_iron=5, coal=1, stone=1)):
            self.assertIsNone(confirm_smelt_load(probe, furnace(3, 1), current))

    def test_no_projection_for_partial_multi_furnace_timeout_or_missing_receipt(self):
        for variant in ("multi", "partial", "timeout", "raw", "prior_unknown", "late", "automatic", "recipe", "dimension"):
            with self.subTest(variant=variant):
                result = smelt_observation()
                envelope, steps = result["data"], result["data"]["steps"]
                if variant == "multi":
                    envelope["data"]["furnaces"].append(copy.deepcopy(envelope["data"]["furnaces"][0]))
                elif variant == "partial":
                    envelope["data"]["remaining_input"] = 1
                elif variant == "timeout":
                    result["error"]["code"] = "UNCONFIRMED_REQUEST"
                elif variant == "raw":
                    steps[-1]["result"] = None
                elif variant == "prior_unknown":
                    steps[0]["status"] = "uncertain"
                elif variant == "late":
                    steps.append(copy.deepcopy(steps[0]))
                elif variant == "automatic":
                    steps[-1]["result"]["data"]["automaticSelection"] = True
                elif variant == "recipe":
                    steps[0]["result"]["data"]["output"]["name"] = "gold_ingot"
                else:
                    steps[-1]["before"]["player"]["dimension"] = "the_nether"
                self.assertIsNone(smelt_load_probe(result, ARGS))

    def test_incomplete_world_conflicts_and_missing_or_wrong_fuel_block_confirmation(self):
        probe = smelt_load_probe(smelt_observation(), ARGS)
        for variant in ("dimension", "dead", "truncated", "inventory"):
            current = world(raw_iron=5, coal=1)
            if variant == "dimension":
                current["player"]["dimension"] = "the_nether"
            elif variant == "dead":
                current["player"]["alive"] = False
            elif variant == "truncated":
                current["truncated"] = {"inventory": True}
            else:
                current["availability"]["inventory"] = "unavailable"
            self.assertIsNone(confirm_smelt_load(probe, furnace(3, 1), current))
        wrong = furnace(3, 1)
        wrong["fuel"]["name"] = "charcoal"
        self.assertIsNone(confirm_smelt_load(probe, wrong, world(raw_iron=5, coal=1)))
        self.assertIsNone(confirm_smelt_load(probe, {**furnace(3, 1), "status": "uncertain"}, world(raw_iron=5, coal=1)))

    def test_recovered_smelt_guard_survives_ledger_pruning(self):
        entry = settle_operation(begin_operation("outer", "skill", "smelt_item", ARGS), "unknown", smelt_observation())
        entry["status"] = "failed"
        entry["evidence"].update(confirm_smelt_load(entry["recovery_probe"], furnace(3, 1), world(raw_iron=5, coal=1)))
        self.assertTrue(settled_smelt_load(entry))
        ledger = [entry]
        for index in range(40):
            ledger = upsert(ledger, {"operation_id": str(index), "status": "completed"})
        self.assertIn("outer", [item["operation_id"] for item in ledger])
        self.assertIn("outer", [item["operation_id"] for item in checkpoint_entries(ledger)])

    def test_missing_or_invalid_numeric_receipt_cannot_be_used_as_proof(self):
        for variant in ("bool_requested", "bool_fuel", "missing_furnace", "bad_plan"):
            result = smelt_observation()
            tail = result["data"]["steps"][-1]["result"]["data"]
            if variant == "bool_requested":
                tail["requested"] = True
            elif variant == "bool_fuel":
                tail["before"]["fuel"] = {"name": "coal", "count": True}
            elif variant == "missing_furnace":
                del tail["before"]["output"]
            else:
                result["data"]["data"]["furnaces"][0]["fuel_plan"]["stored"] = 20
            self.assertIsNone(smelt_load_probe(result, ARGS))

    def test_unknown_burning_capacity_and_weak_fuel_followup_remain_unresolved(self):
        result = smelt_observation(input_only=True)
        plan = result["data"]["data"]["furnaces"][0]["fuel_plan"]
        plan.update(active_only=True, name=None, required=None, stored=0, add=0)
        self.assertIsNone(smelt_load_probe(result, ARGS))
        result = smelt_observation()
        result["data"]["data"]["furnaces"][0]["fuel_plan"].update(required=65, add=64)
        result["data"]["steps"][-1]["arguments"]["count"] = 64
        result["data"]["steps"][-1]["result"]["data"]["requested"] = 64
        self.assertIsNone(smelt_load_probe(result, ARGS))
