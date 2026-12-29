from .explore_and_find import ExploreAndFind
from .gather_resource import GatherResource
from .craft_item import CraftItem
from .smelt_item import SmeltItem
from .mine_vein import MineVein
from .chop_tree import ChopTree
from .build_house import BuildHouse
from .registry import SkillRegistry
from .register_containers import RegisterContainers
from .withdraw_items import WithdrawItems
from .deposit_items import DepositItems
from app.containers import ContainerStore


def create_skill_registry(container_store: ContainerStore | None = None, *, container_world_id: str = "local-lan") -> SkillRegistry:
    container_store = container_store or ContainerStore()
    registry = SkillRegistry()
    registry.register(ExploreAndFind())
    registry.register(GatherResource())
    registry.register(CraftItem(container_store, container_world_id))
    registry.register(SmeltItem(container_store, container_world_id))
    registry.register(MineVein())
    registry.register(ChopTree())
    registry.register(RegisterContainers(container_store, container_world_id))
    registry.register(WithdrawItems(container_store, container_world_id))
    registry.register(DepositItems(container_store, container_world_id))
    registry.register(BuildHouse())
    return registry
