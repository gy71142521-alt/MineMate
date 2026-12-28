"""合成技能的运行时元数据；配方和工具参数只从 Node 获取。"""

from pydantic import Field

from ..models import SkillParameters

NAME = "craft_item"
DESCRIPTION = "按真实配方合成单个目标并核验新增产物；优先使用背包和登记仓库材料，复用附近或现有工作台。不会递归制作木板、木棍等中间物；能由现有材料制作的中间物须由Agent分别调用本Skill合成后再制作目标。缺少原始材料或工作台依赖无法满足时报告缺口等待，不自行采集。"
PRECONDITIONS = ("bot_ready", "inventory_available", "recipe_available", "materials_available", "workbench_accessible_if_required")
SUCCESS_CRITERIA = ("inventory_increase_reached", "same_dimension")
REQUIRED_TOOLS = ("resolve_resource", "inspect_recipe", "find_block", "inspect_block",
                  "find_interaction_positions", "goto_position", "get_movement_task", "craft_item",
                  "classify_container_item", "open_container", "transfer_item", "sort_container",
                  "inspect_placement", "place_block")


class TablePosition(SkillParameters):
    x: int = Field(ge=-29999984, le=29999984)
    y: int = Field(ge=-2048, le=2047)
    z: int = Field(ge=-29999984, le=29999984)


class CraftParameters(SkillParameters):
    item_name: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$")
    count: int = Field(default=1, ge=1, le=16, description="本次期望新增的产物数；多产物配方按整批取整，不扣除已有产物。")
    search_radius: int = Field(default=16, ge=1, le=16)
    table_position: TablePosition | None = None
