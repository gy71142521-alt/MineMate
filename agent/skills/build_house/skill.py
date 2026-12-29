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

        _, dimension = player(await runtime.snapshot())
        options = {}
        if parameters.block_name:
            resolved = await call("material", "resolve_resource", query=parameters.block_name, kind="block")
            candidates = resolved.get("candidates", [])
            if resolved.get("ambiguous") is not False or not candidates or candidates[0].get("kind") != "block":
                runtime.report_progress({"stage": "clarification_required", "candidates": candidates[:8]})
                raise ExecutionError("RESOURCE_AMBIGUOUS" if candidates else "RESOURCE_UNKNOWN")
            options["block_name"] = candidates[0]["name"]

        site = await call("site", "inspect_house_site", **options)
        name, center = site["block_name"], site["center"]
        required, batch = site["required"], site["batchSize"]
        data = {"stage": "preparing", "center": center, "block_name": name, "dimension": dimension,
                "required": required, "available": site["available"], "placed": 0}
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
        target = {"center": center, "block_name": name}
        if site.get("grass"):
            current = await call("recheck", "inspect_house_site", **target)
            grass = current["grass"]
            if not current["valid"] or current["available"] < required or len(grass) > 10 or grass != site["grass"]:
                raise ExecutionError("SITE_CHANGED")
            data.update(stage="clearing_grass", cleared=0)
            for index, point in enumerate(grass):
                result = await call(f"grass_{index}", "mine_block", block_name="short_grass", position=point)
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
                    and site.get("center") == data["center"] and site.get("block_name") == name
                    and site.get("required") == data["required"] == data["placed"])
        _, dimension = player(after)
        return SkillVerification(checks=[
            SkillCheck(criterion="structure_complete", passed=complete, observed=site),
            SkillCheck(criterion="materials_consumed", passed=used == data["required"], observed=used),
            SkillCheck(criterion="same_dimension", passed=player(before)[1] == dimension == data["dimension"],
                       observed=dimension),
        ])
