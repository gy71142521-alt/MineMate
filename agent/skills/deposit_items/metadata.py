from typing import Literal
from pydantic import Field, model_validator
from ..models import SkillParameters
from ..register_containers.metadata import ContainerPosition
from ..withdraw_items.metadata import WithdrawItem

NAME = "deposit_items"
DESCRIPTION = "按仓库分类入库：receive只存等待期间新收到的物品；inventory只存明确清单；container从源箱尽量装满背包再分类入库。指定坐标用source_position；玩家说新放的箱子用source_selection=new，由Skill比较当前附近容器与已有容器记忆，唯一未记录且不占用旧位置才选中，歧义返回候选要求澄清，禁止猜坐标或先登记新箱。满箱换同类箱，实际存取后离箱最多整理一次；未分类不擅自分配，不丢弃，保留原有数量。"
PRECONDITIONS = ("bot_ready", "inventory_available", "registered_destinations")
SUCCESS_CRITERIA = ("items_deposited", "original_inventory_preserved", "container_changes_verified", "same_dimension")
REQUIRED_TOOLS = ("resolve_resource", "classify_container_item", "inspect_containers", "open_container", "transfer_item",
                  "inspect_block", "find_interaction_positions", "goto_position", "get_movement_task", "announce_item_receipt", "sort_container")


class DepositParameters(SkillParameters):
    mode: Literal["receive", "inventory", "container"] = "receive"
    items: list[WithdrawItem] = Field(default_factory=list, max_length=8,
        description="inventory必填名称数量；container省略表示搬运源箱全部物品（最多8种，每种4096）；receive省略接收全部新增，否则仅存清单授权的新增部分。")
    source_position: ContainerPosition | None = None
    source_selection: Literal["new"] | None = Field(default=None,
        description="仅container：新放的箱子用new，与任务开始时同世界同维度的容器记忆比较；与source_position二选一，不猜坐标。多个候选或扫描截断时需澄清。")
    receive_seconds: int = Field(default=10, ge=1, le=60,
        description="receive原地接收最长秒数；先启动再丢物，同一玩家说“结束/丢完了/好了”等可提前结束等待并入库；仅存新增量。")
    search_radius: int = Field(default=16, ge=1, le=16)
    max_containers: int = Field(default=8, ge=1, le=16)
    max_transfers: int = Field(default=64, ge=1, le=96)

    @model_validator(mode="after")
    def contract(self):
        sources = int(self.source_position is not None) + int(self.source_selection is not None)
        if sources != (1 if self.mode == "container" else 0):
            raise ValueError("container requires exactly one of source_position/source_selection; other modes allow neither")
        if self.mode == "inventory" and not self.items:
            raise ValueError("inventory requires explicit items")
        if len({i.item_name.strip().lower() for i in self.items}) != len(self.items):
            raise ValueError("duplicate items")
        return self
