"""Real Skill execution + Mock HTTP: accept once, then store only remaining cargo."""
import asyncio
import unittest

from app.orchestration import deposit_progress as progress
from app.orchestration.execution_ledger import begin_operation, settle_operation
from skills import SkillRequest
import test_source_haul_skill as setup_fixture


class ReceiveSkillTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        setup_fixture.SourceHaulSkillTests.setUpClass()
        cls.catalog = setup_fixture.SourceHaulSkillTests.catalog
        cls.classes = setup_fixture.SourceHaulSkillTests.classes

    asyncSetUp = setup_fixture.SourceHaulSkillTests.asyncSetUp
    asyncTearDown = setup_fixture.SourceHaulSkillTests.asyncTearDown

    async def first(self, *, space=2, explicit=False, extra=False, expire=False, multiple=False):
        self.node.inventory_capacity = 4096
        self.node.capacities[2] = sum(self.node.boxes[2].values()) + space
        args = {"mode": "receive", "receive_seconds": 1 if expire else 60}
        if explicit:
            args["items"] = [{"item_name": "iron_ingot", "count": 5}]
        if multiple:
            args["items"] = [{"item_name": "oak_log", "count": 3}, {"item_name": "iron_ingot", "count": 5}]
        request = SkillRequest(player="Steve", request_id="receive-first", skill="deposit_items", arguments=args)
        submitted = await self.manager.submit(request)
        async with asyncio.timeout(3):
            while (self.manager.view(submitted["execution_id"], "Steve")["data"] or {}).get("stage") != "receiving":
                await asyncio.sleep(0.005)
        self.node.inventory["iron_ingot"] += 7 if extra else 5
        if extra:
            self.node.inventory["oak_log"] = 3
        if multiple:
            self.node.inventory["oak_log"] = 3
        if not expire:
            self.assertTrue(self.manager.finish_receipt("Steve", "结束"))
        result = await asyncio.wait_for(self.manager.wait_view(submitted["execution_id"], "Steve"), 6)
        self.assertEqual(result["error"]["code"], "DEPOSIT_INCOMPLETE", result)
        raw = {"tool": "execute_skill", "success": False, "data": result, "error": result["error"]}
        value = progress.progress_value(settle_operation(begin_operation("receive-root", "skill", "deposit_items", args), "failed", raw))
        self.assertFalse(self.manager.finish_receipt("Steve", "结束"))
        return value, result

    async def resume(self, value):
        args = {"mode": "inventory", "items": [{"item_name": t.item_name, "count": t.requested} for t in value.targets]}
        effective = progress.remaining_arguments(value, args, [t.item_name for t in value.targets])
        request = SkillRequest(player="Steve", request_id="receive-rest", skill="deposit_items", arguments=effective)
        submitted = await self.manager.submit(request)
        result = await asyncio.wait_for(self.manager.wait_view(submitted["execution_id"], "Steve"), 6)
        return result, effective

    async def test_once_received_rest_stored_without_inviting_player_or_reopening_window(self):
        value, first = await self.first()
        self.assertEqual(first["data"]["received_inventory"], {"iron_ingot": 6, "coal": 1})
        self.assertEqual(self.node.inventory, {"iron_ingot": 4, "coal": 1})
        self.node.boxes[2]["iron_ingot"] -= 3
        offset = len(self.node.calls)
        result, args = await self.resume(value)
        self.assertTrue(result["success"], result)
        self.assertNotIn("announce_item_receipt", [n for n, _ in self.node.calls[offset:]])
        self.assertEqual(sum(n == "announce_item_receipt" for n, _ in self.node.calls), 1)
        self.assertEqual(self.node.inventory, {"iron_ingot": 1, "coal": 1})
        self.assertTrue(all(a["direction"] == "deposit" for n, a in self.node.calls[offset:] if n == "transfer_item"))
        receipt = progress.deposit_receipt({"tool": "execute_skill", "success": True, "data": result, "error": None}, args)
        updated = progress.progress_value({"deposit_progress": progress.advance_progress(value, receipt, "next")})
        self.assertTrue(progress.verify_completed_progress(updated, self.node.world()))
        self.assertFalse(self.node.leased)

    async def test_completely_full_warehouse_keeps_all_received_cargo_then_resumes(self):
        value, _ = await self.first(space=0)
        self.assertEqual(value.targets[0].deposited, 0)
        self.node.boxes[2]["iron_ingot"] -= 5
        result, _ = await self.resume(value)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.inventory, {"iron_ingot": 1, "coal": 1})

    async def test_explicit_reception_surplus_and_unselected_new_items_stay_in_inventory(self):
        value, _ = await self.first(explicit=True, extra=True)
        self.assertEqual(value.retained, {"iron_ingot": 3, "coal": 1, "oak_log": 3})
        self.node.boxes[2]["iron_ingot"] -= 3
        result, _ = await self.resume(value)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.node.inventory, {"iron_ingot": 3, "coal": 1, "oak_log": 3})

    async def test_still_full_remainder_has_no_fresh_invitation_or_extra_transfer(self):
        value, _ = await self.first()
        before = dict(self.node.inventory)
        offset = len(self.node.calls)
        result, args = await self.resume(value)
        self.assertEqual(result["error"]["code"], "DEPOSIT_INCOMPLETE")
        self.assertNotIn("announce_item_receipt", [n for n, _ in self.node.calls[offset:]])
        self.assertEqual(self.node.inventory, before)
        receipt = progress.deposit_receipt({"tool": "execute_skill", "success": False, "data": result, "error": result["error"]}, args)
        self.assertEqual(progress.advance_progress(value, receipt, "full")["targets"], value.model_dump()["targets"])
        self.assertFalse(self.node.leased)

    async def test_window_deadline_still_produces_a_closed_and_recoverable_batch(self):
        value, result = await self.first(expire=True)
        self.assertEqual(result["data"]["receive_end_reason"], "timeout")
        self.assertEqual(value.reception.end_reason, "timeout")
        self.assertFalse(self.node.leased)

    async def test_explicit_multi_item_order_is_independent_of_inventory_slot_order(self):
        value, result = await self.first(multiple=True)
        self.assertEqual([t.item_name for t in value.targets], ["oak_log", "iron_ingot"])
        self.assertEqual([r["deposited"] for r in result["data"]["requests"]], [3, 2])
        self.node.boxes[2]["iron_ingot"] -= 3
        offset = len(self.node.calls)
        result, _ = await self.resume(value)
        self.assertTrue(result["success"], result)
        self.assertTrue(all(a["item_name"] == "iron_ingot" for n, a in self.node.calls[offset:] if n == "transfer_item"))
        self.assertEqual(sum(s["result"]["data"]["moved"] for s in result["steps"]
                             if s["tool"] == "transfer_item" and s["result"]["success"]), 3)
        self.assertEqual({n: c for n, c in self.node.inventory.items() if c}, {"iron_ingot": 1, "coal": 1})
