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
    def test_only_empty_read_only_building_material_search_has_no_work_to_resume(self):
        raw = observation(quantity=0)
        raw["error"]["code"] = "RESOURCE_NOT_FOUND"
        data = raw["data"]
        data["data"].update(attempt_count=0, blocks_mined=0, collected=0,
                            sources=["oak_log"], sources_truncated=False)
        data["calls"] = 3
        data["steps"] = [{"tool": tool, "request_id": str(i), "status": "completed", "arguments": {},
                          "result": {"success": True, "error": None, "data": {"status": "completed"}}}
                         for i, tool in enumerate(["resolve_resource", "inspect_mining_sources", "find_block"])]
        data["steps"][-1]["arguments"] = {"block_name": "oak_log"}
        data["steps"][-1]["result"]["data"].update(blocks=[], truncated=False)
        start = begin_operation("lookup", "skill", "gather_resource", arguments())
        def settle(value):
            return settle_operation(start, "failed", value, building_supplies=True)
        saved = settle(raw)
        self.assertEqual(saved["status"], "failed")
        self.assertTrue(saved["evidence"]["empty_material_search"])
        self.assertEqual(saved["node_request_ids"], ["0", "1", "2"])
        self.assertNotIn("work_progress", saved)
        self.assertIn("work_progress", settle_operation(start, "failed", raw))
        for tool in ("mine_block", "clear_path", "collect_item", "goto_position"):
            modified = copy.deepcopy(raw)
            modified["data"]["steps"][1]["tool"] = tool
            self.assertIn("work_progress", settle(modified))
        for missing in ("truncated", "inventory", "attempt", "missing_step", "uncertain"):
            modified = copy.deepcopy(raw)
            d = modified["data"]
            if missing == "truncated":
                d["steps"][-1]["result"]["data"]["truncated"] = True
            elif missing == "inventory":
                d["data"]["recovery_observation"]["after"] = world(oak_log=1)
            elif missing == "attempt":
                d["data"]["attempt_count"] = 1
            elif missing == "missing_step":
                d["calls"] += 1
            else:
                d["steps"][-1]["result"]["data"]["status"] = "uncertain"
            self.assertNotIn("empty_material_search", settle(modified)["evidence"])

    def test_verified_chop_can_replace_only_an_incidental_empty_log_lookup(self):
        from app.orchestration.models import PlanDecision, Goal, PlanStep

        plan = PlanDecision(mode="plan", goal="砍树做木镐", outcome=Goal(kind="inventory",
            required_skill="craft_item", verify_inventory=[{"item": "wooden_pickaxe", "mode": "increase", "count": 1}]),
            steps=[PlanStep(title="砍树", success_criteria="取得原木", skill="chop_tree"),
                   PlanStep(title="木镐", success_criteria="新增木镐", skill="craft_item")])
        args = {**arguments(), "explore": True, "block_name": "oak_log"}
        start = begin_operation("lookup", "skill", "gather_resource", args)
        raw = observation(quantity=0)
        raw["error"]["code"] = "RESOURCE_NOT_FOUND"
        data = raw["data"]
        data["data"].update(attempt_count=0, blocks_mined=0, collected=0,
                            sources=["oak_log"], sources_truncated=False)
        data["calls"] = 4
        data["steps"] = [{"tool": tool, "request_id": str(i), "status": "completed", "arguments": {},
                          "result": {"success": True, "error": None, "data": {"status": "completed"}}}
                         for i, tool in enumerate(["resolve_resource", "resolve_resource", "inspect_mining_sources", "find_block"])]
        data["steps"][1]["arguments"] = {"query": "oak_log", "kind": "block"}
        data["steps"][2]["arguments"] = data["steps"][3]["arguments"] = {"block_name": "oak_log"}
        data["steps"][3]["result"]["data"].update(blocks=[], truncated=False)
        lookup = settle_operation(start, "failed", raw)
        self.assertTrue(work.active(lookup))
        tree = {"name": "chop_tree", "status": "completed", "operation_id": "cut", "work_progress": {
            "skill": "chop_tree", "state": "completed", "reason": "verified", "item_name": "oak_log",
            "arguments": work.parameters("chop_tree", {}), "before": world(), "after": world(oak_log=3)}}
        for case in ("normal", "quantity", "explicit", "other", "no_gain", "movement", "mismatch", "failed"):
            with self.subTest(case=case):
                old, cut, goal = copy.deepcopy((lookup, tree, plan))
                if case == "quantity":
                    goal.outcome.verify_inventory[0].item = "oak_log"
                elif case == "explicit":
                    goal.steps[1].skill = "gather_resource"
                elif case == "other":
                    cut["work_progress"].update(item_name="birch_log", after=world(birch_log=3))
                elif case == "no_gain":
                    cut["work_progress"]["after"] = world()
                elif case in {"movement", "mismatch"}:
                    invalid = copy.deepcopy(raw)
                    if case == "movement":
                        invalid["data"]["steps"][1]["tool"] = "goto_position"
                    else:
                        invalid["data"]["steps"][1]["arguments"]["query"] = "birch_log"
                    old = settle_operation(start, "failed", invalid)
                elif case == "failed":
                    cut["status"] = "failed"
                work.reconcile_log_searches([old, cut], cut, goal)
                self.assertEqual(work.active(old), case != "normal")
                self.assertEqual(old["status"], "failed")
                self.assertEqual(old["evidence"].get("superseded_by"), "cut" if case == "normal" else None)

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

        failed = copy.deepcopy(ended)
        failed["status"] = failed["result"]["data"]["status"] = "failed"
        failed["result"]["data"]["movement"]["status"] = "failed"
        polling = copy.deepcopy(pending)
        polling.update(tool="get_movement_task", request_id="waiting", arguments={"task_id": 3})
        pending["result"]["data"]["movement"]["status"] = "goto"
        polling["result"]["data"]["movement"]["status"] = "running"
        self.assertTrue(work.settled_steps([pending, polling, failed]))
        self.assertFalse(work.settled_steps([polling, failed]))
        self.assertFalse(work.settled_steps([pending, failed, ended]))
        for variant in ("cancelled", "running", "mismatch", "query_failed", "unknown", "bad_argument"):
            with self.subTest(variant=variant):
                invalid = copy.deepcopy(failed)
                response = invalid["result"]
                movement = response["data"]["movement"]
                if variant == "mismatch":
                    movement["taskId"] = 4
                elif variant == "bad_argument":
                    invalid["arguments"]["task_id"] = 5
                elif variant == "query_failed":
                    response["success"] = False
                elif variant == "unknown":
                    response["data"]["status"] = "uncertain"
                else:
                    movement["status"] = variant
                self.assertFalse(work.settled_steps([pending, invalid]))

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
