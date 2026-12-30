"""Receipt validation and fixed-scope boundaries, independent of LLM wording."""
import copy
import unittest

from app.orchestration import work_recovery as work
from app.orchestration.execution_ledger import begin_operation, settle_operation, upsert
from app.orchestration.withdrawal_progress import ProgressError
from test_deposit_progress import world


def arguments(count=5):
    return {"resource": "oak_log", "count": count}


def observation(*, completed=False, quantity=2):
    before, after = world(oak_log=0), world(oak_log=quantity)
    return {"tool": "execute_skill", "success": completed, "error": None if completed else {"code": "RESOURCE_INSUFFICIENT"},
        "data": {"skill": "gather_resource", "status": "completed" if completed else "failed", "execution_id": "gather",
            "verification": {"verified": True, "before": before, "after": after} if completed else None,
            "steps": [{"tool": "mine_block", "request_id": "mine-first", "status": "completed", "arguments": {
                "position": {"x": 1, "y": 64, "z": 0}, "block_name": "oak_log"},
                "result": {"success": True, "data": {"status": "completed", "blockRemoved": True}, "error": None}}],
            "data": {"item_name": "oak_log", "dimension": "overworld", "requested_total": 5,
                     "recovery_observation": {"before": before, "after": after}}}}


def entry(**kwargs):
    raw = observation(**kwargs)
    return settle_operation(begin_operation("work-root", "skill", "gather_resource", arguments()),
                            "completed" if kwargs.get("completed") else "failed", raw)


class WorkRecoveryTests(unittest.TestCase):
    def test_partial_quantity_is_original_total_not_an_extra_request(self):
        progress = work.value(entry())
        self.assertEqual(progress.state, "partial")
        self.assertEqual(work.continuation_arguments(progress, arguments())["count"], 5)
        for count in (2, 3, 6):
            with self.assertRaises(ProgressError):
                work.continuation_arguments(progress, arguments(count))

    def test_after_inventory_is_a_strict_resume_precondition(self):
        progress = work.value(entry())
        work.check_inventory(progress, world(oak_log=2))
        for counts in ({"oak_log": 1}, {"oak_log": 3}, {"oak_log": 2, "coal": 1}):
            with self.assertRaises(ProgressError):
                work.check_inventory(progress, world(**counts))

    def test_no_terminal_snapshot_or_unknown_steps_cannot_create_continuation(self):
        for variant in ("no_before", "no_after", "pending", "uncertain", "timeout", "crash"):
            raw = observation()
            if variant.startswith("no_"):
                raw["data"]["data"]["recovery_observation"].pop(variant[3:])
            elif variant == "pending":
                raw["data"]["steps"][0]["status"] = "pending"
            elif variant == "uncertain":
                raw["data"]["steps"][0]["result"]["data"]["status"] = "uncertain"
            elif variant == "timeout":
                raw["error"]["code"] = "TIMEOUT"
            else:
                raw["data"]["status"] = "uncertain"
            self.assertIsNone(work.capture(raw, arguments()), variant)

    def test_world_changing_failure_without_proof_is_unknown_in_ledger(self):
        raw = observation()
        raw["data"]["data"].pop("recovery_observation")
        saved = settle_operation(begin_operation("root", "skill", "gather_resource", arguments()), "failed", raw)
        self.assertEqual(saved["status"], "unknown")
        self.assertTrue(saved["evidence"]["requires_inspection"])

    def test_completed_work_blocks_replay_and_fresh_inventory_is_required_for_credit(self):
        progress = work.value(entry(completed=True, quantity=5))
        with self.assertRaises(ProgressError):
            work.continuation_arguments(progress, arguments())
        self.assertTrue(work.verify_completed(progress, world(oak_log=5)))
        self.assertFalse(work.verify_completed(progress, world(oak_log=4)))

    def test_invalid_dimension_dead_unavailable_or_truncated_snapshots_are_rejected(self):
        progress = work.value(entry())
        for change in ("dimension", "dead", "unavailable", "truncated"):
            snapshot = world(oak_log=2)
            if change == "dimension":
                snapshot["player"]["dimension"] = "the_nether"
            elif change == "dead":
                snapshot["player"]["alive"] = False
            elif change == "unavailable":
                snapshot["availability"]["inventory"] = "unavailable"
            else:
                snapshot["truncated"] = {"inventory": True}
            with self.assertRaises(ProgressError):
                work.check_inventory(progress, snapshot)

    def test_duplicate_or_unsettled_navigation_receipts_are_rejected(self):
        pending = {"tool": "goto_position", "request_id": "goto", "status": "pending", "arguments": {},
                   "result": {"success": True, "data": {"status": "pending", "movement": {"taskId": 3}}}}
        self.assertFalse(work.settled_steps([pending]))
        ended = {"tool": "get_movement_task", "request_id": "poll", "status": "completed", "arguments": {"task_id": 3},
                 "result": {"success": True, "data": {"status": "completed", "movement": {"taskId": 3}}}}
        self.assertTrue(work.settled_steps([pending, ended]))
        self.assertFalse(work.settled_steps([ended]))
        self.assertFalse(work.settled_steps([pending, ended, ended]))

    def test_ledger_pruning_protects_work_contract_and_placement_proof(self):
        ledger = [entry(), {"operation_id": "place", "kind": "tool", "name": "place_block", "status": "completed",
                           "world_effect": {"position": {"x": 2, "y": 64, "z": 0}, "name": "stone"}}]
        for i in range(40):
            ledger = upsert(ledger, {"operation_id": str(i), "status": "completed"})
        self.assertTrue({"work-root", "place"}.issubset({e["operation_id"] for e in ledger}))

    def test_place_receipt_requires_actual_matching_block_and_position(self):
        pos = {"x": 1, "y": 64, "z": 1}
        op = begin_operation("place", "tool", "place_block", {"position": pos, "block_name": "stone"})
        raw = {"success": True, "data": {"status": "completed", "actualBlock": "stone", "position": pos}, "error": None}
        self.assertEqual(settle_operation(op, "completed", raw)["world_effect"]["name"], "stone")
        raw["data"]["actualBlock"] = "dirt"
        self.assertNotIn("world_effect", settle_operation(op, "completed", raw))

    def test_scope_read_needs_complete_identical_original_cells(self):
        value = work.value(entry()).model_dump()
        value.update(skill="mine_vein", arguments=work.parameters("mine_vein", {"resource": "raw_iron", "count": 5}),
            data={"bounds": {"min": {"x": 1, "y": 64, "z": 0}, "max": {"x": 2, "y": 64, "z": 0}}, "scaffolds": [], "discovery_complete": True},
            cells=[{"position": {"x": 2, "y": 64, "z": 0}, "name": "iron_ore"}])
        progress = work.value({"work_progress": value})
        read = {"bounds": value["data"]["bounds"], "complete": True, "remaining": copy.deepcopy(value["cells"])}
        work.check_scope(progress, read)
        for variant in ("added", "removed", "type", "truncated", "incomplete"):
            observed = copy.deepcopy(read)
            if variant == "added":
                observed["remaining"].append({"position": {"x": 1, "y": 64, "z": 0}, "name": "stone"})
            elif variant == "removed":
                observed["remaining"] = []
            elif variant == "type":
                observed["remaining"][0]["name"] = "stone"
            elif variant == "truncated":
                observed["truncated"] = True
            else:
                observed["complete"] = False
            with self.assertRaises(ProgressError):
                work.check_scope(progress, observed)
