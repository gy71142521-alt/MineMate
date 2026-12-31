"""Historical intermediate work cannot replace current goal evidence."""
import copy
import unittest

from app.execution.models import InventoryCheck
from app.orchestration.checks import Evidence
from app.orchestration.execution_ledger import begin_operation, settle_operation, reconcile_craft
from app.orchestration.models import Goal


def world(**items):
    return {"availability": {"inventory": "available", "player": "available"},
            "player": {"dimension": "overworld"},
            "inventory": [{"name": name, "count": count} for name, count in items.items()]}


def receipt(name="craft_item"):
    return settle_operation(begin_operation("op", "skill", name, {}), "completed", {
        "success": True, "data": {"status": "completed", "verification": {"verified": True}}, "error": None})


class HistoricalActionTests(unittest.TestCase):
    def test_verified_house_and_unverified_tree_are_reported_separately(self):
        for logs, house in ((True, True), (False, True), (True, False)):
            with self.subTest(logs=logs, house=house):
                evidence = Evidence(goal=Goal(kind="action", required_skill="build_house"))
                checks = {"trunk_cleared": True, "logs_collected": logs, "scaffolds_recovered": True,
                          "same_dimension": True, "returned_to_ground": False}
                evidence.observe("execute_skill", {"success": False, "error": {"code": "GOAL_NOT_VERIFIED"},
                    "data": {"skill": "chop_tree", "status": "failed", "verification": {"verified": False,
                             "checks": [{"criterion": k, "passed": v} for k, v in checks.items()]}}}, True)
                evidence.observe("execute_skill", {"success": house, "data": {"skill": "build_house",
                    "status": "completed" if house else "failed", "verification": {"verified": house}}}, True)
                rejection = evidence.check("采集木材盖小屋", world())
                self.assertTrue(rejection)
                report = evidence.partial_summary(rejection)
                self.assertEqual("小屋已建好" in report, house)
                self.assertEqual("原木也捡到了" in report, logs and house)
                self.assertNotIn("chop_tree", evidence.actions)

    def test_consumed_intermediate_work_satisfies_only_historical_action_guards(self):
        evidence = Evidence(initial=world(), goal=Goal(kind="action", required_skill="deposit_items"),
                            actions={"deposit_items"}, verified_skills={"deposit_items"}, observed=True)
        ledger = [receipt("gather_resource"), receipt()]
        saved = copy.deepcopy(ledger)
        self.assertEqual(evidence.restore_completed_actions(ledger), {"gather_resource", "craft_item"})
        self.assertIsNone(evidence.check("采集原木制作木斧并入库", world()))
        self.assertEqual(evidence.verified_skills, {"deposit_items"})
        self.assertEqual(evidence.actions, {"deposit_items"})
        self.assertEqual(evidence.historical_actions, {"gather_resource", "craft_item"})
        self.assertIsNone(evidence.inferred)
        self.assertEqual(ledger, saved)

    def test_history_does_not_restore_current_required_skill_or_clear_failure(self):
        evidence = Evidence(initial=world(), goal=Goal(kind="action", required_skill="craft_item"))
        evidence.restore_completed_actions([receipt()])
        self.assertIsNotNone(evidence.check("制作木斧", world(wooden_axe=1)))
        self.assertFalse(evidence.verified_skills)
        evidence.last_failure = True
        evidence.last_failure_tool = "deposit_items"
        evidence.restore_completed_actions([receipt()])
        self.assertTrue(evidence.last_failure)
        self.assertEqual(evidence.last_failure_tool, "deposit_items")

    def test_missing_final_product_fails_even_with_historical_craft_and_another_current_verified_skill(self):
        evidence = Evidence(initial=world(), goal=Goal(kind="inventory", required_skill="deposit_items",
            verify_inventory=[InventoryCheck(item="wooden_axe", mode="increase", count=1)]),
            verified_skills={"deposit_items"})
        evidence.restore_completed_actions([receipt()])
        self.assertIsNotNone(evidence.check("制作木斧", world()))

    def test_failed_unknown_retired_reconciled_or_unverified_receipts_cannot_be_restored(self):
        variants = []
        for field, values in (("status", ["unknown", "dispatching", "submitted", "failed", "rejected"]),
                              ("kind", ["tool"]), ("name", ["deposit_items", "imaginary_skill"]),
                              ("history_retired", [True]), ("work_retired", [True])):
            for value in values:
                entry = receipt()
                entry[field] = value
                variants.append(entry)
        for field, value in (("success", False), ("status", "uncertain"), ("requires_inspection", True),
                             ("skill_completed", False), ("error_code", "TIMEOUT"),
                             ("verification", {"verified": False}), ("verification", None)):
            entry = receipt()
            entry["evidence"][field] = value
            variants.append(entry)
        entry = receipt()
        entry["node_request_ids"] = ["craft"]
        entry["evidence"]["success"] = False
        variants.append(reconcile_craft(entry, {"request_id": "craft"}, preserve_skill_failure=True))
        for entry in variants:
            with self.subTest(entry=entry):
                evidence = Evidence()
                self.assertEqual(evidence.restore_completed_actions([entry]), set())
                self.assertFalse(evidence.actions)
                self.assertFalse(evidence.historical_actions)

    def test_auto_goal_without_final_criterion_cannot_complete_from_history_and_unrelated_action(self):
        evidence = Evidence(initial=world(), actions={"jump"}, observed=True)
        evidence.restore_completed_actions([receipt()])
        self.assertIsNotNone(evidence.check("制作一把木斧", world()))

    def test_compacted_verified_receipt_remains_history_without_inventing_inventory_proof(self):
        entry = receipt()
        entry["evidence"]["verification"] = {"verified": True, "checks_truncated": True}
        evidence = Evidence()
        self.assertEqual(evidence.restore_completed_actions([entry]), {"craft_item"})
        self.assertFalse(evidence.verified_skills)
        self.assertIsNone(evidence.inferred)
