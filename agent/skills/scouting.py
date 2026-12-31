"""在当前 Skill 的租约与导航预算内更换搜索位置。"""
import math
from collections.abc import Callable
from typing import Protocol

from app.execution.manager import ExecutionError

MAX_WAYPOINTS = 16


class ScoutTask(Protocol):
    data: dict

    async def call(self, name: str, args: dict) -> dict: ...
    def progress(self, stage: str) -> None: ...


async def scout(task: ScoutTask, origin: dict, *, trees: bool = False, block: str | None = None,
                attempted: set[tuple] | None = None, excluded: Callable[[dict], bool] | None = None) -> None:
    visited = task.data.setdefault("waypoints", [])
    if len(visited) >= MAX_WAYPOINTS:
        raise ExecutionError("EXPLORATION_LIMIT")
    task.progress("scouting")
    args = {"origin": {a: math.floor(origin[a]) for a in "xyz"}, "trees": trees}
    if block:
        args["block_name"] = block
    for attempt in range(2):
        survey = await task.call("inspect_scout_route", args)
        observed = survey.get("observed")
        stale = observed and attempted and tuple(observed[k] for k in "xyz") in attempted
        point = survey.get("waypoint")
        if excluded and ((point and excluded(point)) or (observed and excluded(observed))):
            stale = True
        # 河岸和山脚常来回选中同一片站位。没有新线索时先找别的方向，
        # 若只有这条绕行路线，仍可走尚未尝试过的格子。已失败的方向优先避开。
        returning = point and not observed and visited and any(
            math.dist(tuple(point[k] for k in "xyz"), tuple(old[k] for k in "xyz")) <= 8
            for old in [args["origin"], *visited[:-1]])
        if point and (stale or point in visited or returning):
            alternate = await task.call("inspect_scout_route", {
                "origin": args["origin"], "avoid": args.get("avoid", point)})
            other = alternate.get("waypoint")
            if stale or point in visited or (other and other not in visited):
                point = other
        if not point or point in visited or (excluded and excluded(point)):
            raise ExecutionError("NO_SAFE_WAYPOINT")
        visited.append(point)
        task.progress("exploring")
        try:
            await task.call("goto_position", {**point, "wait_seconds": 12, "arrival_range": 0, "dry_waypoint": True,
                                             **({"canopy_descent": True} if trees else {})})
            return
        except ExecutionError as error:
            # 只在原导航明确失败后换一个方向。失败同样占用路点和调用预算。
            if (error.uncertain or error.code not in {"NAVIGATION_FAILED", "TARGET_OCCUPIED", "UNSAFE_WAYPOINT"}
                    or attempt or "blocked_waypoint" in task.data or len(visited) >= MAX_WAYPOINTS):
                raise
            args["avoid"] = point
            task.data["blocked_waypoint"] = {"position": point, "reason": error.code}
            task.progress("scouting")
