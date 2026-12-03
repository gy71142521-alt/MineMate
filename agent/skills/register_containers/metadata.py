from typing import Literal

from pydantic import Field, model_validator

from ..models import SkillParameters

NAME = "register_containers"
DESCRIPTION = "登记附近已加载箱子/陷阱箱/木桶并按非空槽位分类，保存结构化用途记忆；scan重新开箱观察，list仅查看历史，assign对指定坐标设置用途（或auto恢复自动）。双箱去重；不搬运、不重排、不丢弃物品。世界标识由Agent配置，不能猜箱子实时库存。"
PRECONDITIONS = ("bot_ready", "dimension_available", "bounded_loaded_containers")
SUCCESS_CRITERIA = ("observations_recorded", "inventory_unchanged", "same_dimension")
REQUIRED_TOOLS = ("inspect_containers", "open_container", "inspect_block", "find_interaction_positions", "goto_position", "get_movement_task")


class ContainerPosition(SkillParameters):
    x: int = Field(ge=-29999984, le=29999984)
    y: int = Field(ge=-2048, le=2047)
    z: int = Field(ge=-29999984, le=29999984)


class RegisterParameters(SkillParameters):
    action: Literal["scan", "list", "assign"] = "scan"
    search_radius: int = Field(default=16, ge=1, le=16)
    max_containers: int = Field(default=8, ge=1, le=16)
    position: ContainerPosition | None = Field(default=None, description="指定箱子整数坐标；assign必填，scan可省略搜索附近。")
    category: str | None = Field(default=None, max_length=32, pattern=r"^[a-z_]+$", description="assign必填：minerals矿物、equipment装备、tools工具、brewing炼药、enchanting附魔书、food食物、biomass生物质、misc杂项、blocks方块；auto清除手动用途。类别以Node开箱结果校验。")

    @model_validator(mode="after")
    def valid_action(self):
        if self.action == "assign":
            if self.position is None or self.category is None:
                raise ValueError("assign requires position and category")
        elif self.category is not None or self.action == "list" and self.position is not None:
            raise ValueError("invalid parameters for action")
        return self
