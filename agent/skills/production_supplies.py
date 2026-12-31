"""加工前置物资：复用出库 Skill 的程序和当前租约，不另启任务。"""

import math

from app.execution.manager import ExecutionError, inventory_counts

from .explore_and_find import player
from .withdraw_items import WithdrawItems, WithdrawParameters


class ProductionSupplies:
    def __init__(self, runtime, store, world_id, radius, data, progress):
        self.runtime, self.store, self.world_id = runtime, store, world_id
        self.radius, self.data, self.progress = radius, data, progress
        self.serial = 0
        data["supply_checks"] = []
        data["supplied_items"] = {}

    async def ensure(self, requirements: list[dict]) -> list[dict]:
        """requirements 是需要持有的总数，只出库缺额；不足不采集、不丢物。"""
        before = await self.runtime.snapshot()
        counts = inventory_counts(before)
        totals = {}
        for item in requirements:
            name, amount = item["name"], item["count"]
            if not isinstance(name, str) or type(amount) is not int or not 0 <= amount <= 4096:
                raise ExecutionError("INVALID_RECIPE_RESULT")
            totals[name] = totals.get(name, 0) + amount
        missing = [{"name": name, "count": amount, "missing": amount - counts.get(name, 0)}
                   for name, amount in totals.items() if amount > counts.get(name, 0)]
        if not missing:
            return []
        if len(missing) > 8:
            raise ExecutionError("SUPPLY_REQUEST_LIMIT")
        _, dimension = player(before)
        entry = {"requested": missing, "source": "inventory", "error": None, "transfers": []}
        self.data["supply_checks"].append(entry)
        if len(self.data["supply_checks"]) > 4:
            self.data["supply_checks"] = self.data["supply_checks"][-4:]
            self.data["supply_checks_truncated"] = True
        self.progress("checking_supplies")
        if self.store is not None and self.store.list(self.world_id, dimension):
            self.serial += 1
            proxy = _SupplyRuntime(self, f"supply_{self.serial}")
            entry["source"] = "registered_containers"
            args = WithdrawParameters(items=[{"item_name": i["name"], "count": i["missing"]} for i in missing],
                                      search_radius=self.radius)
            try:
                # 直接复用程序而非 SkillManager.submit，保留同一任务的锁、预算和取消。
                skill = WithdrawItems(self.store, self.world_id)
                result = await skill.execute(proxy, args)
                after = await self.runtime.snapshot()
                if not all(check.passed for check in skill.verify(args, result, before, after).checks):
                    raise ExecutionError("SUPPLY_NOT_VERIFIED", uncertain=True)
            except ExecutionError as error:
                entry["error"] = error.code
                # 确认的部分出库可保留；超时/未知/断线等不得继续后续副作用。
                if error.uncertain or error.code not in {"ITEMS_INSUFFICIENT", "CONTAINER_MEMORY_EMPTY"}:
                    raise
        # 仓库导航可能移动了 Bot；后续快照仍必须处于原来的维度。
        after = await self.runtime.snapshot()
        if player(after)[1] != dimension:
            raise ExecutionError("DIMENSION_CHANGED")
        current = inventory_counts(after)
        for name in totals:
            obtained = max(0, current.get(name, 0) - counts.get(name, 0))
            if obtained:
                self.data["supplied_items"][name] = self.data["supplied_items"].get(name, 0) + obtained
        remaining = [{"name": name, "count": amount, "available": current.get(name, 0),
                      "missing": amount - current.get(name, 0)}
                     for name, amount in totals.items() if amount > current.get(name, 0)]
        entry["remaining"] = remaining
        self.progress("supplies_checked")
        return remaining

    async def place_facility(self, name, call):
        """有限空位检查，复用注册的放置工具，不覆盖地形或实体。"""
        own, _ = player(await self.runtime.snapshot())
        foot = {a: math.floor(own[a]) for a in ("x", "y", "z")}
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1), (2, 0), (-2, 0), (0, 2), (0, -2)):
            target = {**foot, "x": foot["x"] + dx, "z": foot["z"] + dz}
            args = {"block_name": name, "position": target, "keep_exit": True,
                    "reference_position": {**target, "y": target["y"] - 1}, "face": "up"}
            try:
                await call("inspect_placement", args)
            except ExecutionError as error:
                if error.uncertain or error.code not in {"OCCUPIED", "INVALID_REFERENCE", "INTERACTIVE_REFERENCE", "LAST_EXIT",
                                                        "ENTITY_COLLISION", "OUT_OF_RANGE", "CHUNK_UNAVAILABLE"}:
                    raise
                continue
            await call("place_block", args)
            return target
        raise ExecutionError("FACILITY_PLACEMENT_UNAVAILABLE")


class _SupplyRuntime:
    def __init__(self, owner, prefix):
        self.owner, self.prefix = owner, prefix

    async def call(self, name, arguments, *, operation_id, wait_seconds=90):
        return await self.owner.runtime.call(name, arguments,
            operation_id=f"{self.prefix}_{operation_id}", wait_seconds=wait_seconds)

    async def snapshot(self):
        return await self.owner.runtime.snapshot()

    def report_progress(self, data):
        entry = self.owner.data["supply_checks"][-1]
        entry["transfers"] = data.get("transfers", [])[-8:]
        entry["containers_checked"] = data.get("containers_checked", 0)
        entry["errors"] = data.get("errors", [])[-4:]
        self.owner.progress("withdrawing_supplies")
