import math

from app.execution.manager import ExecutionError, inventory_counts
from ..base import Skill
from ..explore_and_find import player
from ..models import SkillCheck, SkillVerification
from ..runtime import SkillRuntime
from . import metadata
from .metadata import HouseParameters


class BuildHouse(Skill):
    name = metadata.NAME
    description = metadata.DESCRIPTION
    parameters = HouseParameters
    preconditions = metadata.PRECONDITIONS
    success_criteria = metadata.SUCCESS_CRITERIA
    required_tools = metadata.REQUIRED_TOOLS

    async def execute(self, runtime: SkillRuntime, parameters: HouseParameters) -> dict:
        async def call(op: str, tool: str, **args: object) -> dict:
            return (await runtime.call(tool, args, operation_id=op))["data"]

        origin, dimension = player(await runtime.snapshot())
        options = {"size": parameters.size}
        if parameters.block_name:
            resolved = await call("material", "resolve_resource", query=parameters.block_name, kind="block")
            candidates = resolved.get("candidates", [])
            if resolved.get("ambiguous") is not False or not candidates or candidates[0].get("kind") != "block":
                runtime.report_progress({"stage": "clarification_required", "candidates": candidates[:8]})
                raise ExecutionError("RESOURCE_AMBIGUOUS" if candidates else "RESOURCE_UNKNOWN")
            options["block_name"] = candidates[0]["name"]

        # 只允许在开始清理和施工前换址。建造中场地改变不另起一间。
        waypoints: list[dict] = []
        for index in range(3):
            try:
                site = await call(f"site_{index}", "inspect_house_site", **options, explore=parameters.explore)
                break
            except ExecutionError as error:
                if error.code != "NO_HOUSE_SITE" or error.uncertain or not parameters.explore or index == 2:
                    raise
                route = await call(f"scout_{index}", "inspect_scout_route",
                                   origin={k: math.floor(origin[k]) for k in "xyz"})
                point = route.get("waypoint")
                if not point or point in waypoints:
                    raise
                waypoints.append(point)
                runtime.report_progress({"stage": "searching_site", "waypoints": waypoints.copy()})
                await call(f"search_{index}", "goto_position", **point, arrival_range=0, wait_seconds=8)
                own, current = player(await runtime.snapshot())
                if current != dimension or any(math.floor(own[k]) != point[k] for k in "xyz"):
                    raise ExecutionError("NOT_AT_SITE")
        name, center = site["block_name"], site["center"]
        required, batch = site["required"], site["batchSize"]
        data = {"stage": "preparing", "center": center, "block_name": name, "dimension": dimension, "size": parameters.size,
                "required": required, "available": site["available"], "placed": 0, "waypoints": waypoints}
        runtime.report_progress(data)
        if not site["valid"] or not 1 <= batch <= required <= 64:
            raise ExecutionError("NO_HOUSE_SITE")
        if not name or site["available"] < required:
            raise ExecutionError("ITEMS_INSUFFICIENT")

        def at_center(world: dict) -> bool:
            pos, current = player(world)
            return current == dimension and all(math.floor(pos[k]) == center[k] for k in "xyz")

        if not at_center(await runtime.snapshot()):
            await call("approach", "goto_position", **center, arrival_range=0, wait_seconds=5)
        if not at_center(await runtime.snapshot()):
            raise ExecutionError("NOT_AT_SITE")
        target = {"center": center, "block_name": name, "size": parameters.size}
        if site.get("grass"):
            current = await call("recheck", "inspect_house_site", **target)
            grass = current["grass"]
            if not current["valid"] or current["available"] < required or len(grass) > 10 or grass != site["grass"]:
                raise ExecutionError("SITE_CHANGED")
            data.update(stage="clearing_grass", cleared=0)
            for index, point in enumerate(grass):
                plant = point.get("plant", "short_grass")
                if plant not in {"short_grass", "fern", "snow"}:
                    raise ExecutionError("SITE_CHANGED")
                result = await call(f"grass_{index}", "mine_block", block_name=plant,
                                    position={k: point[k] for k in "xyz"},
                                    **({"clear_snow_layer": True} if plant == "snow" else {}))
                if result.get("blockRemoved") is not True:
                    raise ExecutionError("CLEAR_UNCONFIRMED", uncertain=True)
                data["cleared"] += 1
                runtime.report_progress(data)
        for start in range(0, required, batch):
            data["stage"] = "building"
            runtime.report_progress(data)
            result = await call(f"build_{start}", "build_house_batch", **target, placed=start)
            if result.get("placed") != min(start + batch, required) or result.get("required") != required:
                raise ExecutionError("BUILD_UNCONFIRMED", uncertain=True)
            data["placed"] = result["placed"]
            runtime.report_progress(data)
        data["stage"] = "verifying"
        data["inspection"] = await call("verify", "inspect_house_site", **target, placed=required)
        return data

    def verify(self, parameters: HouseParameters, data: dict, before: dict, after: dict) -> SkillVerification:
        name = data["block_name"]
        used = inventory_counts(before).get(name, 0) - inventory_counts(after).get(name, 0)
        site = data["inspection"]
        complete = (site.get("complete") is True and site.get("valid") is True
                    and site.get("size", 5) == parameters.size == data["size"]
                    and site.get("center") == data["center"] and site.get("block_name") == name
                    and site.get("required") == data["required"] == data["placed"])
        _, dimension = player(after)
        return SkillVerification(checks=[
            SkillCheck(criterion="structure_complete", passed=complete, observed=site),
            SkillCheck(criterion="materials_consumed", passed=used == data["required"], observed=used),
            SkillCheck(criterion="same_dimension", passed=player(before)[1] == dimension == data["dimension"],
                       observed=dimension),
        ])
