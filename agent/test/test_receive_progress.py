"""A closed reception becomes a fixed, receipt-backed inventory batch."""
import copy
import unittest

from app.orchestration import deposit_progress as progress
from app.orchestration.execution_ledger import begin_operation, settle_operation, upsert
from app.orchestration.withdrawal_progress import ProgressError
import test_deposit_progress as fixture


def arguments(*, explicit=False):
    return {"mode": "receive", "receive_seconds": 10,
            **({"items": [{"item_name": "iron_ingot", "count": 5}]} if explicit else {})}


def observation(*, moved=2, received=5, explicit=False, complete=False):
    raw = fixture.observation(initial=2 + received, requested=5, moved=moved, complete=complete)
    details = raw["data"]["data"]
    initial = {"iron_ingot": 2, "coal": 1}
    details.update(mode="receive", baseline=initial, retained=dict(initial),
                   received_inventory={"iron_ingot": 2 + received, "coal": 1}, receive_end_reason="player_finished")
    details["requests"][0].update(available=received, acquired=min(5, received), held=min(5, received) - moved,
                                   remaining=5 - moved)
    for step in raw["data"]["steps"]:
        if step["tool"] == "transfer_item":
            step["arguments"]["retain_count"] = 2
    raw["data"]["steps"].insert(0, {"request_id": "invite", "tool": "announce_item_receipt", "status": "completed",
        "arguments": {"seconds": 10}, "before": fixture.world(**initial),
        "result": {"success": True, "tool": "announce_item_receipt", "error": None, "data": {"status": "completed"}}})
    return raw


def root_entry(**kwargs):
    return settle_operation(begin_operation("receive-root", "skill", "deposit_items", arguments(explicit=kwargs.get("explicit", False))),
                            "failed", observation(**kwargs))


class ReceiveProgressTests(unittest.TestCase):
    def test_closed_window_converts_counts_without_changing_original_receipts(self):
        raw = observation()
        original = copy.deepcopy(raw)
        receipt = progress.deposit_receipt(raw, arguments(), receiving=True)
        value = progress.progress_value(root_entry())
        self.assertEqual(receipt["before"], {"iron_ingot": 7, "coal": 1})
        self.assertEqual(value.reception.initial_inventory, {"iron_ingot": 2, "coal": 1})
        self.assertEqual(value.retained, {"iron_ingot": 2, "coal": 1})
        self.assertEqual(value.targets[0].deposited, 2)
        self.assertEqual(progress.expected_inventory(value), {"iron_ingot": 5, "coal": 1})
        self.assertEqual(raw, original)

    def test_unopened_or_unfinished_window_and_uncertain_results_have_no_authorization(self):
        for variant in ("unclosed", "no_snapshot", "no_invite", "double_invite", "initial_mismatch", "unknown", "timeout", "no_reopen"):
            with self.subTest(variant=variant):
                raw = observation()
                if variant == "unclosed":
                    raw["data"]["data"].pop("receive_end_reason")
                elif variant == "no_snapshot":
                    raw["data"]["data"].pop("received_inventory")
                elif variant == "no_invite":
                    raw["data"]["steps"].pop(0)
                elif variant == "double_invite":
                    duplicate = copy.deepcopy(raw["data"]["steps"][0])
                    duplicate["request_id"] = "another-invite"
                    raw["data"]["steps"].insert(1, duplicate)
                elif variant == "initial_mismatch":
                    raw["data"]["steps"][0]["before"] = fixture.world(iron_ingot=3, coal=1)
                elif variant == "unknown":
                    raw["data"]["steps"][2]["result"]["data"]["status"] = "uncertain"
                elif variant == "timeout":
                    raw["error"]["code"] = "TASK_TIMEOUT"
                else:
                    raw["data"]["steps"].pop()
                self.assertIsNone(progress.deposit_receipt(raw, arguments(), receiving=True))

    def test_explicit_surplus_is_protected_in_later_inventory_batches(self):
        value = progress.progress_value(root_entry(received=7, explicit=True))
        self.assertEqual(value.retained, {"iron_ingot": 4, "coal": 1})
        progress.check_inventory(value, fixture.world(iron_ingot=7, coal=1))
        args = fixture.arguments(3)
        next_receipt = progress.deposit_receipt(fixture.observation(requested=3, initial=7, moved=3, complete=True), args)
        updated = progress.progress_value({"deposit_progress": progress.advance_progress(value, next_receipt, "next")})
        self.assertEqual(updated.reception, value.reception)
        self.assertTrue(progress.verify_completed_progress(updated, fixture.world(iron_ingot=4, coal=1)))

    def test_explicit_short_reception_does_not_authorize_taking_original_inventory(self):
        raw = observation(received=3, explicit=True)
        self.assertIsNone(progress.deposit_receipt(raw, arguments(explicit=True), receiving=True))
        self.assertFalse(progress.has_deposit_progress(root_entry(received=3, explicit=True)))

    def test_first_full_warehouse_can_preserve_closed_batch_with_zero_deposited(self):
        value = progress.progress_value(root_entry(moved=0))
        self.assertEqual(value.targets[0].deposited, 0)
        self.assertEqual(progress.expected_inventory(value), {"iron_ingot": 7, "coal": 1})

    def test_normal_window_expiry_is_not_an_execution_timeout(self):
        raw = observation()
        raw["data"]["data"]["receive_end_reason"] = "timeout"
        self.assertIsNotNone(progress.deposit_receipt(raw, arguments(), receiving=True))

    def test_no_explicit_list_requires_all_received_items_and_exact_counters(self):
        for variant in ("omitted", "acquired", "available", "remaining", "held", "extra_gain"):
            raw = observation()
            details = raw["data"]["data"]
            if variant == "omitted":
                details["received_inventory"]["stone"] = 1
            elif variant == "extra_gain":
                raw["data"]["steps"][2]["before"]["inventory"][0]["count"] += 1
            else:
                details["requests"][0][variant] += 1
            self.assertIsNone(progress.deposit_receipt(raw, arguments(), receiving=True), variant)

    def test_multiple_items_closed_snapshot_preserves_unselected_inventory(self):
        raw = observation()
        details = raw["data"]["data"]
        for field, count in (("baseline", 1), ("retained", 1), ("received_inventory", 4), ("remaining_inventory", 4)):
            details[field]["oak_log"] = count
        details["requests"].append({"item_name": "oak_log", "requested": 3, "available": 3, "acquired": 3,
                                     "deposited": 0, "held": 3, "remaining": 3})
        raw["data"]["steps"][0]["before"] = fixture.world(iron_ingot=2, coal=1, oak_log=1)
        raw["data"]["steps"][2]["before"] = fixture.world(iron_ingot=7, coal=1, oak_log=4)
        receipt = progress.deposit_receipt(raw, arguments(), receiving=True)
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["retained"], {"iron_ingot": 2, "coal": 1, "oak_log": 1})

    def test_missing_cargo_or_extra_pickup_cannot_be_accepted_as_a_new_batch(self):
        value = progress.progress_value(root_entry())
        for counts in ({"iron_ingot": 4, "coal": 1}, {"iron_ingot": 6, "coal": 1}, {"iron_ingot": 5, "coal": 2}):
            with self.assertRaises(ProgressError):
                progress.check_inventory(value, fixture.world(**counts))
        corrupt = root_entry()
        corrupt["deposit_progress"]["reception"]["initial_inventory"]["iron_ingot"] = 3
        with self.assertRaises(ProgressError):
            progress.progress_value(corrupt)

    def test_ledger_pruning_keeps_closed_reception_and_original_authorization(self):
        ledger = [root_entry()]
        for i in range(40):
            ledger = upsert(ledger, {"operation_id": str(i), "status": "completed"})
        root = next(e for e in ledger if e["operation_id"] == "receive-root")
        self.assertIsNotNone(progress.progress_value(root).reception)
