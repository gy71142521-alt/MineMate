import copy
import unittest

from app.execution.manager import ExecutionError
from skills.build_house import BuildHouse, HouseParameters


class Site:
    def __init__(self, amount=55):
        self.calls = []
        self.center = {"x": -4, "y": 64, "z": 12}
        self.position = {**self.center, "x": 0}
        self.available = amount
        self.complete = True
        self.unknown_batch = None
        self.ambiguous = False
        self.ids = set()
        self.grass = []
        self.changed = False

    async def snapshot(self):
        return {"availability": {"player": "available", "inventory": "available"},
                "player": {"dimension": "overworld", "position": self.position.copy(), "alive": True},
                "inventory": [{"name": "oak_planks", "count": self.available}]}

    def report_progress(self, data):
        self.progress = copy.deepcopy(data)

    async def call(self, tool, arguments, *, operation_id):
        assert operation_id not in self.ids
        self.ids.add(operation_id)
        self.calls.append(tool)
        if tool == "resolve_resource":
            data = {"ambiguous": self.ambiguous, "candidates": [
                {"kind": "block", "name": "oak_planks"}, {"kind": "block", "name": "dark_oak_planks"}]}
        elif tool == "inspect_house_site":
            data = {"center": self.center, "block_name": "oak_planks", "available": self.available,
                    "required": 55, "batchSize": 8, "valid": not self.changed or operation_id != "recheck",
                    "grass": self.grass.copy(),
                    "complete": arguments.get("placed") == 55 and self.complete}
        elif tool == "mine_block":
            if arguments["block_name"] == "snow":
                assert arguments["clear_snow_layer"] is True
                self.grass.remove({**arguments["position"], "plant": "snow"})
            else:
                assert arguments["block_name"] == "short_grass" and "clear_snow_layer" not in arguments
                self.grass.remove(arguments["position"])
            data = {"blockRemoved": True}
        elif tool == "goto_position":
            assert arguments["arrival_range"] == 0
            self.position = self.center
            data = {}
        elif tool == "build_house_batch":
            start = arguments["placed"]
            assert arguments["center"] == self.center
            if start == self.unknown_batch:
                raise ExecutionError("UNCONFIRMED_RESULT", uncertain=True)
            size = min(8, 55 - start)
            self.available -= size
            data = {"placed": start + size, "required": 55}
        else:
            raise AssertionError(tool)
        return {"data": data}


class HouseTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_only_when_allowed_and_before_starting_work(self):
        class Forest(Site):
            async def call(self, tool, arguments, *, operation_id):
                if tool == "inspect_house_site" and self.position["x"] == 0:
                    self.calls.append(tool)
                    raise ExecutionError("NO_HOUSE_SITE")
                if tool == "inspect_scout_route":
                    self.calls.append(tool)
                    return {"data": {"waypoint": self.center.copy()}}
                return await super().call(tool, arguments, operation_id=operation_id)

        skill = BuildHouse()
        site = Forest()
        with self.assertRaisesRegex(ExecutionError, "NO_HOUSE_SITE"):
            await skill.execute(site, HouseParameters())
        self.assertEqual(site.calls, ["inspect_house_site"])
        site = Forest()
        result = await skill.execute(site, HouseParameters(explore=True))
        self.assertEqual(site.calls[:4], ["inspect_house_site", "inspect_scout_route", "goto_position", "inspect_house_site"])
        self.assertEqual(result["waypoints"], [site.center])
        self.assertEqual(result["placed"], 55)

    async def test_batches_checked_against_structure_inventory_and_dimension(self):
        site, skill, params = Site(), BuildHouse(), HouseParameters(block_name="oak_planks")
        before = await site.snapshot()
        result = await skill.execute(site, params)
        after = await site.snapshot()
        self.assertEqual(site.calls, ["resolve_resource", "inspect_house_site", "goto_position"]
                         + ["build_house_batch"] * 7 + ["inspect_house_site"])
        def verified():
            return all(c.passed for c in skill.verify(params, result, before, after).checks)
        self.assertTrue(verified())
        after["inventory"][0]["count"] = 1
        self.assertFalse(verified())
        after["inventory"][0]["count"] = 0
        after["player"]["dimension"] = "nether"
        self.assertFalse(verified())
        after["player"]["dimension"] = "overworld"
        result["inspection"]["complete"] = False
        self.assertFalse(verified())

    async def test_insufficient_or_ambiguous_material_does_not_move(self):
        for ambiguous in (False, True):
            site = Site(54)
            site.ambiguous = ambiguous
            with self.assertRaises(ExecutionError) as error:
                await BuildHouse().execute(site, HouseParameters(block_name="oak_planks"))
            self.assertEqual(error.exception.code, "RESOURCE_AMBIGUOUS" if ambiguous else "ITEMS_INSUFFICIENT")
            self.assertNotIn("goto_position", site.calls)
            self.assertNotIn("build_house_batch", site.calls)

    async def test_uncertain_batch_keeps_previous_checkpoint_and_never_replays(self):
        site = Site()
        site.unknown_batch = 8
        with self.assertRaises(ExecutionError) as error:
            await BuildHouse().execute(site, HouseParameters())
        self.assertTrue(error.exception.uncertain)
        self.assertEqual(site.progress["placed"], 8)
        self.assertEqual(site.calls.count("build_house_batch"), 2)

    async def test_single_layer_of_snow_rechecked_before_clearing(self):
        site = Site()
        site.grass = [{**site.center, "plant": "snow"}]
        data = await BuildHouse().execute(site, HouseParameters())
        self.assertEqual(data["cleared"], 1)
        self.assertFalse(site.grass)

    async def test_only_planned_grass_is_removed_after_rechecking_site(self):
        site = Site()
        site.grass = [site.center]
        site.changed = True
        with self.assertRaises(ExecutionError) as error:
            await BuildHouse().execute(site, HouseParameters())
        self.assertEqual(error.exception.code, "SITE_CHANGED")
        self.assertNotIn("mine_block", site.calls)
        site = Site()
        site.grass = [site.center]
        data = await BuildHouse().execute(site, HouseParameters())
        self.assertEqual(data["cleared"], 1)
        self.assertLess(site.calls.index("mine_block"), site.calls.index("build_house_batch"))
