"""Authorization totals and receipt-backed increments stay distinct from inventory."""
import copy
import unittest

from app.orchestration.execution_ledger import begin_operation, settle_operation, upsert
from app.orchestration.withdrawal_progress import (ProgressError, withdrawal_receipt, progress_value,
    expected_inventory, remaining_arguments, check_inventory, advance_progress, summary)
from test_skill_confirmation import world


POINT = {"x": 2, "y": 64, "z": 0}


def observation(*, requested=5, moved=2, initial=1, complete=False, query="iron_ingot"):
    before = world(iron_ingot=initial, coal=1)
    data = {"status": "completed", "item": "iron_ingot", "moved": moved,
            "inventoryDelta": moved, "containerDelta": -moved, "inventoryBefore": initial,
            "inventoryAfter": initial + moved, "containerBefore": moved, "containerAfter": 0}
    steps = [{"request_id": "read", "tool": "open_container", "arguments": {"position": POINT},
              "status": "completed", "result": {"tool": "open_container", "success": True,
                                                 "error": None, "data": {"status": "completed"}}}]
    if moved:
        steps.append({"request_id": "transfer", "tool": "transfer_item", "status": "completed", "before": before,
            "arguments": {"position": POINT, "direction": "withdraw", "item_name": "iron_ingot", "count": moved,
                          "allow_partial": True, "expected_container_id": "chest:2,64,0"},
            "result": {"tool": "transfer_item", "success": True, "error": None, "data": data}})
    return {"success": complete, "tool": "execute_skill", "error": None if complete else {"code": "ITEMS_INSUFFICIENT"},
            "data": {"execution_id": "withdraw", "skill": "withdraw_items", "status": "completed" if complete else "failed",
            "verification": {"verified": True} if complete else None, "steps": steps, "data": {
                "dimension": "overworld", "inventory_current": complete, "requests": [{"item_name": "iron_ingot",
                "initial": initial, "requested": requested, "taken": moved}]}}}


def arguments(count=5, query="iron_ingot"):
    return {"items": [{"item_name": query, "count": count}]}


def root_entry():
    return settle_operation(begin_operation("root", "skill", "withdraw_items", arguments()), "failed", observation())


class WithdrawalProgressTests(unittest.TestCase):
    def test_receipt_proves_additional_items_even_with_preexisting_inventory(self):
        raw = observation()
        original = copy.deepcopy(raw)
        root = root_entry()
        value = progress_value(root)
        self.assertEqual(summary(value), [{"item_name": "iron_ingot", "requested": 5, "taken": 2, "remaining": 3}])
        self.assertEqual(expected_inventory(value), {"iron_ingot": 3, "coal": 1})
        check_inventory(value, world(iron_ingot=3, coal=1))
        self.assertEqual(raw, original)

    def test_original_count_and_remaining_count_produce_same_safe_request(self):
        value = progress_value(root_entry())
        for count in (5, 3):
            self.assertEqual(remaining_arguments(value, arguments(count), ["iron_ingot"])["items"],
                             [{"item_name": "iron_ingot", "count": 3}])
        self.assertEqual(remaining_arguments(value, arguments(1), ["iron_ingot"])["items"][0]["count"], 1)

    def test_increased_or_ambiguous_count_does_not_silently_expand_authorization(self):
        value = progress_value(root_entry())
        for count in (4, 6, 4096):
            with self.assertRaises(ProgressError) as error:
                remaining_arguments(value, arguments(count), ["iron_ingot"])
            self.assertEqual(error.exception.code, "WITHDRAW_COUNT_EXCEEDS_REMAINING")
        with self.assertRaises(ProgressError):
            remaining_arguments(value, arguments(), ["gold_ingot"])

    def test_second_batch_accumulates_once_and_preserves_original_baseline(self):
        value = progress_value(root_entry())
        raw = observation(requested=3, moved=3, initial=3, complete=True)
        receipt = withdrawal_receipt(raw, arguments(3))
        updated = advance_progress(value, receipt, "batch2")
        new_value = progress_value({"withdrawal_progress": updated})
        self.assertEqual(new_value.targets[0].taken, 5)
        self.assertEqual(new_value.targets[0].requested, 5)
        self.assertEqual(new_value.baseline_inventory, value.baseline_inventory)
        self.assertEqual(advance_progress(new_value, receipt, "batch2"), updated)
        with self.assertRaises(ProgressError) as error:
            remaining_arguments(new_value, arguments(), ["iron_ingot"])
        self.assertEqual(error.exception.code, "WITHDRAW_ALREADY_OBTAINED")

    def test_stock_still_missing_does_not_erase_confirmed_progress(self):
        value = progress_value(root_entry())
        receipt = withdrawal_receipt(observation(requested=3, moved=0, initial=3), arguments(3))
        self.assertIsNotNone(receipt)
        updated = advance_progress(value, receipt, "empty-batch")
        self.assertEqual(progress_value({"withdrawal_progress": updated}).targets[0].taken, 2)

    def test_live_quantity_gain_loss_dimension_and_unrelated_changes_require_inspection(self):
        value = progress_value(root_entry())
        for snapshot in (world(iron_ingot=2, coal=1), world(iron_ingot=4, coal=1), world(iron_ingot=3, coal=2)):
            with self.assertRaises(ProgressError):
                check_inventory(value, snapshot)
        snapshot = world(iron_ingot=3, coal=1)
        snapshot["player"]["dimension"] = "the_nether"
        with self.assertRaises(ProgressError):
            check_inventory(value, snapshot)

    def test_unconfirmed_transfer_or_bad_stock_delta_cannot_create_progress(self):
        for variant in ("uncertain", "timeout", "delta", "missing_count", "wrong_before"):
            raw = observation()
            step = raw["data"]["steps"][-1]
            if variant == "uncertain":
                raw["data"]["status"] = "uncertain"
                step["result"]["data"]["status"] = "uncertain"
            elif variant == "timeout":
                raw["error"]["code"] = "TIMEOUT"
            elif variant == "delta":
                step["result"]["data"]["containerDelta"] = -1
            elif variant == "missing_count":
                del step["result"]["data"]["containerBefore"]
            else:
                step["before"]["inventory"][0]["count"] = 2
            self.assertIsNone(withdrawal_receipt(raw, arguments()))

    def test_multi_item_requests_skip_completed_item_but_keep_other_target(self):
        root = root_entry()
        root["withdrawal_progress"]["targets"].append({"item_name": "oak_log", "query": "原木", "requested": 4, "taken": 4})
        value = progress_value(root)
        args = {"items": [{"item_name": "iron_ingot", "count": 5}, {"item_name": "原木", "count": 4}]}
        effective = remaining_arguments(value, args, ["iron_ingot", "oak_log"])
        self.assertEqual(effective["items"], [{"item_name": "iron_ingot", "count": 3}])

    def test_progress_survives_ledger_pruning_and_corrupt_progress_is_rejected(self):
        ledger = [root_entry()]
        for index in range(40):
            ledger = upsert(ledger, {"operation_id": str(index), "status": "completed"})
        self.assertIn("root", [entry["operation_id"] for entry in ledger])
        root = root_entry()
        root["withdrawal_progress"]["targets"][0]["taken"] = 99
        with self.assertRaises(ProgressError):
            progress_value(root)

    def test_multi_item_receipts_track_each_increment_against_same_inventory(self):
        raw = observation()
        raw["data"]["data"]["requests"].append({"item_name": "coal", "requested": 2, "initial": 1, "taken": 1})
        coal = copy.deepcopy(raw["data"]["steps"][-1])
        coal.update(request_id="coal-transfer", before=world(iron_ingot=3, coal=1))
        coal["arguments"].update(item_name="coal", count=1)
        coal["result"]["data"].update(item="coal", moved=1, inventoryDelta=1, containerDelta=-1,
            inventoryBefore=1, inventoryAfter=2, containerBefore=1, containerAfter=0)
        raw["data"]["steps"].append(coal)
        args = {"items": [{"item_name": "iron_ingot", "count": 5}, {"item_name": "coal", "count": 2}]}
        entry = settle_operation(begin_operation("multi", "skill", "withdraw_items", args), "failed", raw)
        value = progress_value(entry)
        check_inventory(value, world(iron_ingot=3, coal=2))
        self.assertEqual(remaining_arguments(value, args, ["iron_ingot", "coal"])["items"],
                         [{"item_name": "iron_ingot", "count": 3}, {"item_name": "coal", "count": 1}])
