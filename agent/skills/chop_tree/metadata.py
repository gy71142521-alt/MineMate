"""砍树Skill元数据；树种/掉落和方块信息以Node运行时为准。"""
from pydantic import Field
from ..models import SkillParameters

NAME = "chop_tree"
DESCRIPTION = "砍一棵单列直树干：选择/指定树根，清障准确进入，向上逐块砍；够不到时用已收原木连续跳搭3格再继续，最后沿自身垫柱向下回收至原土壤并拾取核验。树叶可有限清障；分叉/2×2树干本版拒绝。按数量收集木材仍用gather_resource。"
PRECONDITIONS = ("bot_ready", "inventory_available", "single_column_tree", "runtime_log_source")
SUCCESS_CRITERIA = ("trunk_cleared", "logs_collected", "scaffolds_recovered", "returned_to_ground", "same_dimension")
REQUIRED_TOOLS = ("inspect_tree", "resolve_resource", "inspect_mining_sources", "excavate_region_batch",
                  "find_interaction_positions", "goto_position", "get_movement_task",
                  "inspect_block", "mine_block", "terrain_step", "nearby_entities", "collect_item", "clear_path")


class RootPosition(SkillParameters):
    x: int = Field(ge=-29999984, le=29999984)
    y: int = Field(ge=-2048, le=2047)
    z: int = Field(ge=-29999984, le=29999984)


class ChopTreeParameters(SkillParameters):
    root_position: RootPosition | None = Field(default=None, description="可选的明确树根整数坐标；省略时自动选择附近单列直树干。")
    block_name: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$", description="可选树干原木名，例如oak_log；省略时由Node运行时选择树种。")
    tool_name: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$", description="可选背包中的斧等工具；省略时沿用Node自动选工具/可采集时空手。")
    search_radius: int = Field(default=16, ge=1, le=16)
    max_height: int = Field(default=32, ge=1, le=32)
    max_clear_blocks: int = Field(default=64, ge=0, le=64, description="通往树根、树叶和拾取的总清障预算，不含原树干和自身垫柱回收。")
    max_route_steps: int = Field(default=64, ge=1, le=128)
    max_climbs: int = Field(default=30, ge=0, le=30, description="最多跳搭次数；每轮连续3次，不足3次剩余额度则停止。只用该树种原木。")
    place_delay_ms: int = Field(default=300, ge=300, le=500)
