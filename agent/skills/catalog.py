from .explore_and_find import ExploreAndFind
from .gather_resource import GatherResource
from .craft_item import CraftItem
from .smelt_item import SmeltItem
from .mine_vein import MineVein
from .chop_tree import ChopTree
from .registry import SkillRegistry
from .register_containers import RegisterContainers
from app.containers import ContainerStore


def create_skill_registry(container_store: ContainerStore | None = None, *, container_world_id: str = "local-lan") -> SkillRegistry:
    registry = SkillRegistry()
    registry.register(ExploreAndFind())
    registry.register(GatherResource())
    registry.register(CraftItem())
    registry.register(SmeltItem())
    registry.register(MineVein())
    registry.register(ChopTree())
    registry.register(RegisterContainers(container_store if container_store is not None else ContainerStore(), container_world_id))
    return registry
