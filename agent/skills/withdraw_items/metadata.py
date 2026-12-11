from pydantic import Field, model_validator

from ..models import SkillParameters

NAME = "withdraw_items"
DESCRIPTION = "根据容器用途记忆和实时开箱结果，从多个箱子/木桶取出一个或多个物品；按需求及实际背包容量尽量一次取足，不按16件拆分，不多拿，数量或空间不足时保留已取部分并报告。"
PRECONDITIONS = ("bot_ready", "inventory_available", "container_memory_available", "runtime_items_resolved")
SUCCESS_CRITERIA = ("requested_items_obtained", "same_dimension")
REQUIRED_TOOLS = ("resolve_resource", "classify_container_item", "inspect_block", "find_interaction_positions",
                  "goto_position", "get_movement_task", "open_container", "transfer_item", "sort_container")


class WithdrawItem(SkillParameters):
    item_name: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$",
                           description="物品名称或玩家自然语言名称；运行时会用Node registry解析。")
    count: int = Field(ge=1, le=4096, description="授权取出的总数量；按实际背包容量取，不多拿。")


class WithdrawParameters(SkillParameters):
    items: list[WithdrawItem] = Field(min_length=1, max_length=8,
                                      description="要取出的物品清单，按给定顺序串行处理。")
    search_radius: int = Field(default=16, ge=1, le=16)
    max_containers: int = Field(default=16, ge=1, le=16)

    @model_validator(mode="after")
    def unique_items(self):
        names = [item.item_name.strip().lower() for item in self.items]
        if len(set(names)) != len(names):
            raise ValueError("duplicate item request")
        return self
