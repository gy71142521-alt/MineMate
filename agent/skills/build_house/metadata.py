from typing import Literal

from pydantic import Field

from ..models import SkillParameters

NAME = "build_house"
DESCRIPTION = "修建双层墙、平屋顶、北侧两格高门洞的小屋。5×5需55块，紧凑的3×3需23块同种材料。使用背包内材料，最多清理10格短草、蕨或单层积雪，不拆建筑。"
PRECONDITIONS = ("bot_ready", "inventory_available", "empty_flat_site", "enough_material")
SUCCESS_CRITERIA = ("structure_complete", "materials_consumed", "same_dimension")
REQUIRED_TOOLS = ("resolve_resource", "inspect_house_site", "goto_position", "get_movement_task", "mine_block",
                  "build_house_batch", "inspect_scout_route")


class HouseParameters(SkillParameters):
    size: Literal[3, 5] = Field(default=5, description="边长。普通5，简易小屋可选3。")
    explore: bool = Field(default=False, description="允许外出选址时每次搜索20格，没有平地最多换两处再找。")
    block_name: str | None = Field(default=None, min_length=1, max_length=64,
                                   pattern=r"^[^\x00-\x1f\x7f]+$",
                                   description="玩家指定的材料；不限材质时省略，按背包可用数量选择。")
