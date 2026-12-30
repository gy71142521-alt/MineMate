"""Bounded shared world for actual Runtime/Skill integration, never a game server.

Only listed fixture actions are modeled. Recipes and classification are exported
from Node production code. Physical mining, navigation and furnace time remain
controlled observations; this does not measure model accuracy or Minecraft play.
"""
import copy
import json
import math

import httpx

from app.tool_client import validate
from test_execution import MockNode, LEASE


TABLE = {"x": 0, "y": 64, "z": 2}
CHEST = {"x": -2, "y": 64, "z": 0}
FURNACE = {"x": 2, "y": 64, "z": 2}


def key(position):
    return tuple(position[a] for a in "xyz")


class LongTaskWorld(MockNode):
    def __init__(self, exported):
        super().__init__(exported["catalog"])
        self.exported = exported
        self.definitions = {tool["name"]: tool for tool in self.catalog}
        self.location = {"x": 0.5, "y": 64, "z": 0.5}
        self.inventory = {}
        self.stock = {}
        self.stock_limit = 4096
        self.resources = {key({"x": 2, "y": y, "z": 0}): "oak_log" for y in (64, 65, 66)}
        self.placed = {}
        self.furnace = {"position": FURNACE, "type": "furnace", "input": None, "fuel": None, "output": None,
                        "fuelSeconds": 0, "fuelRemaining": 0, "progress": 0}
        self.http_calls = []
        self.mutations = []
        self.uncertain_once = None
        self.steal_craft_once = False

    def world(self):
        result = super().world()
        result["player"].update(position=copy.deepcopy(self.location), alive=True)
        return result

    def observation(self):
        return {"status": "completed", "containerId": "chest:-2,64,0", "blockName": "chest", "position": CHEST,
            "positions": [CHEST], "dimension": "overworld", "pairingComplete": True, "inventoryObserved": True,
            "capacity": 27, "emptySlots": 27 - len([n for n, c in self.stock.items() if c]), "observedAt": 1,
            "items": [{"name": name, "count": count, "slot": index} for index, (name, count) in enumerate(self.stock.items()) if count],
            "classification": {"inferredCategory": "mixed", "occupiedSlots": len(self.stock), "slotCounts": {}}}

    def block(self, position):
        if position == CHEST:
            return "chest"
        return self.placed.get(key(position), self.resources.get(key(position), "stone" if position["y"] == 63 else "air"))

    def recipe(self, item, count):
        variants = []
        for base in self.exported["recipes"][item]:
            recipe = copy.deepcopy(base)
            operations = math.ceil(count / base["output"]["count"])
            recipe["operations"] = operations
            recipe["output"]["count"] *= operations
            for entry in recipe["ingredients"]:
                entry["count"] *= operations
                entry["available"] = self.inventory.get(entry["name"], 0)
                entry["missing"] = max(0, entry["count"] - entry["available"])
            for entry in recipe["delta"]:
                entry["count"] *= operations
            variants.append(recipe)
        variants.sort(key=lambda r: sum(i["missing"] for i in r["ingredients"]))
        if not variants:
            raise AssertionError(f"fixture has no real recipe: {item}")
        return variants

    def finish_smelting(self):
        """Explicit test event, not an automatic success on furnace inspection."""
        ore, fuel = self.furnace["input"], self.furnace["fuel"]
        assert ore and fuel and self.exported["rules"]["FUEL"][fuel["name"]] * fuel["count"] >= ore["count"]
        self.furnace.update(input=None, fuel=None, output={"name": self.exported["rules"]["SMELTING"][ore["name"]],
                                                          "count": ore["count"]}, fuelSeconds=0)

    def handle(self, request):
        payload = json.loads(request.content) if request.content else {}
        self.http_calls.append((request.method, request.url.path, copy.deepcopy(payload)))
        if request.url.path != "/api/tools/execute":
            return super().handle(request)
        name, args, identity = payload["tool"], payload["arguments"], payload["requestId"]
        assert name in self.definitions and validate(self.definitions[name]["parameters"], args), (name, args)
        assert payload["instanceId"] == self.instance and payload["generation"] == self.generation
        if payload.get("leaseId"):
            assert self.leased and payload["leaseId"] == LEASE
        else:
            assert not self.leased, "direct Runtime action raced a Skill lease"
        if identity in self.receipts:
            return httpx.Response(200, json={"success": True, "data": self.receipts[identity]["result"], "error": None})
        self.calls.append((name, copy.deepcopy(args)))
        before = (copy.deepcopy(self.inventory), copy.deepcopy(self.stock), copy.deepcopy(self.furnace), copy.deepcopy(self.placed))
        data, error = {"status": "completed"}, None
        def fail(code):
            nonlocal error
            error = {"code": code, "message": "controlled fixture condition"}

        if name == "resolve_resource":
            data.update(ambiguous=False, candidates=[{"name": args["query"], "kind": args["kind"]}])
        elif name == "inspect_mining_sources":
            assert args["item_name"] == "oak_log"
            data.update(available=True, sources=[{"name": "oak_log"}], truncated=False)
        elif name == "find_block":
            blocks = [{"position": dict(zip("xyz", point)), "name": block} for point, block in (self.resources | self.placed).items()
                      if block == args["block_name"]]
            data.update(blocks=blocks[:args["max_results"]], truncated=len(blocks) > args["max_results"])
        elif name == "inspect_block":
            data.update(position=args["position"], name=self.block(args["position"]), visible=True, diggable=True)
        elif name == "mine_block":
            if self.resources.get(key(args["position"])) != args["block_name"]:
                fail("BLOCK_CHANGED")
            else:
                item = self.resources.pop(key(args["position"]))
                self.inventory[item] = self.inventory.get(item, 0) + 1
                data.update(blockRemoved=True, pickupVerified=False, completionScope="block_removal")
        elif name == "nearby_entities":
            data.update(available=True, truncated=False, items=[])
        elif name == "find_interaction_positions":
            p = args["position"]
            data.update(candidates=[{"position": {**p, "x": p["x"] - 1}}])
        elif name == "goto_position":
            self.location = {axis: args[axis] for axis in "xyz"}
            data.update(status="pending", movement={"taskId": len(self.calls)})
        elif name == "get_movement_task":
            data.update(movement={"taskId": args["task_id"], "status": "arrived"})
        elif name == "inspect_recipe":
            variants = self.recipe(args["item_name"], args.get("count", 1))
            data.update(item=args["item_name"], recipes=variants[:args.get("max_results", 8)], truncated=False)
        elif name == "craft_item":
            recipe = self.recipe(args["item_name"], args["count"])[0]
            if any(i["missing"] for i in recipe["ingredients"]):
                fail("MATERIALS_MISSING")
            elif recipe["requiresTable"] and (not args.get("position") or self.block(args["position"]) != "crafting_table"):
                fail("WRONG_TABLE")
            else:
                for delta in recipe["delta"]:
                    self.inventory[delta["name"]] = self.inventory.get(delta["name"], 0) + delta["count"]
                    assert self.inventory[delta["name"]] >= 0
                output = recipe["output"]["count"]
                data.update(item=args["item_name"], expected=output, actualIncrease=output)
                if self.steal_craft_once:
                    self.steal_craft_once = False
                    self.inventory[args["item_name"]] -= output
        elif name == "inspect_placement":
            if self.block(args["position"]) != "air":
                fail("OCCUPIED")
            else:
                data.update(placeable=True, position=args["position"])
        elif name == "place_block":
            if self.inventory.get(args["block_name"], 0) < 1:
                fail("ITEM_MISSING")
            elif self.block(args["position"]) != "air":
                fail("OCCUPIED")
            else:
                self.inventory[args["block_name"]] -= 1
                self.placed[key(args["position"])] = args["block_name"]
                data.update(position=args["position"], actualBlock=args["block_name"])
        elif name == "classify_container_item":
            data.update(category=self.exported["categories"][args["item_name"]])
        elif name == "inspect_containers":
            assert args.get("position") == CHEST
            data.update(exists=True, containers=[self.observation()], truncated=False)
        elif name == "open_container":
            assert args["position"] == CHEST
            data.update(self.observation())
        elif name == "transfer_item":
            item, deposit = args["item_name"], args["direction"] == "deposit"
            assert args["expected_container_id"] == self.observation()["containerId"]
            available = max(0, self.inventory.get(item, 0) - args.get("retain_count", 0)) if deposit else self.stock.get(item, 0)
            space = max(0, self.stock_limit - sum(self.stock.values())) if deposit else 4096
            count = min(args["count"], available, space)
            if not count:
                fail("NO_SPACE" if not space else "INSUFFICIENT_ITEMS")
            else:
                delta = -count if deposit else count
                data.update(item=item, moved=count, inventoryBefore=self.inventory.get(item, 0), containerBefore=self.stock.get(item, 0))
                self.inventory[item] = self.inventory.get(item, 0) + delta
                self.stock[item] = self.stock.get(item, 0) - delta
                data.update(inventoryAfter=self.inventory[item], containerAfter=self.stock[item], inventoryDelta=delta, containerDelta=-delta)
        elif name == "sort_container":
            data.update(containerId=self.observation()["containerId"], verified=True, freedSlots=0,
                        verification={k: True for k in ("itemsConserved", "inventoryUnchanged", "cursorEmpty", "grouped", "consolidated", "layoutConfirmed")})
        elif name == "inspect_smelting_recipe":
            item, count = args["item_name"], args.get("count", 1)
            available = self.inventory.get(item, 0)
            data.update(input={"name": item, "count": count, "available": available, "missing": max(0, count - available)},
                output={"name": self.exported["rules"]["SMELTING"][item], "count": count},
                fuels=[{"name": fuel, "count": math.ceil(count / capacity), "available": self.inventory.get(fuel, 0),
                        "missing": max(0, math.ceil(count / capacity) - self.inventory.get(fuel, 0))}
                       for fuel, capacity in self.exported["rules"]["FUEL"].items()])
        elif name == "open_furnace":
            assert args["position"] == FURNACE and self.block(FURNACE) == "furnace"
            data.update(copy.deepcopy(self.furnace))
        elif name in {"furnace_add_input", "furnace_add_fuel"}:
            slot, item = ("input", args["item_name"]) if name == "furnace_add_input" else ("fuel", args["fuel_name"])
            count = args["count"]
            assert self.block(FURNACE) == "furnace" and not self.furnace[slot] and self.inventory.get(item, 0) >= count
            self.inventory[item] -= count
            self.furnace[slot] = {"name": item, "count": count}
            data.update(inventoryDelta=-count)
        elif name == "furnace_take_output":
            output = self.furnace["output"]
            if not output:
                fail("OUTPUT_NOT_READY")
            else:
                item, count = output["name"], output["count"]
                self.inventory[item] = self.inventory.get(item, 0) + count
                self.furnace["output"] = None
                data.update(taken=count, item=item, actualIncrease=count)
        else:
            raise AssertionError(f"Unmodeled long-task fixture tool: {name}")
        if self.uncertain_once == name:
            self.uncertain_once = None
            data["status"] = "uncertain"
        result = {"success": error is None, "tool": name, "data": data if error is None else None, "error": error}
        if before != (self.inventory, self.stock, self.furnace, self.placed):
            self.mutations.append({"tool": name, "arguments": copy.deepcopy(args), "request_id": identity})
        self.receipts[identity] = {"requestId": identity, "result": copy.deepcopy(result), "running": False, "instanceId": self.instance}
        return httpx.Response(200, json={"success": True, "data": result, "error": None})
