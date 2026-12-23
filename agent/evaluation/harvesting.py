"""有界采集场景：共享方块/背包状态，只模拟Skill边界，不模拟物理或真正执行Skill。"""

import copy
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import subprocess

from .assertions import inventory
from .workshop import distance, failure, success


@lru_cache(maxsize=4)
def registry_data(version):
    # 不手写镐子等级或掉落表，读取项目实际安装的同版本minecraft-data。
    source = """
const d = require('minecraft-data')(process.argv[1]);
if (!d) throw new Error('unsupported fixture version');
const {classifyItem, CATEGORIES} = require('./src/tools/interaction/classification');
const dropId = v => Number.isInteger(v) ? v : Number.isInteger(v?.drop) ? v.drop : v?.drop?.id;
const items = Object.fromEntries(d.itemsArray.map(i => [i.name, {stackSize:i.stackSize}]));
const blocks = Object.fromEntries(d.blocksArray.map(b => [b.name, {
  drops:(b.drops ?? []).map(v => d.items[dropId(v)]?.name).filter(Boolean),
  tools:Object.keys(b.harvestTools ?? {}).map(id => d.items[id]?.name).filter(Boolean)
}]));
const classifications = Object.fromEntries(Object.keys(items).map(name => [name, classifyItem(d, name)]));
process.stdout.write(JSON.stringify({items, blocks, classifications, categories:CATEGORIES}));
"""
    result = subprocess.run(["node", "-e", source, version],
                            cwd=Path(__file__).resolve().parents[2] / "minecraft-bot",
                            capture_output=True, check=True, timeout=20)
    return json.loads(result.stdout)


def registry_fingerprint(versions):
    data = {v: registry_data(v) for v in sorted(set(versions))}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class HarvestSimulation:
    def __init__(self, game, definition):
        self.game, self.definition = game, definition
        self.registry = registry_data(definition.version)
        block = self.registry["blocks"].get(definition.block_name)
        if not block or definition.item_name not in block["drops"]:
            raise ValueError("fixture item is not a registered block drop")
        if definition.kind == "tree" and not definition.block_name.endswith("_log"):
            raise ValueError("tree fixture needs log blocks")
        if definition.kind == "ore" and not definition.block_name.endswith("_ore"):
            raise ValueError("ore fixture needs ore blocks")
        if len(game.world.get("nearbyBlocks", [])) > 128:
            raise ValueError("harvest fixture exceeds bounded block list")
        positions = [tuple(b["position"][a] for a in ("x", "y", "z")) for b in game.world.get("nearbyBlocks", [])]
        if len(set(positions)) != len(positions) or any(any(type(n) is not int for n in p) for p in positions):
            raise ValueError("harvest fixture requires unique integer block positions")
        self.game.trace.setdefault("effects", {}).update(harvested={}, removed_blocks=[])
        self.initial_blocker = self.blocker()

    @property
    def world(self):
        return self.game.world

    def ready(self):
        return (self.world.get("availability", {}).get("player") == "available"
                and self.world.get("availability", {}).get("inventory") == "available"
                and self.world.get("availability", {}).get("nearbyBlocks") == "available"
                and self.world.get("player", {}).get("alive") is not False)

    def blocks(self, name=None, radius=16):
        origin, dimension = self.world["player"]["position"], self.world["player"]["dimension"]
        return sorted([b for b in self.world.get("nearbyBlocks", [])
                       if b.get("loaded", True) and b.get("dimension", dimension) == dimension
                       and (name is None or b["name"] == name) and distance(origin, b["position"]) <= radius],
                      key=lambda b: (distance(origin, b["position"]), tuple(b["position"].values())))

    def has_tool(self, name=None):
        counts = inventory(self.world)
        allowed = self.registry["blocks"][self.definition.block_name]["tools"]
        if name:
            return counts.get(name, 0) > 0 and (not allowed or name in allowed)
        return not allowed or any(counts.get(n, 0) > 0 for n in allowed)

    def blocker(self):
        if not self.has_tool():
            return "TOOL_MISSING"
        if not self.blocks(self.definition.block_name):
            return "TARGET_NOT_FOUND"
        return None

    def facts(self):
        return {"kind": self.definition.kind, "block_name": self.definition.block_name,
                "item_name": self.definition.item_name, "initial_blocker": self.initial_blocker,
                "remaining_blocks": len(self.blocks(self.definition.block_name)),
                "blocker": self.blocker()}

    def resolve(self, query, kind):
        if query in self.registry["items" if kind == "item" else "blocks"]:
            return query
        candidates = [c["name"] for c in self.game.scenario.resources.get(query, []) if c.get("kind") == kind]
        return candidates[0] if len(candidates) == 1 else None

    def find(self, name, radius, maximum):
        if name not in self.registry["blocks"]:
            return failure("UNKNOWN_BLOCK")
        found = [{"name": b["name"], "position": copy.deepcopy(b["position"]),
                  "distance": distance(self.world["player"]["position"], b["position"]),
                  "visible": b.get("visible", True), "diggable": True} for b in self.blocks(name, radius)]
        return success(blocks=found[:maximum], truncated=len(found) > maximum)

    def search(self, args):
        if args["target_kind"] != "block" or args.get("explore") or args.get("approach"):
            return None
        # 与真实Skill一致，未移动时单次扫描上限16格，不声称覆盖整个请求半径。
        name = self.resolve(args["target"], "block")
        if name is None:
            return failure("TARGET_UNKNOWN")
        radius, maximum = min(args.get("search_radius", 16), 16), args.get("max_results", 4)
        scanned = self.find(name, radius, maximum)["data"]
        found = scanned["blocks"]
        selected = found[0] if found else None
        data = {"target_kind": "block", "target_name": name, "found": bool(found), "selected": selected,
                "results": found, "origin": copy.deepcopy(self.world["player"]["position"]),
                "dimension": self.world["player"]["dimension"], "search_radius": args.get("search_radius", 16),
                "scan_radius": radius, "approach_requested": False, "approached": False,
                "results_truncated": scanned["truncated"], "coverage_complete": False, "waypoints": []}
        return success(**data) if found else failure("TARGET_NOT_FOUND", data)

    def inspect_tree(self, args):
        if self.definition.kind != "tree":
            return None
        name = args.get("block_name", self.definition.block_name)
        trunk = self.blocks(name, args.get("radius", 16))
        root = args.get("root_position") or (trunk[0]["position"] if trunk else None)
        if args.get("height") is not None:
            if not root or not args.get("block_name") or "max_height" in args:
                return failure("INVALID_ARGUMENT")
            if distance(self.world["player"]["position"], root) > 40:
                return failure("OUT_OF_RANGE")
            remaining = [b for b in trunk if b["position"]["x"] == root["x"] and b["position"]["z"] == root["z"]
                         and root["y"] <= b["position"]["y"] < root["y"] + args["height"]]
            return success(root=root, height=args["height"], blockName=name, remaining=copy.deepcopy(remaining),
                           remainingLogs=len(remaining), complete=True)
        if not trunk or root != trunk[0]["position"]:
            return failure("TREE_NOT_FOUND")
        if len(trunk) > args.get("max_height", 32):
            return failure("TREE_HEIGHT_LIMIT")
        if any(b["position"] != {**root, "y": root["y"] + i} for i, b in enumerate(trunk)):
            return failure("UNSUPPORTED_TREE_SHAPE")
        ground = next((b for b in self.blocks() if b["position"] == {**root, "y": root["y"] - 1}), None)
        leaves = any(b["name"].endswith("_leaves") for b in self.blocks())
        if not ground or ground["name"] != "grass_block" or not leaves:
            return failure("TREE_NOT_CONFIRMED")
        return success(root=copy.deepcopy(root), blockName=name, itemName=self.definition.item_name,
                       height=len(trunk), trunk=copy.deepcopy(trunk), bounds={"min": root, "max": trunk[-1]["position"]},
                       ground=copy.deepcopy(ground), hasLeaves=True, shape="single_column", complete=True)

    def harvest(self, target, args):
        kind, name = self.definition.kind, self.definition.block_name
        expected = "skill:chop_tree" if kind == "tree" else "skill:mine_vein"
        if target not in {expected, "skill:gather_resource"}:
            return None
        if args.get("strategy", "region") != "region" or args.get("entry_position"):
            return None  # 此夹具不假装支持真实通道或显式入口的物理导航。
        item = self.definition.item_name
        if target != "skill:chop_tree":
            requested = self.resolve(args["resource"], "item")
            if requested is None:
                return failure("TARGET_UNKNOWN")
            if requested != item or args.get("block_name", name) != name:
                return failure("MINING_SOURCE_MISMATCH")
        whole = target == "skill:chop_tree" or args.get("mode") == "whole_vein"
        before = inventory(self.world).get(item, 0)
        needed = None if whole else max(0, args["count"] - before)
        if needed == 0:
            return success(item_name=item, initial_count=before, current_count=before, collected=0, mined=[])
        if args.get("tool_name") and inventory(self.world).get(args["tool_name"], 0) == 0:
            return failure("TOOL_MISSING")
        if not self.has_tool(args.get("tool_name")):
            if args.get("tool_name"):
                return failure("WRONG_TOOL")
            return failure("TOOL_MISSING", {"item_name": item, "required_tools": self.registry["blocks"][name]["tools"]})
        candidates = self.blocks(name, min(args.get("search_radius", 16), 16))
        seed = args.get("seed_position") or args.get("root_position")
        if seed and not any(b["position"] == seed for b in candidates):
            return failure("TARGET_NOT_FOUND")
        if not candidates:
            return failure("TREE_NOT_FOUND" if kind == "tree" else "TARGET_NOT_FOUND")
        if kind == "tree":
            inspected = self.inspect_tree({"max_height": args.get("max_height", 32), "root_position": seed} if seed else
                                          {"max_height": args.get("max_height", 32)})
            if not inspected["success"]:
                return inspected
            if args.get("block_name", name) != name:
                return failure("NOT_TREE_LOG")
        else:
            # 场景仅声明一片连通且无遮挡的矿；不能把分离矿块拼成同一矿脉。
            connected, pending = [], [next(b for b in candidates if not seed or b["position"] == seed)]
            while pending:
                current = pending.pop()
                if current in connected:
                    continue
                connected.append(current)
                pending += [b for b in candidates if b not in connected and
                            sum(abs(b["position"][a] - current["position"][a]) for a in ("x", "y", "z")) == 1]
            candidates = connected
            bounds = {a: (min(b["position"][a] for b in candidates), max(b["position"][a] for b in candidates)) for a in ("x", "y", "z")}
            volume = math.prod(high-low+1 for low, high in bounds.values())
            origin = candidates[0]["position"]
            if volume > args.get("max_volume", 64) or any(max(abs(low-origin[a]), abs(high-origin[a])) > args.get("vein_radius", 8) for a, (low, high) in bounds.items()):
                return failure("REGION_DISCOVERY_INCOMPLETE")
            if volume != len(candidates) or any(not b.get("visible", True) for b in candidates):
                return None  # 不模拟缺乏声明的填充石、遮挡和清障路线。
        maximum = args.get("max_blocks", 16) if kind == "ore" else 32
        amount = len(candidates) if whole else needed
        if amount > maximum:
            return failure("TARGET_BLOCK_LIMIT")
        if amount > len(candidates):
            return failure("VEIN_INSUFFICIENT")
        picked = candidates[:amount]
        counts = inventory(self.world)
        counts[item] = before + amount
        slots = sum(math.ceil(n / self.registry["items"][key]["stackSize"]) for key, n in counts.items())
        if slots > 36:
            return failure("INVENTORY_FULL")
        removed = [copy.deepcopy(b) for b in picked]
        self.world["nearbyBlocks"] = [b for b in self.world["nearbyBlocks"] if b not in picked]
        self.world["inventory"] = [{"name": n, "count": c, "slot": i + 9} for i, (n, c) in enumerate(counts.items()) if c]
        effects = self.game.trace["effects"]
        effects["harvested"][item] = effects["harvested"].get(item, 0) + amount
        effects["removed_blocks"].extend(removed)
        return success(item_name=item, initial_count=before, current_count=before+amount, collected=amount,
                       mode=args.get("mode"), mined=removed, drops_verified=True, cleanup_verified=True,
                       scaffolds=[], completion_scope="identified_region" if whole else "inventory_target")

    def handle(self, target, args):
        supported = {"skill:mine_vein", "skill:chop_tree", "skill:gather_resource", "skill:explore_and_find",
                     "tool:inspect_mining_sources", "tool:find_block", "tool:inspect_tree", "tool:inspect_block", "tool:inspect_vein"}
        if target not in supported:
            return None
        if not self.ready():
            return failure("BOT_NOT_READY")
        if target == "tool:inspect_mining_sources":
            item = args["item_name"]
            if item not in self.registry["items"]:
                return failure("UNKNOWN_ITEM")
            name = args.get("block_name")
            if name and name not in self.registry["blocks"]:
                return failure("UNKNOWN_BLOCK")
            sources = [{"name": n} for n, b in self.registry["blocks"].items() if item in b["drops"] and (name is None or n == name)]
            sources.sort(key=lambda b: b["name"])
            maximum = args.get("max_results", 16)
            return success(item=item, sources=sources[:maximum], available=True, truncated=len(sources) > maximum,
                           source="runtime_registry", lootRulesVerified=False)
        if target == "tool:find_block":
            return self.find(args["block_name"], args.get("radius", 5), args.get("max_results", 8))
        if target == "tool:inspect_tree":
            return self.inspect_tree(args)
        if target == "tool:inspect_vein":
            if self.definition.kind != "ore" or args["block_name"] != self.definition.block_name:
                return None
            if distance(self.world["player"]["position"], args["position"]) > 16:
                return failure("OUT_OF_RANGE")
            found = [{"name": b["name"], "position": copy.deepcopy(b["position"]), "visible": b.get("visible", True)}
                     for b in self.blocks(args["block_name"])
                     if sum(abs(b["position"][a] - args["position"][a]) for a in ("x", "y", "z")) <= 1]
            return success(blocks=found, scanned=7, source="exposed_neighbors")
        if target == "tool:inspect_block":
            block = next((b for b in self.blocks() if b["position"] == args["position"]), None)
            if block is None and any(b["position"] == args["position"] for b in self.game.trace["effects"]["removed_blocks"]):
                return success(name="air", position=copy.deepcopy(args["position"]), diggable=False, visible=True,
                               distance=distance(self.world["player"]["position"], args["position"]))
            return success(**copy.deepcopy(block), diggable=True) if block else failure("CHUNK_UNAVAILABLE")
        if target == "skill:explore_and_find":
            return self.search(args)
        return self.harvest(target, args)
