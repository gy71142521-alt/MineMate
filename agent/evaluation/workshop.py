"""加工场景的有界状态机：共享真实模拟库存，未知场景不自动成功。"""

import copy
import math
import json
import subprocess
from functools import lru_cache
from pathlib import Path

from .assertions import inventory


def success(**data):
    return {"success": True, "data": {"status": "completed", **data}, "error": None}


def failure(code, data=None):
    return {"success": False, "data": data, "error": {"code": code, "message": "受控模拟场景中的条件不满足。"}}


def distance(a, b):
    return math.sqrt(sum((a[k] - b[k]) ** 2 for k in ("x", "y", "z")))


@lru_cache(maxsize=64)
def sort_plan(encoded):
    """复用本地可信Node源码的纯计划函数；不创建Bot，不模拟网络点击。"""
    root = Path(__file__).resolve().parents[2] / "minecraft-bot"
    source = ("const fs=require('node:fs'),Module=require('node:module'),path=require('node:path');"
              "const file=path.resolve('src/tools/interaction/sort.js'),m=new Module(file,module);"
              "m.filename=file;m.paths=Module._nodeModulePaths(path.dirname(file));"
              "m._compile(fs.readFileSync(file,'utf8')+'\\nmodule.exports={planSort};',file);"
              "process.stdout.write(JSON.stringify(m.exports.planSort(JSON.parse(fs.readFileSync(0,'utf8')))));")
    result = subprocess.run(["node", "-e", source], input=encoded.encode(), cwd=root,
                            capture_output=True, check=True, timeout=10)
    return json.loads(result.stdout)


class WorkshopSimulation:
    def __init__(self, game, definition):
        self.game = game
        self.definition = definition
        self.containers = [c.model_dump() for c in definition.containers]
        self.recipes = {r.item_name: r for r in definition.recipes}
        self.known_items = set(definition.drop_items) | {"crafting_table"} | set(self.recipes)
        self.known_items.update(n for r in definition.recipes for n in r.ingredients)
        self.known_items.update(n for c in definition.containers for n in c.items)
        self.known_items.update(definition.stack_sizes)
        self.registry = None
        self.sorted_layouts = {}
        if definition.registry_version:
            # 延迟导入避免模拟模块循环依赖；分类和堆叠规则来自Node现有源码/版本数据。
            from .harvesting import registry_data
            self.registry = registry_data(definition.registry_version)
            if any(n not in self.registry["items"] for n in self.known_items):
                raise ValueError("unknown item in versioned workshop")
            categories = self.registry["categories"]
            for c in self.containers:
                if c.get("category") is not None and c["category"] not in categories:
                    raise ValueError("invalid versioned container category")
                if sum(math.ceil(n / self.stack_size(name)) for name, n in c["items"].items() if n) > 27:
                    raise ValueError("versioned container exceeds declared capacity")
        self.game.trace["effects"] = {"crafted": {}, "withdrawn": {}, "deposited": {}, "drops": [],
                                      "containers_before": copy.deepcopy(self.containers)}

    @property
    def world(self):
        return self.game.world

    @property
    def effects(self):
        return self.game.trace["effects"]

    def counts(self):
        return inventory(self.world)

    def material_facts(self):
        return {"recipes": [r.model_dump() for r in self.recipes.values()],
                "containers": [{"id": c["container_id"], "position": copy.deepcopy(c["position"]),
                                "items": copy.deepcopy(c["items"])}
                               for c in self.containers if c["registered"] and not self.container_error(c)],
                "table": any(b.get("name") == "crafting_table" and b.get("visible", True)
                             and distance(self.world["player"]["position"], b["position"]) <= 16
                             for b in self.world.get("nearbyBlocks", []))}

    def slots(self, counts):
        return sum(math.ceil(n / self.stack_size(name)) for name, n in counts.items())

    def stack_size(self, name):
        if self.registry:
            return self.registry["items"][name]["stackSize"]
        return self.definition.stack_sizes.get(name, 1)

    def category(self, container):
        remembered = next((c for c in self.game.scenario.context.get("registeredContainers", [])
                           if c.get("container_id") == container["container_id"]), {})
        return container.get("category") or remembered.get("category")

    def sync_stock_aliases(self):
        # 兼容旧评测字段；仅更新场景已声明的投影，权威状态仍为各箱库存。
        for key in self.world:
            if key.startswith("warehouse_"):
                name = key[len("warehouse_"):]
                self.world[key] = sum(c["items"].get(name, 0) for c in self.containers)

    def change_inventory(self, delta):
        counts = self.counts()
        for name, amount in delta.items():
            counts[name] = counts.get(name, 0) + amount
            if counts[name] < 0:
                raise ValueError("negative simulated stock")
        self.world["inventory"] = [{"name": n, "count": count, "slot": i + 9}
                                   for i, (n, count) in enumerate(counts.items()) if count]

    def ready(self):
        return (self.world.get("availability", {}).get("player") == "available"
                and self.world.get("availability", {}).get("inventory") == "available"
                and self.world.get("player", {}).get("alive") is not False)

    def container_at(self, point):
        return next((c for c in self.containers if c["position"] == point), None)

    def container_error(self, container, *, reach=True):
        if not container["loaded"] or container["dimension"] != self.world["player"]["dimension"]:
            return "CHUNK_UNAVAILABLE"
        if not container["visible"]:
            return "NO_LINE_OF_SIGHT"
        own = self.world["player"]["position"]
        eye = {**own, "y": own["y"] + 1.5}
        center = {k: container["position"][k] + .5 for k in own}
        if distance(eye, center) > (4.5 if reach else 16):
            return "OUT_OF_RANGE"
        return None

    def identity(self, container):
        return {"containerId": container["container_id"], "position": copy.deepcopy(container["position"]),
                "positions": [copy.deepcopy(container["position"])], "blockName": container["block_name"],
                "dimension": container["dimension"], "pairingComplete": True}

    def inspect_container(self, container):
        error = self.container_error(container)
        if error:
            return failure(error)
        items = []
        for name, amount in container["items"].items():
            while amount > 0:
                part = min(amount, self.stack_size(name))
                items.append({"name": name, "count": part, "slot": len(items)})
                amount -= part
        layout = self.sorted_layouts.get(container["container_id"])
        if layout and layout["stock"] == container["items"]:
            items = copy.deepcopy(layout["items"])
        classified = None
        if self.registry:
            items = [{**item, **self.registry["classifications"][item["name"]]} for item in items]
            slots = {c: sum(item["category"] == c for item in items) for c in self.registry["categories"]}
            category, maximum = max(slots.items(), key=lambda item: item[1])
            classified = {"rulesVersion": 1, "categories": self.registry["categories"], "slotCounts": slots,
                          "occupiedSlots": len(items), "dominantRatio": maximum/len(items) if items else 0,
                          "inferredCategory": "unclassified" if not items else category if maximum*2 > len(items) else "mixed"}
        return success(**self.identity(container), type="container", capacity=27, emptySlots=27-len(items),
                       observedAt=self.world.get("timestamp", 1), inventoryObserved=True, items=items,
                       classification=classified or {"inferredCategory": "mixed" if items else "unclassified",
                                       "occupiedSlots": len(items), "slotCounts": {"mixed": len(items)}})

    def withdraw(self, requests, *, container=None, partial=True, radius=16, maximum=16):
        taken, missing = {}, []
        targets = [container] if container is not None else [c for c in self.containers if c["registered"]][:maximum]
        if container is None and not targets:
            return failure("CONTAINER_MEMORY_EMPTY")
        for request in requests:
            name, count = request["item_name"], request["count"]
            usable = [c for c in targets if not self.container_error(c)
                      and distance(self.world["player"]["position"], c["position"]) <= radius]
            available = sum(c["items"].get(name, 0) for c in usable)
            if not partial and available < count:
                return failure("INSUFFICIENT_ITEMS")
            amount = min(count, available)
            # 第一版只模拟普通堆叠物资的背包；不突破36槽，不自动丢弃。
            stack = self.stack_size(name)
            capacity = (36 - self.slots(self.counts())) * stack
            existing = self.counts().get(name, 0)
            capacity += (stack - existing % stack) % stack
            if not partial and capacity < count:
                return failure("NO_SPACE")
            amount = min(amount, max(0, capacity))
            if amount:
                remaining = amount
                for candidate in usable:
                    part = min(candidate["items"].get(name, 0), remaining)
                    candidate["items"][name] = candidate["items"].get(name, 0) - part
                    remaining -= part
                self.change_inventory({name: amount})
                self.effects["withdrawn"][name] = self.effects["withdrawn"].get(name, 0) + amount
                self.sync_stock_aliases()
                taken[name] = amount
            if amount < count:
                missing.append({"name": name, "missing": count - amount})
        return (failure("ITEMS_INSUFFICIENT", {"taken": taken, "missing_items": missing}) if missing
                else success(taken=taken, inventory_current=True))

    def deposit(self, requests, *, container=None, partial=True, radius=16, maximum=8, max_transfers=64):
        if not self.registry:
            return None
        if any(self.counts().get(r["item_name"], 0) < r["count"] for r in requests):
            return failure("INSUFFICIENT_ITEMS")
        targets = ([container] if container is not None else
                   sorted((c for c in self.containers if c["registered"]),
                          key=lambda c: distance(self.world["player"]["position"], c["position"]))[:maximum])
        if not targets:
            return failure("CONTAINER_MEMORY_EMPTY")
        transfers, evidence, summaries = [], [], []
        for request in requests:
            name, count = request["item_name"], request["count"]
            category = self.registry["classifications"][name]["category"]
            candidates = [c for c in targets if not self.container_error(c)
                          and distance(self.world["player"]["position"], c["position"]) <= radius
                          and (container is not None or self.category(c) == category)]
            remaining = count
            for candidate in candidates:
                if remaining == 0 or len(transfers) >= max_transfers:
                    break
                stock, stack = candidate["items"], self.stack_size(name)
                used = sum(math.ceil(n / self.stack_size(item)) for item, n in stock.items() if n)
                free = (27-used)*stack + (stack-stock.get(name, 0) % stack) % stack
                amount = min(remaining, max(0, free))
                if not partial and amount < count:
                    return failure("NO_SPACE")
                if not amount:
                    continue
                before = stock.get(name, 0)
                stock[name] = before + amount
                self.change_inventory({name: -amount})
                self.effects["deposited"][name] = self.effects["deposited"].get(name, 0) + amount
                self.sync_stock_aliases()
                transfers.append({"direction": "deposit", "container_id": candidate["container_id"], "item_name": name, "count": amount})
                evidence.append({"container_id": candidate["container_id"], "item_name": name,
                                 "before": before, "after": before+amount, "count": amount, "verified": True})
                remaining -= amount
            summaries.append({"item_name": name, "requested": count, "deposited": count-remaining, "remaining": remaining})
            if remaining:
                return failure("DEPOSIT_INCOMPLETE", {"requests": summaries, "transfers": transfers, "evidence": evidence})
        return success(requests=summaries, transfers=transfers, evidence=evidence, stage="verified")

    def recipe(self, recipe, count):
        operations = math.ceil(count / recipe.output_count)
        counts = self.counts()
        ingredients = [{"name": n, "count": amount * operations, "available": counts.get(n, 0),
                        "missing": max(0, amount * operations-counts.get(n, 0))}
                       for n, amount in recipe.ingredients.items()]
        output_count = operations * recipe.output_count
        return {"requiresTable": recipe.requires_table, "operations": operations,
                "output": {"name": recipe.item_name, "count": output_count}, "ingredients": ingredients,
                "delta": [{"name": i["name"], "count": -i["count"]} for i in ingredients]
                         + [{"name": recipe.item_name, "count": output_count}]}

    def craft(self, recipe, args):
        before = self.counts()
        withdrawn_before = self.effects["withdrawn"].copy()
        planned = self.recipe(recipe, args.get("count", 1))
        missing = [i for i in planned["ingredients"] if i["missing"]]
        if missing:
            self.withdraw([{"item_name": i["name"], "count": i["missing"]} for i in missing])
            missing = [i for i in self.recipe(recipe, args.get("count", 1))["ingredients"] if i["missing"]]
        if missing:
            return failure("MATERIALS_MISSING", {"awaiting_player": True, "missing_items": missing,
                "supplied_items": {n: count-before.get(n, 0) for n, count in self.counts().items() if count > before.get(n, 0)}})
        tables = [b for b in self.world.get("nearbyBlocks", []) if b.get("name") == "crafting_table"]
        target = args.get("table_position")
        if target is not None:
            tables = [b for b in tables if b["position"] == target]
        tables = [b for b in tables if b.get("visible", True)
                  and distance(self.world["player"]["position"], b["position"]) <= args.get("search_radius", 16)]
        if recipe.requires_table and not tables:
            if target is not None:
                return failure("WORKBENCH_NOT_FOUND")
            if not self.counts().get("crafting_table", 0):
                self.withdraw([{"item_name": "crafting_table", "count": 1}])
            if not self.counts().get("crafting_table", 0):
                return failure("WORKBENCH_NOT_FOUND", {"awaiting_player": True,
                    "missing_items": [{"name": "crafting_table", "missing": 1}]})
            # 这些位置由场景声明为空、有支撑且不碰撞；不猜测任意世界方块。
            occupied = [b["position"] for b in self.world.get("nearbyBlocks", [])]
            point = next((p.model_dump() for p in self.definition.placement_positions
                          if p.model_dump() not in occupied), None)
            if point is None:
                return failure("FACILITY_PLACEMENT_UNAVAILABLE")
            self.change_inventory({"crafting_table": -1})
            tables = [{"name": "crafting_table", "position": point, "visible": True}]
            self.world["nearbyBlocks"].extend(tables)
        delta = {i["name"]: -i["count"] for i in planned["ingredients"]}
        delta[recipe.item_name] = delta.get(recipe.item_name, 0) + planned["output"]["count"]
        if self.slots({n: self.counts().get(n, 0) + delta.get(n, 0) for n in self.counts() | delta}) > 36:
            return failure("NO_SPACE")
        self.change_inventory(delta)
        self.effects["crafted"][recipe.item_name] = self.effects["crafted"].get(recipe.item_name, 0) + planned["output"]["count"]
        supplied = {n: count-withdrawn_before.get(n, 0) for n, count in self.effects["withdrawn"].items()}
        return success(item_name=recipe.item_name, actual_increase=planned["output"]["count"],
                       table_position=tables[0]["position"] if recipe.requires_table else None,
                       supplied_items={n: amount for n, amount in supplied.items() if amount > 0})

    def drop(self, args):
        name, count, recipient = args["item_name"], args["count"], args.get("recipient")
        if args.get("if_full_for") or args.get("pickup_entity_id") is not None:
            return None  # 此场景未模拟拾取满包恢复，不提供无条件成功。
        if self.counts().get(name, 0) < count:
            return failure("INSUFFICIENT_ITEMS")
        if recipient:
            entity = next((e for e in self.world.get("nearbyEntities", [])
                           if e.get("type") == "player" and e.get("username", e.get("name", "")).lower() == recipient.lower()
                           and e.get("valid", e.get("isValid", False)) is True), None)
            if entity is None:
                return failure("PLAYER_NOT_FOUND")
            if distance(self.world["player"]["position"], entity["position"]) > 4.5:
                return failure("OUT_OF_RANGE")
        self.change_inventory({name: -count})
        event = {"item": name, "count": count, "recipient": recipient, "deliveryConfirmed": False}
        self.effects["drops"].append(event)
        return success(item=name, dropped=count, recipient=recipient, deliveryConfirmed=False)

    def sort_container(self, container, args):
        error = self.container_error(container)
        if error:
            return failure(error)
        if args.get("expected_container_id", container["container_id"]) != container["container_id"]:
            return failure("CONTAINER_CHANGED")
        if not self.registry:
            return None
        before = self.inspect_container(container)["data"]["items"]
        slots = [{"variant": {"name": i["name"], "stackSize": self.stack_size(i["name"])}, "count": i["count"]}
                 for i in before] + [None] * (27 - len(before))
        plan = sort_plan(json.dumps(slots, sort_keys=True))
        if plan["clicks"] > args.get("max_clicks", 512):
            return failure("SORT_LIMIT")
        after = [{"slot": slot, "name": i["variant"]["name"], "count": i["count"]}
                 for slot, i in enumerate(plan["slots"]) if i]
        self.sorted_layouts[container["container_id"]] = {"stock": copy.deepcopy(container["items"]), "items": after}
        observation = self.inspect_container(container)["data"]
        return success(containerId=container["container_id"], verified=True,
            verification={k: True for k in ("itemsConserved", "inventoryUnchanged", "cursorEmpty", "grouped", "consolidated", "layoutConfirmed")},
            clicks=plan["clicks"], moves=sum(o["kind"] == "move" for o in plan["operations"]),
            merges=sum(o["kind"] == "merge" for o in plan["operations"]),
            freedSlots=len(before)-len(after), before=before, after=after, container=observation)

    def registration_record(self, container, observation=None):
        # 与正式登记结果一样只保存观察摘要，不能把历史记录当作实时库存。
        known = next((c for c in self.game.scenario.context.get("registeredContainers", [])
                      if c.get("container_id") == container["container_id"]), {})
        category = container.get("category") or known.get("category", "mixed")
        occupied = len([n for n in container["items"].values() if n > 0]) if observation else None
        return {"container_id": container["container_id"], "block_name": container["block_name"],
                "position": copy.deepcopy(container["position"]), "positions": [copy.deepcopy(container["position"])],
                "category": category, "purpose_category": category, "assigned_category": None,
                "state": "observed", "inventory_current": False,
                **({"capacity": 27, "occupied_slots": occupied, "last_observed": self.world.get("timestamp", 1)}
                   if observation else {})}

    def register_containers(self, args):
        maximum = args.get("max_containers", 8)
        if args.get("action", "scan") == "list":
            known = [self.registration_record(c) for c in self.containers if c["registered"]
                     and c["dimension"] == self.world["player"]["dimension"]]
            return success(action="list", records=known[:maximum], observed=[], errors=[],
                           truncated=len(known) > maximum, inventory_current=False, coverage_complete=False)
        targets = [c for c in self.containers if c["loaded"]
                   and c["dimension"] == self.world["player"]["dimension"]
                   and distance(c["position"], self.world["player"]["position"]) <= args.get("search_radius", 16)
                   and (args.get("position") is None or args["position"] == c["position"])]
        if not targets:
            return failure("CONTAINER_NOT_FOUND")
        observed, errors = [], []
        for container in targets[:maximum]:
            inspection = self.inspect_container(container)
            if not inspection["success"]:
                errors.append({"container_id": container["container_id"], "code": inspection["error"]["code"]})
                continue
            container["registered"] = True
            observed.append(self.registration_record(container, inspection["data"]))
        data = dict(action="scan", observed=observed, records=[], errors=errors,
                    truncated=len(targets) > maximum, inventory_current=False, coverage_complete=False)
        return failure("CONTAINER_REGISTRATION_PARTIAL", data) if errors else success(**data)

    def find_workbench(self, args):
        # 仅覆盖本加工夹具中不移动的工作台搜索；探索/接近仍明确留为未建模。
        if (args.get("target_kind") != "block" or args.get("target") != "crafting_table"
                or args.get("explore", False) or args.get("approach", False)
                or args.get("search_radius", 16) > 16):
            return None
        origin = self.world["player"]["position"]
        dimension = self.world["player"]["dimension"]
        radius, maximum = args.get("search_radius", 16), args.get("max_results", 4)
        matches = [{"name": "crafting_table", "id": None, "position": copy.deepcopy(b["position"]),
                    "distance": distance(origin, b["position"])}
                   for b in self.world.get("nearbyBlocks", [])
                   if b.get("name") == "crafting_table" and b.get("loaded", True)
                   and b.get("dimension", dimension) == dimension and distance(origin, b["position"]) <= radius]
        matches.sort(key=lambda b: b["distance"])
        selected = matches[0] if matches else None
        data = {"stage": "verifying" if selected else "not_found", "target_kind": "block",
                "query": "crafting_table", "target_name": "crafting_table", "found": bool(selected),
                "selected": selected, "results": matches[:maximum], "origin": copy.deepcopy(origin),
                "dimension": dimension, "approach_requested": False, "approached": False,
                "observation": {"confirmed": True, "target_name": "crafting_table", "target": selected} if selected else None,
                "results_truncated": len(matches) > maximum, "search_radius": radius, "scan_radius": radius,
                "scans": [{"position": copy.deepcopy(origin), "radius": radius, "matches": min(len(matches), 16),
                           "truncated": len(matches) > 16}],
                "waypoints": [], "attempts": [], "planned_travel": 0.0, "coverage_complete": False}
        return success(**data) if selected else failure("TARGET_NOT_FOUND", data)

    def handle(self, target, args):
        if not self.ready():
            return failure("BOT_NOT_READY")
        if target == "skill:explore_and_find":
            return self.find_workbench(args)
        if target == "tool:classify_container_item" and self.registry:
            name = args["item_name"]
            if name not in self.registry["items"]:
                return failure("UNKNOWN_ITEM")
            return success(item_name=name, **self.registry["classifications"][name])
        if target == "skill:deposit_items" and args.get("mode") == "inventory" and self.registry:
            if any(r["item_name"] not in self.known_items for r in args["items"]):
                return None
            return self.deposit(args["items"], radius=args.get("search_radius", 16),
                                maximum=args.get("max_containers", 8), max_transfers=args.get("max_transfers", 64))
        if (target == "skill:deposit_items" and args.get("mode") == "container"
                and args.get("source_selection") == "new" and self.registry):
            return self.deposit_from_new(args)
        if target == "tool:inspect_recipe" and args.get("item_name") in self.recipes:
            return success(item=args["item_name"], recipes=[self.recipe(self.recipes[args["item_name"]], args.get("count", 1))], truncated=False)
        if target == "skill:craft_item" and args.get("item_name") in self.recipes:
            return self.craft(self.recipes[args["item_name"]], args)
        if target == "skill:withdraw_items" and all(i["item_name"] in self.known_items for i in args["items"]):
            return self.withdraw(args["items"], radius=args.get("search_radius", 16), maximum=args.get("max_containers", 16))
        if target == "tool:drop_item" and args.get("item_name") in self.known_items:
            return self.drop(args)
        if target == "tool:inspect_block":
            block = next((b for b in self.world.get("nearbyBlocks", []) if b["position"] == args["position"]), None)
            if block:
                return success(**copy.deepcopy(block))
        if target == "skill:register_containers" and args.get("action", "scan") in {"list", "scan"}:
            return self.register_containers(args)
        if target in {"tool:open_container", "tool:inspect_block", "tool:transfer_item", "tool:sort_container"}:
            container = self.container_at(args.get("position"))
            if container is None:
                return None
            error = self.container_error(container, reach=target != "tool:inspect_block")
            if error:
                return failure(error)
            if target == "tool:open_container":
                return self.inspect_container(container)
            if target == "tool:sort_container":
                return self.sort_container(container, args)
            if target == "tool:inspect_block":
                return success(name=container["block_name"], position=container["position"], visible=True)
            if args.get("expected_container_id", container["container_id"]) != container["container_id"]:
                return failure("CONTAINER_CHANGED")
            if args["item_name"] not in self.known_items:
                return None
            if args.get("retain_count") is not None:
                return failure("INVALID_ARGUMENT")
            before = self.counts().get(args["item_name"], 0)
            if args["direction"] == "deposit":
                result = self.deposit([{"item_name": args["item_name"], "count": args["count"]}],
                                      container=container, partial=args.get("allow_partial", False))
                if result is None:
                    return None
                delta = before - self.counts().get(args["item_name"], 0)
                if delta and args.get("allow_partial"):
                    result = success()
                if result["success"]:
                    result["data"].update(inventoryDelta=-delta, containerDelta=delta, item=args["item_name"])
                return result
            result = self.withdraw([{"item_name": args["item_name"], "count": args["count"]}],
                                   container=container, partial=args.get("allow_partial", False))
            amount = self.counts().get(args["item_name"], 0) - before
            if amount and args.get("allow_partial"):
                result = success()
            if result["success"]:
                result["data"].update(inventoryDelta=amount, containerDelta=-amount, item=args["item_name"])
            else:
                result["data"] = None
            return result
        if target == "tool:inspect_containers":
            queried = self.container_at(args["position"]) if args.get("position") else None
            if queried and not queried["loaded"]:
                return failure("CHUNK_UNAVAILABLE")
            if args.get("position") and distance(args["position"], self.world["player"]["position"]) > 16:
                return failure("OUT_OF_RANGE")
            containers = []
            for container in self.containers:
                if not container["loaded"] or container["dimension"] != self.world["player"]["dimension"]:
                    continue
                if args.get("position") is not None and container["position"] != args["position"]:
                    continue
                if distance(container["position"], self.world["player"]["position"]) <= args.get("radius", 16):
                    containers.append(self.identity(container))
            maximum = args.get("max_results", 8)
            return success(containers=containers[:maximum], truncated=len(containers) > maximum,
                           coverageComplete=False, inventoryObserved=False, exists=bool(containers))
        return None


    def deposit_from_new(self, args):
        """按容器记忆差集选择唯一新源，再复用共享出库/入库状态机。"""
        if not any(c["registered"] and c["dimension"] == self.world["player"]["dimension"]
                   for c in self.containers):
            return failure("CONTAINER_MEMORY_EMPTY")
        radius = args.get("search_radius", 16)
        maximum = args.get("max_containers", 16)
        scan = [c for c in self.containers if c["loaded"]
                and c["dimension"] == self.world["player"]["dimension"]
                and distance(c["position"], self.world["player"]["position"]) <= radius]
        if len(scan) > maximum:
            return failure("SOURCE_SCAN_INCOMPLETE")
        known = [c for c in self.game.scenario.context.get("registeredContainers", [])
                 if c.get("state", "observed") in {"observed", "replaced"}]
        known_ids = {c["container_id"] for c in known}
        known_points = {tuple(c["position"][k] for k in ("x", "y", "z")) for c in known}
        candidates = [c for c in scan if c["container_id"] not in known_ids
                      and tuple(c["position"][k] for k in ("x", "y", "z")) not in known_points]
        if len(candidates) != 1:
            return failure("SOURCE_CONTAINER_AMBIGUOUS" if candidates else "NEW_SOURCE_NOT_FOUND",
                           {"candidates": [self.identity(c) for c in candidates], "requiresClarification": True})
        source = candidates[0]
        error = self.container_error(source)
        if error:
            return failure("CONTAINER_UNREACHABLE" if error == "OUT_OF_RANGE" else error)
        requests = args.get("items") or [{"item_name": name, "count": amount}
                                          for name, amount in source["items"].items() if amount > 0]
        if not requests:
            return failure("NO_NEW_ITEMS")
        before = {r["item_name"]: self.counts().get(r["item_name"], 0) for r in requests}
        for request in requests:
            result = self.withdraw([request], container=source, partial=False, radius=radius)
            if not result["success"]:
                return result
        acquired = [{"item_name": r["item_name"], "count": self.counts().get(r["item_name"], 0)-before[r["item_name"]]}
                    for r in requests]
        result = self.deposit(acquired, radius=radius, maximum=args.get("max_containers", 8),
                              max_transfers=args.get("max_transfers", 64))
        if not result["success"]:
            return result
        result["data"].update(source_id=source["container_id"], source_selection={
            "method": "new", "basis": "container_memory", "known_count": len(known),
            "candidates": [self.identity(source)], "excluded": [], "coverage_complete": True,
            "requires_clarification": False, "selected_id": source["container_id"]})
        self.sync_stock_aliases()
        return result
