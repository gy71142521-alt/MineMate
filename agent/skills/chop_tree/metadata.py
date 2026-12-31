"""砍树Skill元数据；树种/掉落和方块信息以Node运行时为准。"""
from pydantic import Field
from ..models import SkillParameters

NAME = "chop_tree"
DESCRIPTION = "砍一棵单列直树干。优先从根向上砍，高处可用入包原木连续跳搭3格并回收。身处高树冠时也可从完整树干顶端往下砍。核验原土壤、返回树根和真实入包。有限清叶，拒绝分叉及2×2树干。按数量收集木材仍用gather_resource。"
PRECONDITIONS = ("bot_ready", "inventory_available", "single_column_tree", "runtime_log_source")
SUCCESS_CRITERIA = ("trunk_cleared", "logs_collected", "scaffolds_recovered", "returned_to_ground", "same_dimension")
REQUIRED_TOOLS = ("inspect_tree", "inspect_scout_route", "resolve_resource", "inspect_mining_sources", "excavate_region_batch",
                  "find_interaction_positions", "goto_position", "get_movement_task",
                  "inspect_block", "mine_block", "terrain_step", "nearby_entities", "collect_item", "clear_path")


class RootPosition(SkillParameters):
    x: int = Field(ge=-29999984, le=29999984)
    y: int = Field(ge=-2048, le=2047)
    z: int = Field(ge=-29999984, le=29999984)


class ChopTreeParameters(SkillParameters):
    explore: bool = Field(default=False, description="明确允许外出找树时开启，未发现合适树木可走最多16段，优先寻找林木或草地。固定树根不探索。")
    root_position: RootPosition | None = Field(default=None, description="可选的明确树根整数坐标；省略时自动选择附近单列直树干。")
    block_name: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$", description="可选树干原木名，例如oak_log；省略时由Node运行时选择树种。")
    tool_name: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$", description="可选背包中的斧等工具；省略时沿用Node自动选工具/可采集时空手。")
    search_radius: int = Field(default=16, ge=1, le=16)
    max_height: int = Field(default=32, ge=1, le=32)
    max_clear_blocks: int = Field(default=64, ge=0, le=64, description="通往树根、树叶和拾取的总清障预算，不含原树干和自身垫柱回收。")
    max_route_steps: int = Field(default=64, ge=1, le=128)
    max_climbs: int = Field(default=30, ge=0, le=30, description="最多跳搭次数；每轮连续3次，不足3次剩余额度则停止。只用该树种原木。")
    place_delay_ms: int = Field(default=300, ge=300, le=500)
