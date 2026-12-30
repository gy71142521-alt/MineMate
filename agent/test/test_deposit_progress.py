"""Inventory deposit authorization requires terminal receipts and re-opened stock."""
import copy
import unittest

from app.orchestration.execution_ledger import begin_operation, settle_operation, upsert
from app.orchestration.deposit_progress import (deposit_receipt, progress_value, expected_inventory, check_inventory,
    remaining_arguments, advance_progress, verify_completed_progress)
from app.orchestration.withdrawal_progress import ProgressError
from test_skill_confirmation import world as inventory_world


POINT = {"x": 2, "y": 64, "z": 0}
IDENTITY = "chest:2,64,0"


def world(**counts):
    result = inventory_world(**counts)
    result["player"]["position"] = {"x": 0, "y": 64, "z": 0}
    return result


def arguments(count=5, query="iron_ingot"):
    return {"mode": "inventory", "items": [{"item_name": query, "count": count}]}


def container(count):
    return {"status": "completed", "type": "container", "containerId": IDENTITY,
            "inventoryObserved": True, "pairingComplete": True, "dimension": "overworld",
            "position": POINT, "positions": [POINT], "capacity": 27,
            "items": [{"name": "iron_ingot", "count": count, "slot": 0}]}


def observation(*, requested=5, moved=2, initial=7, complete=False):
    baseline = {"iron_ingot": initial, "coal": 1}
    retained = {"iron_ingot": initial - requested, "coal": 1}
    def opened(identity, count):
        return {"request_id": identity, "tool": "open_container", "status": "completed", "arguments": {"position": POINT},
                "result": {"success": True, "tool": "open_container", "error": None, "data": container(count)}}
    steps = [opened("before", 60)]
    if moved:
        steps.append({"request_id": "deposit", "tool": "transfer_item", "status": "completed",
            "before": world(**baseline), "arguments": {"position": POINT, "item_name": "iron_ingot", "direction": "deposit",
                "count": requested, "allow_partial": True, "retain_count": retained["iron_ingot"], "expected_container_id": IDENTITY},
            "result": {"success": True, "tool": "transfer_item", "error": None, "data": {
                "status": "completed", "item": "iron_ingot", "moved": moved, "inventoryDelta": -moved,
                "containerDelta": moved, "inventoryBefore": initial, "inventoryAfter": initial - moved,
                "containerBefore": 60, "containerAfter": 60 + moved}}})
        steps.append(opened("after", 60 + moved))
    return {"tool": "execute_skill", "success": complete, "error": None if complete else {"code": "DEPOSIT_INCOMPLETE"},
        "data": {"execution_id": "deposit", "skill": "deposit_items", "status": "completed" if complete else "failed",
            "verification": {"verified": True} if complete else None, "steps": steps, "data": {
                "mode": "inventory", "source_id": None, "dimension": "overworld", "baseline": baseline, "retained": retained,
                "requests": [{"item_name": "iron_ingot", "requested": requested, "deposited": moved}],
                "remaining_inventory": {"iron_ingot": initial - moved, "coal": 1},
                "transfers": [{"direction": "deposit", "item_name": "iron_ingot", "count": moved}] if moved else [],
                "evidence": [{"item_name": "iron_ingot", "before": 60, "after": 60 + moved,
                              "count": moved, "verified": True, "checks": 1}] if moved else []}}}


def root_entry():
    return settle_operation(begin_operation("root", "skill", "deposit_items", arguments()), "failed", observation())


class DepositProgressTests(unittest.TestCase):
    def test_original_inventory_reserve_and_authorization_survive_partial_deposit(self):
        raw = observation()
        original = copy.deepcopy(raw)
        value = progress_value(root_entry())
        self.assertEqual(value.targets[0].deposited, 2)
        self.assertEqual(value.retained, {"iron_ingot": 2, "coal": 1})
        self.assertEqual(expected_inventory(value), {"iron_ingot": 5, "coal": 1})
        check_inventory(value, world(iron_ingot=5, coal=1))
        self.assertEqual(raw, original)

    def test_original_total_remaining_and_small_batches_never_double_subtract(self):
        value = progress_value(root_entry())
        for amount in (3, 5):
            self.assertEqual(remaining_arguments(value, arguments(amount), ["iron_ingot"])["items"][0]["count"], 3)
        self.assertEqual(remaining_arguments(value, arguments(1), ["iron_ingot"])["items"][0]["count"], 1)
        for amount in (4, 6, 4096):
            with self.assertRaises(ProgressError):
                remaining_arguments(value, arguments(amount), ["iron_ingot"])

    def test_deposit_requires_real_reopened_stock_and_complete_opposite_delta(self):
        for variant in ("no_reopen", "read_lie", "uncertain", "timeout", "missing_delta", "retained", "inventory", "extra_stock"):
            with self.subTest(variant=variant):
                raw = observation()
                steps = raw["data"]["steps"]
                if variant == "no_reopen":
                    steps.pop()
                elif variant == "read_lie":
                    steps[-1]["result"]["data"]["items"][0]["count"] -= 1
                elif variant == "extra_stock":
                    steps[-1]["result"]["data"]["items"].append({"name": "stone", "count": 1, "slot": 1})
                elif variant == "uncertain":
                    steps[1]["result"]["data"]["status"] = "uncertain"
                elif variant == "timeout":
                    raw["error"]["code"] = "TIMEOUT"
                elif variant == "missing_delta":
                    del steps[1]["result"]["data"]["containerBefore"]
                elif variant == "retained":
                    steps[1]["arguments"]["retain_count"] = 0
                else:
                    steps[1]["before"]["inventory"][0]["count"] += 1
                self.assertIsNone(deposit_receipt(raw, arguments()))

    def test_inventory_loss_gain_or_other_item_change_requires_inspection(self):
        value = progress_value(root_entry())
        for counts in ({"iron_ingot": 4, "coal": 1}, {"iron_ingot": 6, "coal": 1}, {"iron_ingot": 5, "coal": 2}):
            with self.assertRaises(ProgressError):
                check_inventory(value, world(**counts))

    def test_completed_batches_use_original_skill_verification_and_protect_reserve(self):
        value = progress_value(root_entry())
        receipt = deposit_receipt(observation(requested=3, moved=3, initial=5, complete=True), arguments(3))
        updated = advance_progress(value, receipt, "next")
        new_value = progress_value({"deposit_progress": updated})
        self.assertEqual(new_value.targets[0].deposited, 5)
        self.assertEqual(new_value.retained, value.retained)
        self.assertTrue(verify_completed_progress(new_value, world(iron_ingot=2, coal=1)))
        self.assertFalse(verify_completed_progress(new_value, world(iron_ingot=1, coal=1)))
        self.assertFalse(verify_completed_progress(value, world(iron_ingot=5, coal=1)))
        self.assertEqual(advance_progress(new_value, receipt, "next"), updated)
        with self.assertRaises(ProgressError):
            remaining_arguments(new_value, arguments(), ["iron_ingot"])

    def test_still_full_batch_keeps_prior_confirmed_deposits(self):
        value = progress_value(root_entry())
        receipt = deposit_receipt(observation(requested=3, moved=0, initial=5), arguments(3))
        updated = advance_progress(value, receipt, "empty")
        self.assertEqual(updated["targets"][0]["deposited"], 2)

    def test_receive_and_source_hauling_cannot_be_mistaken_for_inventory_continuation(self):
        for args in ({"mode": "receive"}, {"mode": "container", "source_selection": "new"}):
            self.assertIsNone(deposit_receipt(observation(), args))
            with self.assertRaises(ProgressError):
                remaining_arguments(progress_value(root_entry()), args, [])
        raw = observation()
        raw["data"]["data"]["mode"] = "container"
        self.assertIsNone(deposit_receipt(raw, arguments()))

    def test_bounded_ledger_preserves_progress_and_corrupt_counters_are_rejected(self):
        ledger = [root_entry()]
        for index in range(40):
            ledger = upsert(ledger, {"operation_id": str(index), "status": "completed"})
        self.assertIn("root", [entry["operation_id"] for entry in ledger])
        entry = root_entry()
        entry["deposit_progress"]["targets"][0]["deposited"] = 5
        with self.assertRaises(ProgressError):
            progress_value(entry)

    def test_changed_container_identity_or_incomplete_read_cannot_create_progress(self):
        for key, value in (("containerId", "chest:other"), ("dimension", "the_nether"),
                           ("pairingComplete", False), ("inventoryObserved", False), ("capacity", None)):
            raw = observation()
            raw["data"]["steps"][-1]["result"]["data"][key] = value
            self.assertIsNone(deposit_receipt(raw, arguments()))

    def test_multi_item_progress_preserves_completed_items_and_other_remaining_quantities(self):
        raw = observation()
        details = raw["data"]["data"]
        details["baseline"]["oak_log"] = 5
        details["retained"]["oak_log"] = 1
        details["remaining_inventory"]["oak_log"] = 5
        details["requests"].append({"item_name": "oak_log", "requested": 4, "deposited": 0})
        raw["data"]["steps"][1]["before"] = world(iron_ingot=7, coal=1, oak_log=5)
        args = {"mode": "inventory", "items": [{"item_name": "iron_ingot", "count": 5}, {"item_name": "oak_log", "count": 4}]}
        root = settle_operation(begin_operation("multi", "skill", "deposit_items", args), "failed", raw)
        value = progress_value(root)
        self.assertEqual(remaining_arguments(value, args, ["iron_ingot", "oak_log"])["items"],
                         [{"item_name": "iron_ingot", "count": 3}, {"item_name": "oak_log", "count": 4}])
        root["deposit_progress"]["targets"][1]["deposited"] = 4
        root["deposit_progress"]["evidence"].append({"item_name": "oak_log", "before": 5, "after": 9, "count": 4, "verified": True})
        self.assertEqual(remaining_arguments(progress_value(root), args, ["iron_ingot", "oak_log"])["items"],
                         [{"item_name": "iron_ingot", "count": 3}])

    def test_second_attempt_evidence_cannot_overwrite_earlier_count_or_erase_reserve(self):
        value = progress_value(root_entry())
        receipt = deposit_receipt(observation(requested=3, moved=3, initial=5, complete=True), arguments(3))
        receipt["before"]["iron_ingot"] = 6
        with self.assertRaises(ProgressError):
            advance_progress(value, receipt, "changed")
        raw = observation()
        raw["data"]["data"]["evidence"][0]["count"] = 3
        self.assertIsNone(deposit_receipt(raw, arguments()))
