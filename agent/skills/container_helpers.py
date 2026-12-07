"""容器 Skill 共用的有界导航与窗口前检查。"""

import math

from app.execution.manager import ExecutionError

from .explore_and_find import distance, player, position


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
