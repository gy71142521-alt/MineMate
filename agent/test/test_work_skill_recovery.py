"""Existing real Skills + Mock HTTP, including original-object continuation."""
import copy
import unittest

from app.orchestration import work_recovery as recovery
from app.orchestration.execution_ledger import begin_operation, settle_operation
from skills import SkillRequest
from skills.runtime import SkillSubmissionRejected
import test_gather_resource as gather
import test_chop_tree as tree
import test_region_vein as region


def contract(view, args):
    result = {"tool": "execute_skill", "success": view["success"], "data": view, "error": view["error"]}
    entry = settle_operation(begin_operation("root", "skill", view["skill"], args), "failed" if not view["success"] else "completed", result)
    return recovery.value(entry), result


async def resume(manager, progress, *, identity="next"):
    request = SkillRequest(player="Steve", request_id=identity, skill=progress.skill, arguments=progress.arguments,
                           max_tool_calls=192)
    submitted = await manager.submit(request, continuation=progress.model_dump())
    return await manager.wait_view(submitted["execution_id"], "Steve")


class GatherRecoveryTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        gather.GatherTests.setUpClass()
        cls.catalog = gather.GatherTests.catalog

    asyncSetUp = gather.GatherTests.asyncSetUp
    asyncTearDown = gather.GatherTests.asyncTearDown
    request = gather.GatherTests.request
    finish = gather.GatherTests.finish

    async def test_optional_drops_keep_remaining_budget_and_avoid_failed_stand(self):
        self.node.inventory = {}
        self.node.item_name, self.node.block_name = "wheat_seeds", "short_grass"
        self.node.optional_drop = self.node.auto_pickup = self.node.no_stands = True
        self.node.blocks = [{"name": "short_grass", "position": {"x": x, "y": 64, "z": 0}}
                            for x in (2, 7, -10)]
        args = {"resource": "wheat_seeds", "count": 2, "explore": True, "max_blocks": 3}
        first = await self.finish(args, max_tool_calls=7)
        self.assertEqual(first["error"]["code"], "CALL_LIMIT")
        value, raw = contract(first, args)
        self.assertEqual(value.data["remaining_attempts"], 1)
        root = {"name": value.skill, "work_progress": value.model_dump()}
        self.assertTrue(recovery.can_detour(root, {(7, 64, 0)}))
        self.assertFalse(recovery.can_detour(root, {(7, 64, 0), (9, 64, 0)}))
        for variant in ("no_gain", "no_permission", "not_optional", "wrong_reason", "unsettled"):
            with self.subTest(variant=variant):
                bad = copy.deepcopy(raw)
                params = args.copy()
                evidence = bad["data"]["data"]["recovery_observation"]
                if variant == "no_gain":
                    evidence["after"] = evidence["before"]
                elif variant == "no_permission":
                    params["explore"] = False
                elif variant == "not_optional":
                    bad["data"]["steps"][1]["result"]["data"]["sources"][0]["optionalDrop"] = False
                elif variant == "wrong_reason":
                    bad["error"]["code"] = "ITEM_UNREACHABLE"
                else:
                    bad["data"]["steps"][-1]["status"] = "uncertain"
                self.assertFalse((recovery.capture(bad, params) or {}).get("data"))
        self.node.no_stands = False
        self.node.calls.clear()
        second = await resume(self.manager, value)
        self.assertTrue(second["success"], second.get("error"))
        self.assertEqual(second["data"]["attempt_limit"], 1)
        self.assertEqual(self.node.inventory, {"wheat_seeds": 2})
        self.assertEqual([args["position"]["x"] for name, args in self.node.calls if name == "mine_block"], [-10])
        self.assertEqual(self.node.blocks[0]["position"]["x"], 7)

    async def test_partial_quantity_resumes_original_total_without_recollecting_prior_items(self):
        self.node.blocks = self.node.blocks[:1]
        self.node.inventory = {}
        args = {"resource": self.node.item_name, "count": 3}
        first = await self.finish(args)
        self.assertFalse(first["success"], first)
        value, raw = contract(first, args)
        self.assertEqual(value.state, "partial")
        self.assertEqual(self.node.inventory[self.node.item_name], 1)
        self.node.blocks = [{"name": self.node.block_name, "position": {"x": x, "y": 64, "z": 0}} for x in (3, 4)]
        before = len([1 for name, _ in self.node.calls if name == "mine_block"])
        second = await resume(self.manager, value)
        self.assertTrue(second["success"], second)
        self.assertEqual(self.node.inventory[self.node.item_name], 3)
        self.assertEqual(len([1 for name, _ in self.node.calls if name == "mine_block"]) - before, 2)
        self.assertEqual(first, raw["data"])

    async def test_internal_count_change_or_public_recovery_parameter_is_rejected_before_lease(self):
        self.node.blocks = self.node.blocks[:1]
        args = {"resource": self.node.item_name, "count": 3}
        first = await self.finish(args)
        value, _ = contract(first, args)
        request = SkillRequest(player="Steve", request_id="bad-count", skill="gather_resource", arguments={**value.arguments, "count": 2})
        with self.assertRaises(SkillSubmissionRejected):
            await self.manager.submit(request, continuation=value.model_dump())
        with self.assertRaises(SkillSubmissionRejected):
            await self.manager.submit(SkillRequest(player="Steve", request_id="public", skill="gather_resource",
                arguments={**value.arguments, "continuation": value.model_dump()}))
        self.assertFalse(self.node.leased)


class TreeRecoveryTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        tree.ChopTreeTests.setUpClass()
        cls.catalog = tree.ChopTreeTests.catalog

    asyncSetUp = tree.ChopTreeTests.asyncSetUp
    asyncTearDown = tree.ChopTreeTests.asyncTearDown
    request = tree.ChopTreeTests.request
    finish = tree.ChopTreeTests.finish

    async def first(self):
        self.node.trunk = self.node.trunk[:3]
        self.node.blocks = copy.deepcopy(self.node.trunk)
        self.node.inventory = {}
        self.node.fail_tool = "mine_block"
        result = await self.finish()
        self.assertFalse(result["success"])
        value, _ = contract(result, {})
        self.assertEqual(value.state, "partial")
        self.assertEqual(value.arguments["root_position"], self.node.root)
        return value

    async def test_resume_original_tree_with_missing_root_instead_of_searching_another_tree(self):
        value = await self.first()
        self.node.fail_tool = None
        offset = len(self.node.calls)
        result = await resume(self.manager, value)
        self.assertTrue(result["success"], result)
        checks = [args for name, args in self.node.calls[offset:] if name == "inspect_tree"]
        self.assertTrue(checks)
        self.assertTrue(all(args.get("root_position") == self.node.root and args.get("height") == 3 for args in checks))
        self.assertEqual(self.node.inventory["oak_log"], 3)
        self.assertEqual(len(result["data"]["mined"]), 3)
        self.assertFalse(self.node.leased)

    async def test_changed_original_tree_stops_before_any_further_world_changes(self):
        value = await self.first()
        self.node.fail_tool = None
        self.node.blocks[0]["name"] = "stone"
        offset = len(self.node.calls)
        result = await resume(self.manager, value)
        self.assertFalse(result["success"])
        self.assertEqual(result["error"]["code"], "WORK_SCOPE_CHANGED")
        self.assertFalse(any(name in recovery.WORLD_TOOLS for name, _ in self.node.calls[offset:]))

    async def test_outstanding_scaffold_cannot_restart_a_new_tree_or_cleanup_blindly(self):
        value = await self.first()
        raw_data = copy.deepcopy(value.data)
        raw_data["scaffolds"] = [{"position": {"x": 3, "y": 64, "z": 0}, "name": "oak_log", "recovered": False}]
        raw = {"success": False, "data": {"skill": "chop_tree", "status": "failed", "data": {
            **raw_data, "recovery_observation": {"before": value.before, "after": value.after}},
            "steps": []}, "error": {"code": "TREE_PILLAR_POSITION_CHANGED"}}
        entry = settle_operation(begin_operation("tree", "skill", "chop_tree", {}), "failed", raw)
        self.assertEqual(entry["status"], "unknown")
        self.assertEqual(entry["work_progress"]["reason"], "SCAFFOLDS_REQUIRE_INSPECTION")
        with self.assertRaises(SkillSubmissionRejected):
            await self.manager.submit(SkillRequest(player="Steve", request_id="unsafe", skill="chop_tree",
                arguments=value.arguments), continuation=entry["work_progress"])
        self.assertFalse(self.node.leased)


class RegionRecoveryTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        region.RegionVeinTests.setUpClass()
        cls.catalog = region.RegionVeinTests.catalog

    asyncSetUp = region.RegionVeinTests.asyncSetUp
    asyncTearDown = region.RegionVeinTests.asyncTearDown
    request = region.RegionVeinTests.request
    finish = region.RegionVeinTests.finish

    async def first(self, *, whole=False):
        self.node.batch_error = {"code": "NAVIGATION_FAILED"}
        self.node.inventory = {}
        args = {"resource": "raw_iron", "count": 3, "batch_size": 1}
        if whole:
            args.update(mode="whole_vein")
            args.pop("count")
        first = await self.finish(args)
        self.assertFalse(first["success"], first)
        value, _ = contract(first, args)
        self.assertEqual(value.state, "partial")
        self.assertTrue(value.cells)
        return value

    async def test_quantity_resume_uses_original_bounds_even_after_seed_was_mined(self):
        value = await self.first()
        self.node.batch_error = None
        offset = len(self.node.calls)
        result = await resume(self.manager, value)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.inventory["raw_iron"], 3)
        self.assertFalse(any(name == "find_block" for name, _ in self.node.calls[offset:]))
        self.assertTrue(all(args.get("bounds") == self.node.bounds for name, args in self.node.calls[offset:] if name == "inspect_excavation_region"))
        self.assertEqual(len(result["data"]["mined"]), 3)

    async def test_whole_vein_resume_keeps_original_inventory_baseline_and_full_region_goal(self):
        value = await self.first(whole=True)
        self.node.batch_error = None
        result = await resume(self.manager, value)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["region_check"]["solid_count"], 0)
        self.assertEqual(result["data"]["initial_count"], 0)
        self.assertEqual(len(result["data"]["mined"]), 3)

    async def test_new_block_in_previously_cleared_cell_requires_inspection(self):
        value = await self.first()
        self.node.batch_error = None
        self.node.fill.append({"name": "stone", "position": copy.deepcopy(self.node.bounds["min"])})
        offset = len(self.node.calls)
        result = await resume(self.manager, value)
        self.assertEqual(result["error"]["code"], "WORK_SCOPE_CHANGED")
        self.assertFalse(any(name in recovery.WORLD_TOOLS for name, _ in self.node.calls[offset:]))

    async def test_confirmed_completion_is_not_granted_by_inventory_alone(self):
        value = await self.first()
        self.node.batch_error = None
        result = await resume(self.manager, value)
        raw = {"success": True, "tool": "execute_skill", "data": result, "error": None}
        updated = recovery.value({"work_progress": recovery.capture(raw, value.arguments, value)})
        self.assertEqual(updated.state, "completed")
        observed = {"bounds": self.node.bounds, "complete": True, "remaining": [], "solidCount": 0, "targetCount": 0}
        self.assertTrue(recovery.verify_completed(updated, self.node.world(), observed))
        changed = copy.deepcopy(observed)
        changed["remaining"] = [{"name": "stone", "position": self.node.bounds["min"]}]
        self.assertFalse(recovery.verify_completed(updated, self.node.world(), changed))
