"""矿脉参数；资源掉落、工具和地形判定均取自 Node 实际工具。"""
from typing import Literal
from pydantic import Field, model_validator

from ..models import SkillParameters
from ..gather_resource.metadata import GatherParameters

NAME = "mine_vein"
DESCRIPTION = "定量自主采石、煤或粗铁请选strategy=prospect，分段探路并从短阶梯返回入口。region识别已加载矿脉包围盒，进盒后分批挖空；whole_vein最后统一拾取，quantity达到count库存总数结束。可识别埋藏种子，不修补岩石。"
PRECONDITIONS = ("bot_ready", "inventory_available", "runtime_mining_source", "runtime_ore_seed")
SUCCESS_CRITERIA = ("goal_reached", "same_dimension", "scaffolds_recovered", "mining_scope_verified")
REQUIRED_TOOLS = ("resolve_resource", "inspect_mining_sources", "find_block", "inspect_block", "inspect_vein",
                  "inspect_mining_route", "mine_route_block", "mine_vein_block", "find_interaction_positions",
                  "goto_position", "get_movement_task", "nearby_entities", "collect_item", "mine_block",
                  "inspect_excavation_region", "excavate_region_batch", "terrain_step",
                  "inspect_prospect", "inspect_scout_route")


class SeedPosition(SkillParameters):
    x: int = Field(ge=-29999984, le=29999984)
    y: int = Field(ge=-2048, le=2047)
    z: int = Field(ge=-29999984, le=29999984)


class MineVeinParameters(GatherParameters):
    search_radius: int = Field(default=16, ge=1, le=16, description="区域或邻接模式的搜索半径。prospect省略时每次勘察矿石40格、石头16格，指定时收窄到该半径。")
    mode: Literal["quantity", "whole_vein"] = Field(default="quantity", description="quantity按库存总数；whole_vein挖完本次有界识别的整脉并拾取。")
    count: int | None = Field(default=None, ge=1, le=256, description="quantity必填，背包目标总数；whole_vein省略。")
    strategy: Literal["region", "adjacent", "prospect"] = Field(default="region", description="玩家允许自行外出采矿/采石时按量优先 prospect，寻找可走回的浅层矿、阶梯开采并返回入口。region固定区域，adjacent仅暴露六邻接。")
    seed_position: SeedPosition | None = Field(default=None, description="可选，种子矿石整数坐标；region允许遮挡或埋藏，adjacent保留已暴露要求。")
    entry_position: SeedPosition | None = Field(default=None, description="region可选，盒内脚部入口坐标；默认选包围盒内距离Bot最近的一格，先清障准确进入再开挖。")
    vein_radius: int = Field(default=8, ge=1, le=8, description="region相对种子的各轴范围；adjacent为三维欧氏半径。")
    max_blocks: int = Field(default=16, ge=1, le=32, description="region最多挖掘的矿石数；adjacent最多尝试的矿石数。不含清障。")
    allow_clearing: bool = Field(default=True, description="自主采石、探矿默认允许在预算内开挖短通道。只有明确禁止清障时才关，关闭后无法挖开覆盖在石头上的泥土。")
    max_clear_blocks: int = Field(default=64, ge=0, le=64, description="整项 Skill 共用的清障预算，默认及上限64块，含区域填充、接近和拾取通道；0禁止清障。")
    max_route_steps: int = Field(default=64, ge=1, le=128, description="整项任务中通道诊断/移动/清障的轮数上限。")
    max_volume: int = Field(default=64, ge=1, le=128, description="最大识别区域体积；触及识别边界则停止，不将部分区域当整脉。")
    batch_size: int = Field(default=4, ge=1, le=8, description="每批最多挖掘数量，包含填充和通道；每批后检查拾取。")
    max_batches: int = Field(default=32, ge=1, le=64)
    max_scaffolds: int = Field(default=8, ge=0, le=16, description="任务最多新增垫块数；只回收自身记录的垫块。")
    scaffold_block: str = Field(default="cobblestone", min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_.:/-]*$")
    place_delay_ms: int = Field(default=300, ge=300, le=500)

    @model_validator(mode="after")
    def check_goal(self) -> "MineVeinParameters":
        if self.strategy == "prospect" and (self.seed_position or self.entry_position):
            raise ValueError("自主探采不能指定矿脉坐标")
        if self.strategy == "adjacent" and self.entry_position is not None:
            raise ValueError("entry_position仅用于region")
        if self.mode == "quantity" and self.count is None:
            raise ValueError("quantity需要count背包目标总数")
        if self.mode == "whole_vein" and (self.count is not None or self.strategy != "region"):
            raise ValueError("whole_vein需要region且不提供count")
        return self
