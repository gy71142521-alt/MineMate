import copy
import unittest

from app.execution.manager import ExecutionError
from skills.mine_vein import MineVein, MineVeinParameters


class Mine:
    def __init__(self):
        self.pos = {"x": 0, "y": 66, "z": 2}
        self.count = 0
        self.calls = []
        self.surveys = []
        self.scouts = []
        self.empty = 0
        self.failed = None
        self.fake_return = False
        self.return_error = None
        self.changed = False

    def report_progress(self, data):
        self.progress = copy.deepcopy(data)

    async def snapshot(self):
        return {"availability": {"player": "available", "inventory": "available"},
                "player": {"dimension": "overworld", "position": self.pos.copy()},
                "inventory": [{"name": "coal", "count": self.count}] if self.count else []}

    async def call(self, tool, args, *, operation_id, wait_seconds):
        self.calls.append(tool)
        entry = {"x": -3 if args.get("avoid") else 3, "y": 66, "z": 2}
        ore = {**entry, "x": entry["x"] + 1, "y": 65}
        blocks = [{"position": ore, "name": "coal_ore"}]
        if tool == "resolve_resource":
            data = {"ambiguous": False, "candidates": [{"name": "coal", "kind": "item"}]}
        elif tool == "inspect_mining_sources":
            data = {"available": True, "sources": [{"name": "coal_ore"}]}
        elif tool == "inspect_prospect":
            self.surveys.append(args)
            data = {"supported": True, "route": None if self.empty >= len(self.surveys) else {
                "stand": entry, "steps": [{"position": ore, "mode": "descend", "direction": "east", "blocks": blocks}]}}
        elif tool == "inspect_scout_route":
            self.scouts.append(args.copy())
            data = {"waypoint": {"x": len(self.surveys) * (-12 if args.get("avoid") else 12), "y": 66, "z": 0}}
        elif tool == "goto_position":
            if self.failed and self.calls.count(tool) == 1:
                raise self.failed
            if not self.count or not self.fake_return:
                self.pos = {k: args[k] for k in "xyz"}
            data = {}
        elif tool == "terrain_step":
            assert args["prospect_from"] == self.pos
            if not args["max_target_blocks"]:
                assert args["mode"] == "ascend" and args["direction"] == "west"
                assert not args["max_clear_blocks"] and not args["max_place_blocks"]
                if self.return_error:
                    raise self.return_error
                if not self.fake_return:
                    self.pos = {**self.pos, "x": self.pos["x"] - 1, "y": 66}
                return {"data": {"dugBlocks": [], "placedBlocks": [], "position": self.pos.copy()}}
            assert args["max_target_blocks"] == 1 and not args["max_place_blocks"]
            self.count += 1
            self.pos = {**self.pos, "x": self.pos["x"] + 1, "y": 65}
            data = {"dugBlocks": [{"position": self.pos.copy(), "name": "coal_ore"}],
                    "placedBlocks": [], "position": self.pos.copy()}
        elif tool == "inspect_block":
            data = {"name": "coal_ore" if self.changed else "air"}
        else:
            raise AssertionError(tool)
        return {"data": data}


class ProspectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.skill = MineVein()
        self.args = MineVeinParameters(resource="coal", count=1, strategy="prospect")

    async def test_canopy_escape_is_bounded_charged_and_requires_confirmation(self):
        class Trapped(Mine):
            confirmed = True
            empty = 0

            async def call(self, tool, args, **options):
                if tool == "mine_block":
                    self.calls.append(tool)
                    assert args["canopy_exit"] == {"x": 3, "y": 65, "z": 2}
                    return {"data": {"blockRemoved": self.confirmed, "position": args["position"]}}
                result = await super().call(tool, args, **options)
                if tool == "inspect_prospect":
                    result["data"]["canopy"] = {"position": {"x": 3, "y": 65, "z": 2},
                        "blocks": [{"name": "oak_leaves", "position": {"x": x, "y": 67, "z": 2}} for x in [1, 2]]}
                return result

        m = Trapped()
        m.empty = 2
        data = await self.skill.execute(m, self.args)
        self.assertEqual(m.calls.count("mine_block"), 2)
        self.assertEqual(data["cleared_blocks"], 2)
        self.assertEqual(len(data["waypoints"]), 1)
        self.assertEqual(m.surveys[1]["clear_budget"], self.args.max_clear_blocks - 2)
        for budget in [1, 2]:
            m = Trapped()
            m.empty = 1
            m.confirmed = False
            with self.assertRaises(ExecutionError) as error:
                await self.skill.execute(m, self.args.model_copy(update={"max_clear_blocks": budget}))
            self.assertEqual(m.calls.count("mine_block"), int(budget == 2))
            self.assertEqual(error.exception.uncertain, budget == 2)
            self.assertNotIn("terrain_step", m.calls)

    async def test_walk_to_new_view_and_return_check_inventory_and_scope(self):
        m = Mine()
        m.empty = 1
        before = await m.snapshot()
        data = await self.skill.execute(m, self.args)
        after = await m.snapshot()
        self.assertEqual(len(data["waypoints"]), 1)
        self.assertEqual(m.calls.count("terrain_step"), 2)
        self.assertEqual(after["player"]["position"], data["last_entrance"])
        def verified():
            return all(c.passed for c in self.skill.verify(self.args, data, before, after).checks)
        self.assertTrue(verified())
        after["inventory"][0]["count"] = 0
        self.assertFalse(verified())
        after["inventory"][0]["count"] = 1
        data["checked_air"].clear()
        self.assertFalse(verified())

    async def test_blocked_scout_uses_alternative_direction_only_if_settled(self):
        m = Mine()
        m.empty = 1
        m.failed = ExecutionError("NAVIGATION_FAILED")
        data = await self.skill.execute(m, self.args)
        self.assertEqual([p["x"] for p in data["waypoints"]], [12, -12])
        self.assertEqual(m.scouts[1]["avoid"], data["waypoints"][0])
        self.assertEqual(data["blocked_waypoint"]["reason"], "NAVIGATION_FAILED")
        m = Mine()
        m.empty = 1
        m.failed = ExecutionError("NAVIGATION_FAILED", uncertain=True)
        with self.assertRaises(ExecutionError):
            await self.skill.execute(m, self.args)
        self.assertEqual(len(m.scouts), 1)

    async def test_failed_navigation_switches_stand_once_unknown_never_retries(self):
        m = Mine()
        m.failed = ExecutionError("NAVIGATION_FAILED")
        await self.skill.execute(m, self.args)
        self.assertEqual(m.surveys[1]["avoid"]["x"], 3)
        self.assertEqual(m.calls.count("terrain_step"), 2)
        m = Mine()
        m.failed = ExecutionError("NAVIGATION_FAILED", uncertain=True)
        with self.assertRaises(ExecutionError):
            await self.skill.execute(m, self.args)
        self.assertEqual(len(m.surveys), 1)
        self.assertNotIn("terrain_step", m.calls)

    async def test_failed_step_can_walk_to_same_stair_once_without_digging(self):
        m = Mine()
        m.return_error = ExecutionError("TERRAIN_MOVE_FAILED")
        data = await self.skill.execute(m, self.args)
        self.assertEqual(m.pos, data["last_entrance"])
        self.assertEqual(data["return_recovery"]["to"], data["last_entrance"])
        self.assertEqual(data["route_steps"], 3)
        self.assertEqual(m.calls.count("goto_position"), 2)
        self.assertEqual(m.calls.count("terrain_step"), 2)
        self.assertEqual(m.count, 1)

    async def test_return_navigation_cannot_bypass_budget_unknown_or_obstacle(self):
        for failure, limit in [(ExecutionError("TERRAIN_MOVE_FAILED", uncertain=True), 6),
                               (ExecutionError("TERRAIN_MOVE_FAILED"), 2), (ExecutionError("PROSPECT_CHANGED"), 6)]:
            m = Mine()
            m.return_error = failure
            with self.assertRaises(ExecutionError) as error:
                await self.skill.execute(m, self.args.model_copy(update={"max_route_steps": limit}))
            self.assertIs(error.exception, failure)
            self.assertEqual(m.calls.count("goto_position"), 1)
            self.assertEqual(m.count, 1)
        m = Mine()
        m.return_error, m.fake_return = ExecutionError("TERRAIN_MOVE_FAILED"), True
        with self.assertRaises(ExecutionError) as error:
            await self.skill.execute(m, self.args)
        self.assertEqual(error.exception.code, "PROSPECT_ARRIVAL_UNCONFIRMED")

    async def test_timeout_inside_next_cell_still_requires_navigation_and_final_snapshot(self):
        class Late(Mine):
            async def call(self, tool, args, **options):
                result = await super().call(tool, args, **options)
                if tool == "terrain_step" and args["mode"] == "ascend":
                    raise ExecutionError("TERRAIN_MOVE_FAILED")
                return result
        m = Late()
        data = await self.skill.execute(m, self.args)
        self.assertTrue(data["returned"])
        self.assertEqual(m.calls.count("goto_position"), 2)
        self.assertEqual(data["route_steps"], 3)

    async def test_empty_world_bounded_and_existing_inventory_avoids_mining(self):
        m = Mine()
        m.empty = 20
        with self.assertRaises(ExecutionError) as e:
            await self.skill.execute(m, self.args)
        self.assertEqual(e.exception.code, "EXPLORATION_LIMIT")
        self.assertEqual(m.calls.count("goto_position"), 16)
        m = Mine()
        m.count = 1
        await self.skill.execute(m, self.args)
        self.assertEqual(m.calls, ["resolve_resource"])

    async def test_failed_return_or_unchanged_ore_does_not_claim_success(self):
        for flag in ("fake_return", "changed"):
            m = Mine()
            setattr(m, flag, True)
            with self.assertRaises(ExecutionError):
                await self.skill.execute(m, self.args)
            self.assertEqual(m.calls.count("terrain_step"), 2 if flag == "fake_return" else 1)
            self.assertEqual(m.count, 1)

    async def test_delayed_drop_from_new_site_is_checked_locally_without_digging_a_path(self):
        class Delayed(Mine):
            async def call(self, tool, args, **options):
                if tool == "nearby_entities":
                    drop = {"id": 7, "itemName": "coal", "position": self.pos.copy()}
                    return {"data": {"available": True, "items": [] if self.count else [drop]}}
                if tool == "collect_item":
                    assert args["entity_id"] == 7
                    self.count += 1
                    return {"data": {"collected": 1}}
                result = await super().call(tool, args, **options)
                if tool == "terrain_step" and args["max_target_blocks"]:
                    self.count = 0
                return result

        m = Delayed()
        m.pos["x"] = -32
        data = await self.skill.execute(m, self.args)
        self.assertEqual(m.count, 1)
        self.assertTrue(data["drops_verified"])
        self.assertTrue(data["returned"])
        self.assertEqual(m.calls.count("terrain_step"), 2)
