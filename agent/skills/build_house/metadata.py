from pydantic import Field

from ..models import SkillParameters

NAME = "build_house"
DESCRIPTION = "在附近空地建5×5小屋，双层墙、平屋顶、北侧两格高开口。需背包内同种普通方块55个，如橡木板、圆石或泥土。只用已有材料，最多清理10株短草，不拆建筑。"
PRECONDITIONS = ("bot_ready", "inventory_available", "empty_flat_site", "enough_material")
SUCCESS_CRITERIA = ("structure_complete", "materials_consumed", "same_dimension")
REQUIRED_TOOLS = ("resolve_resource", "inspect_house_site", "goto_position", "get_movement_task", "mine_block", "build_house_batch")


class HouseParameters(SkillParameters):
    block_name: str | None = Field(default=None, min_length=1, max_length=64,
                                   pattern=r"^[^\x00-\x1f\x7f]+$",
                                   description="玩家指定的材料；不限材质时省略，按背包可用数量选择。")
