"""Confirmed cargo is distinct from retained inventory and uncollected source stock."""
import copy
import unittest

from app.orchestration import source_haul_progress as haul
from app.orchestration.execution_ledger import begin_operation, settle_operation, upsert
from app.orchestration.withdrawal_progress import ProgressError
from test_deposit_progress import world

SOURCE = {"x": 8, "y": 64, "z": 0}
DESTINATION = {"x": 2, "y": 64, "z": 0}
SOURCE_ID = "chest:8,64,0"
DESTINATION_ID = "chest:2,64,0"
ARGS = {"mode": "container", "source_selection": "new"}


def opened(identity, point, count, request_id):
    return {"request_id": request_id, "tool": "open_container", "arguments": {"position": point}, "status": "completed",
        "result": {"tool": "open_container", "success": True, "error": None, "data": {
            "status": "completed", "type": "container", "containerId": identity, "positions": [point],
            "position": point, "dimension": "overworld", "pairingComplete": True, "inventoryObserved": True,
            "capacity": 27, "items": [{"name": "iron_ingot", "count": count, "slot": 0}] if count else []}}}


def transfer(direction, amount, inventory_before, stock_before, request_id):
    withdrawing = direction == "withdraw"
    delta = amount if withdrawing else -amount
    return {"request_id": request_id, "tool": "transfer_item", "status": "completed",
        "before": world(iron_ingot=inventory_before, coal=1), "arguments": {
            "position": SOURCE if withdrawing else DESTINATION, "direction": direction, "item_name": "iron_ingot",
            "count": amount, "allow_partial": True, "expected_container_id": SOURCE_ID if withdrawing else DESTINATION_ID,
            **({} if withdrawing else {"retain_count": 1})}, "result": {"tool": "transfer_item", "success": True,
                "error": None, "data": {"status": "completed", "item": "iron_ingot", "moved": amount,
                    "inventoryDelta": delta, "containerDelta": -delta, "inventoryBefore": inventory_before,
                    "inventoryAfter": inventory_before + delta, "containerBefore": stock_before,
                    "containerAfter": stock_before - delta}}}


def observation(*, resumed=False, complete=False, empty=False):
    if resumed:
        steps = [opened(SOURCE_ID, SOURCE, 1, "res-source")]
        if not empty:
            steps += [opened(DESTINATION_ID, DESTINATION, 10, "res-dest"),
                      transfer("deposit", 2, 3, 10, "res-held"), opened(DESTINATION_ID, DESTINATION, 12, "res-check-held"),
                      opened(SOURCE_ID, SOURCE, 1, "res-source-again"), transfer("withdraw", 1, 1, 1, "res-take-rest"),
                      opened(DESTINATION_ID, DESTINATION, 12, "res-dest-again"), transfer("deposit", 1, 2, 12, "res-store-rest"),
                      opened(DESTINATION_ID, DESTINATION, 13, "res-check-rest")]
        acquired, deposited, held, remaining = (4, 2, 2, 3) if empty else (5, 5, 0, 0)
        evidence = [{"item_name": "iron_ingot", "before": 60, "after": 62, "count": 2, "verified": True}] if empty else [
            {"item_name": "iron_ingot", "before": 82, "after": 87, "count": 5, "verified": True}]
    else:
        steps = [opened(SOURCE_ID, SOURCE, 5, "source"), transfer("withdraw", 4, 1, 5, "take"),
                 opened(DESTINATION_ID, DESTINATION, 60, "dest"), transfer("deposit", 2, 5, 60, "store"),
                 opened(DESTINATION_ID, DESTINATION, 62, "check")]
        acquired, deposited, held, remaining = 4, 2, 2, 3
        evidence = [{"item_name": "iron_ingot", "before": 60, "after": 62, "count": 2, "verified": True}]
    return {"tool": "execute_skill", "success": complete, "error": None if complete else {"code": "DEPOSIT_INCOMPLETE"},
        "data": {"execution_id": "haul", "skill": "deposit_items", "status": "completed" if complete else "failed",
            "verification": {"verified": True} if complete else None, "steps": steps, "data": {
                "mode": "container", "world_id": "world", "dimension": "overworld", "origin": {"x": 0, "y": 64, "z": 0},
                "baseline": {"iron_ingot": 1, "coal": 1}, "retained": {"iron_ingot": 1, "coal": 1},
                "source_id": SOURCE_ID, "source_selection": {"selected_id": SOURCE_ID},
                "remaining_inventory": {"iron_ingot": 1 + held, "coal": 1}, "evidence": evidence,
                "requests": [{"item_name": "iron_ingot", "requested": 5, "available": 5, "acquired": acquired,
                              "deposited": deposited, "held": held, "remaining": remaining}]}}}


def root_entry():
    return settle_operation(begin_operation("root", "skill", "deposit_items", ARGS), "failed", observation())


class SourceHaulProgressTests(unittest.TestCase):
    def test_acquired_deposited_held_and_uncollected_are_separate_and_receipts_stay_unchanged(self):
        raw = observation()
        original = copy.deepcopy(raw)
        value = haul.progress_value(root_entry())
        self.assertEqual(haul.summary(value)[0], {"item_name": "iron_ingot", "requested": 5,
            "acquired": 4, "deposited": 2, "held": 2, "uncollected": 1, "remaining": 3})
        self.assertEqual(haul.inventory_expected(value), {"iron_ingot": 3, "coal": 1})
        self.assertEqual(haul.source_expected(value), {"iron_ingot": 1})
        self.assertEqual(raw, original)

    def test_new_selection_is_pinned_to_original_source_and_items_do_not_expand(self):
        value = haul.progress_value(root_entry())
        args = haul.continuation_arguments(value, ARGS, [])
        self.assertEqual(args["source_position"], SOURCE)
        self.assertIsNone(args["source_selection"])
        self.assertEqual(args["items"], [{"item_name": "iron_ingot", "count": 5}])
        for count in (3, 5):
            original = {"mode": "container", "source_position": SOURCE, "items": [{"item_name": "iron_ingot", "count": count}]}
            self.assertEqual(haul.continuation_arguments(value, original, ["iron_ingot"])["items"][0]["count"], 5)
        for count in (1, 6):
            with self.assertRaises(ProgressError):
                haul.continuation_arguments(value, {**ARGS, "items": [{"item_name": "iron_ingot", "count": count}]}, ["iron_ingot"])

    def test_changed_source_stock_identity_or_cargo_blocks_continuation(self):
        value = haul.progress_value(root_entry())
        valid = opened(SOURCE_ID, SOURCE, 1, "fresh")["result"]["data"]
        haul.check_source(value, valid)
        haul.check_inventory(value, world(iron_ingot=3, coal=1))
        for key, replacement in (("containerId", "another"), ("dimension", "the_nether"),
                                 ("positions", [DESTINATION]), ("pairingComplete", False), ("items", [])):
            with self.assertRaises(ProgressError):
                haul.check_source(value, {**valid, key: replacement})
        for counts in ({"iron_ingot": 2, "coal": 1}, {"iron_ingot": 4, "coal": 1}, {"iron_ingot": 3, "coal": 2}):
            with self.assertRaises(ProgressError):
                haul.check_inventory(value, world(**counts))

    def test_held_delivery_then_only_uncollected_withdrawal_can_complete_original_skill(self):
        value = haul.progress_value(root_entry())
        args = haul.continuation_arguments(value, ARGS, [])
        receipt = haul.receipt(observation(resumed=True, complete=True), args, value.model_dump())
        self.assertIsNotNone(receipt)
        updated = haul.advance_progress(value, receipt, "second")
        completed = haul.progress_value({"source_haul_progress": updated})
        self.assertTrue(haul.verify_completed_progress(completed, world(iron_ingot=1, coal=1)))
        self.assertFalse(haul.verify_completed_progress(value, world(iron_ingot=3, coal=1)))
        self.assertEqual(haul.summary(completed)[0]["acquired"], 5)
        self.assertEqual(haul.summary(completed)[0]["deposited"], 5)
        self.assertEqual(haul.advance_progress(completed, receipt, "second"), updated)

    def test_still_full_retry_does_not_forget_cargo_or_treat_it_as_original_inventory(self):
        value = haul.progress_value(root_entry())
        args = haul.continuation_arguments(value, ARGS, [])
        receipt = haul.receipt(observation(resumed=True, empty=True), args, value.model_dump())
        updated = haul.advance_progress(value, receipt, "still-full")
        self.assertEqual(updated["targets"], value.model_dump()["targets"])

    def test_missing_or_unknown_receipts_wrong_source_and_false_box_proof_have_no_progress(self):
        for variant in ("uncertain", "missing", "wrong_source", "missing_reopen", "mass", "selected", "counter"):
            raw = observation()
            if variant == "uncertain":
                raw["data"]["steps"][1]["result"]["data"]["status"] = "uncertain"
            elif variant == "missing":
                del raw["data"]["steps"][1]["result"]["data"]["containerBefore"]
            elif variant == "wrong_source":
                raw["data"]["steps"][1]["arguments"]["expected_container_id"] = DESTINATION_ID
            elif variant == "missing_reopen":
                raw["data"]["steps"].pop()
            elif variant == "mass":
                raw["data"]["steps"][-1]["result"]["data"]["items"][0]["count"] = 61
            elif variant == "selected":
                raw["data"]["data"]["source_selection"]["selected_id"] = "different"
            else:
                raw["data"]["data"]["requests"][0]["acquired"] = 5
            self.assertIsNone(haul.receipt(raw, ARGS))

    def test_other_modes_source_changes_and_missing_items_cannot_bypass_original_contract(self):
        value = haul.progress_value(root_entry())
        for args, canonical in (({"mode": "inventory", "items": [{"item_name": "iron_ingot", "count": 3}]}, ["iron_ingot"]),
                                ({"mode": "receive"}, []), ({"mode": "container", "source_position": DESTINATION}, []),
                                ({**ARGS, "items": [{"item_name": "gold_ingot", "count": 5}]}, ["gold_ingot"])):
            with self.assertRaises(ProgressError):
                haul.continuation_arguments(value, args, canonical)

    def test_progress_survives_bounded_ledger_and_invalid_mass_is_rejected(self):
        ledger = [root_entry()]
        for index in range(40):
            ledger = upsert(ledger, {"operation_id": str(index), "status": "completed"})
        self.assertIn("root", [entry["operation_id"] for entry in ledger])
        root = root_entry()
        root["source_haul_progress"]["targets"][0]["acquired"] = 6
        with self.assertRaises(ProgressError):
            haul.progress_value(root)

    def test_continuation_requires_fresh_source_read_even_when_only_delivering_held_items(self):
        value = haul.progress_value(root_entry())
        args = haul.continuation_arguments(value, ARGS, [])
        raw = observation(resumed=True, complete=True)
        raw["data"]["steps"] = [step for step in raw["data"]["steps"] if step["tool"] != "open_container"
                                 or step["arguments"]["position"] != SOURCE]
        self.assertIsNone(haul.receipt(raw, args, value.model_dump()))

    def test_missing_old_items_or_extra_source_stock_does_not_expand_snapshot_authorization(self):
        value = haul.progress_value(root_entry())
        valid = opened(SOURCE_ID, SOURCE, 1, "current")["result"]["data"]
        valid["items"].append({"name": "coal", "count": 1, "slot": 1})
        with self.assertRaises(ProgressError):
            haul.check_source(value, valid)
        raw = observation()
        raw["data"]["data"]["requests"][0]["requested"] = 6
        self.assertIsNone(haul.receipt(raw, ARGS))

    def test_multi_item_snapshot_keeps_untouched_source_items_in_original_authorization(self):
        raw = observation()
        raw["data"]["steps"][0]["result"]["data"]["items"].append({"name": "coal", "count": 4, "slot": 1})
        raw["data"]["data"]["requests"].append({"item_name": "coal", "requested": 4, "available": 4,
            "acquired": 0, "deposited": 0, "held": 0, "remaining": 4})
        entry = settle_operation(begin_operation("multi", "skill", "deposit_items", ARGS), "failed", raw)
        value = haul.progress_value(entry)
        self.assertEqual(haul.source_expected(value), {"iron_ingot": 1, "coal": 4})
        self.assertEqual(haul.inventory_expected(value), {"iron_ingot": 3, "coal": 1})
        self.assertEqual(haul.continuation_arguments(value, ARGS, [])["items"],
                         [{"item_name": "iron_ingot", "count": 5}, {"item_name": "coal", "count": 4}])
