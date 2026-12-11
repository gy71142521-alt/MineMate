"""容器 Skill 共用的有界导航与窗口前检查。"""

import math
import logging

from app.execution.manager import ExecutionError

from .explore_and_find import distance, player, position

logger = logging.getLogger("minemate.skills")


class ContainerSorter:
    """同一箱连续存取只整理一次；离箱前结算，不在取消/未知结果后补发。"""

    def __init__(self, navigator, data: dict, progress):
        self.navigator, self.data, self.progress = navigator, data, progress
        self.current = None
        self.dirty = False
        data["sorting"] = {"attempts": 0, "completed": 0, "failed": 0, "results": []}

    async def visit(self, ident: str, target: dict) -> None:
        if self.current and self.current[0] != ident:
            await self.flush()
        self.current = (ident, target.copy())

    def changed(self) -> None:
        self.dirty = True

    async def flush(self) -> None:
        if not self.dirty:
            return
        ident, target = self.current
        self.dirty = False  # 每次访问最多尝试一次，明确失败也不重发。
        summary = self.data["sorting"]
        entry = {"container_id": ident, "status": "unconfirmed"}
        summary["attempts"] += 1
        summary["results"] = [*summary["results"], entry][-32:]
        # 先保存未确认标记；未知结果会封闭执行上下文，真实错误留在工具账本。
        self.progress("sorting")
        try:
            result = await self.navigator.call("sort_container", {
                "position": target, "expected_container_id": ident,
            })
            checks = result.get("verification")
            if (result.get("status") != "completed" or result.get("verified") is not True
                    or result.get("containerId") != ident
                    or not isinstance(checks, dict)
                    or any(checks.get(k) is not True for k in (
                        "itemsConserved", "inventoryUnchanged", "cursorEmpty", "grouped",
                        "consolidated", "layoutConfirmed"))):
                raise ExecutionError("SORT_NOT_VERIFIED", uncertain=True)
        except ExecutionError as error:
            if error.uncertain or error.code in {
                "CALL_LIMIT", "CANCELLED", "EXECUTION_CLOSED", "BOT_NOT_READY", "DIMENSION_CHANGED",
                "STALE_TASK", "STALE_INSTANCE", "UNCONFIRMED_RESULT", "WAIT_TIMEOUT", "TASK_TIMEOUT",
            }:
                raise
            summary["failed"] += 1
            entry.update(status="failed", code=error.code)
            logger.warning("[Containers] 整理失败 container=%s code=%s；已确认搬运保留，未重试", ident, error.code)
        else:
            summary["completed"] += 1
            entry.update(status="completed", freed_slots=result.get("freedSlots", 0))
            logger.info("[Containers] 整理完成 container=%s freed_slots=%s", ident, entry["freed_slots"])
        self.progress("sorted")


class ContainerNavigator:
    def __init__(self, runtime, origin: dict, search_radius: int, prefix: str):
        self.runtime = runtime
        self.origin = origin
        self.search_radius = search_radius
        self.prefix = prefix
        self.serial = 0

    async def call(self, name: str, arguments: dict, wait_seconds: float = 60) -> dict:
        self.serial += 1
        result = await self.runtime.call(name, arguments,
                                         operation_id=f"{self.prefix}_{self.serial}",
                                         wait_seconds=wait_seconds)
        return result["data"]

    async def current(self) -> tuple[dict, str]:
        own, dimension = player(await self.runtime.snapshot())
        return own, dimension

    async def ready(self, target: dict) -> bool:
        own, _ = await self.current()
        if distance({**own, "y": own["y"] + 1.5},
                    {axis: target[axis] + 0.5 for axis in ("x", "y", "z")}) > 4.5:
            return False
        inspected = await self.call("inspect_block", {"position": target})
        return inspected.get("name") in {"chest", "trapped_chest", "barrel"} and inspected.get("visible") is True

    async def approach(self, target: dict) -> bool:
        if await self.ready(target):
            return True
        own, _ = await self.current()
        if distance(own, target) > 16:
            await self.call("goto_position", {**{a: math.floor(self.origin[a]) for a in ("x", "y", "z")},
                                              "wait_seconds": 0, "arrival_range": 0})
        candidates = await self.call("find_interaction_positions", {
            "position": target, "radius": 3, "max_results": 6,
        })
        points = []
        for entry in candidates.get("candidates", []):
            point = position(entry.get("position"))
            if distance(point, self.origin) <= self.search_radius + 3:
                points.append(point)
        points.sort(key=lambda point: distance(self.origin, point))
        for point in points[:3]:
            goal = {axis: math.floor(point[axis]) for axis in ("x", "y", "z")}
            try:
                await self.call("goto_position", {**goal, "wait_seconds": 0, "arrival_range": 0})
                if await self.ready(target):
                    return True
            except ExecutionError as error:
                if error.uncertain or error.code not in {
                    "NAVIGATION_FAILED", "MOVEMENT_REJECTED", "STEP_FAILED", "OUT_OF_RANGE",
                }:
                    raise
        return False
