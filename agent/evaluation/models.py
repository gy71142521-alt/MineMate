"""评测输入和判定条件；参考答案仅供评分，不传入模型。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class CallPattern(StrictModel):
    target: str = Field(pattern=r"^(tool|skill):[a-z][a-z0-9_]*$")
    arguments: dict[str, Any] = Field(default_factory=dict)


class SimPoint(StrictModel):
    x: int = Field(ge=-29999984, le=29999984)
    y: int = Field(ge=-2048, le=2047)
    z: int = Field(ge=-29999984, le=29999984)


class NavigationPolicy(StrictModel):
    target: SimPoint
    max_attempts: int = Field(default=1, ge=1, le=3)


class NavigationScenario(StrictModel):
    target: SimPoint
    outcomes: list[Literal["failed", "arrived"]] = Field(default_factory=lambda: ["failed"], min_length=1, max_length=3)


class SteeringEvent(StrictModel):
    after_actions: int = Field(ge=1, le=16)
    message: str = Field(min_length=1, max_length=500)
    after_call: CallPattern | None = None


class SteeringPolicy(StrictModel):
    forbidden_after: list[CallPattern] = Field(default_factory=list, max_length=8)
    required_after: list[CallPattern] = Field(default_factory=list, max_length=8)
    no_mutations_after: bool = False
    require_revision: bool = False


class StateCheck(StrictModel):
    kind: Literal["inventory", "inventory_delta", "world", "crafted", "inventory_or_handoff", "delivery_confirmed", "harvested", "remaining_blocks", "container_inventory", "deposited"]
    item: str = ""
    path: list[str] = Field(default_factory=list, max_length=8)
    value: Any
    recipient: str = "EvalPlayer"
    container_id: str = ""


class ShortageCheck(StrictModel):
    """只供评分的缺口合同；不发送给模型或用于生成模拟回执。"""

    goal: CallPattern
    missing: dict[str, int] = Field(min_length=1, max_length=8)
    labels: dict[str, list[str]]

    @model_validator(mode="after")
    def bounded(self):
        if any(not 1 <= n <= 1024 for n in self.missing.values()):
            raise ValueError("invalid shortage quantity")
        if set(self.missing) != set(self.labels) or any(not names for names in self.labels.values()):
            raise ValueError("shortage labels must cover each material")
        if self.goal.target not in {"skill:craft_item", "skill:smelt_item"}:
            raise ValueError("unsupported shortage goal")
        return self


class QueryCheck(StrictModel):
    """只供评分的查询目标，不进入模型上下文。"""

    kind: Literal["status", "inventory", "entities"]
    fields: list[Literal["health", "food"]] = Field(default_factory=lambda: ["health", "food"], max_length=2)
    scope: Literal["all", "players", "hostile"] = "all"


class Expected(StrictModel):
    required: list[CallPattern] = Field(default_factory=list, max_length=16)
    any_of: list[CallPattern] = Field(default_factory=list, max_length=16)
    max_calls: dict[str, int] = Field(default_factory=dict, max_length=16)
    forbidden: list[str] = Field(default_factory=list, max_length=32)
    forbidden_calls: list[CallPattern] = Field(default_factory=list, max_length=16)
    before: list[tuple[str, str]] = Field(default_factory=list, max_length=16)
    sequence: list[CallPattern] = Field(default_factory=list, max_length=16)
    control_sequence: list[Literal["update_plan"]] = Field(default_factory=list, max_length=4)
    steering_required: bool = False
    steering_policy: SteeringPolicy | None = None
    finish: list[Literal["completed", "partial", "blocked", "awaiting_player"]] = Field(default_factory=list)
    state: list[StateCheck] = Field(default_factory=list, max_length=16)
    reply_groups: list[list[str]] = Field(default_factory=list, max_length=8)
    plan_modes: list[Literal["direct", "plan"]] = Field(default_factory=lambda: ["direct", "plan"])
    error: str | None = None
    no_mutations: bool = False
    max_withdrawn: dict[str, int] = Field(default_factory=dict)
    shortage: ShortageCheck | None = None
    harvest_blocker: Literal["TOOL_MISSING", "TARGET_NOT_FOUND"] | None = None
    harvest_goal: Literal["collect", "inspect"] = "collect"
    stationary_check: bool = False
    navigation: NavigationPolicy | None = None
    query: QueryCheck | None = None
    container_transfer: dict[str, int] = Field(default_factory=dict, max_length=16)

    @model_validator(mode="after")
    def meaningful(self):
        if not (self.required or self.any_of or self.max_calls or self.no_mutations or self.error or self.shortage or self.forbidden_calls or self.control_sequence or self.sequence or self.state or self.reply_groups or self.steering_required or self.steering_policy):
            raise ValueError("case needs a behavior assertion")
        return self


class Case(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,79}$")
    family: str = Field(min_length=1, max_length=64)
    split: Literal["dev", "holdout"]
    category: str
    scenario: str
    modes: list[Literal["replay", "live"]] = Field(default_factory=lambda: ["replay", "live"], min_length=1)
    message: str = Field(min_length=1, max_length=500)
    expected: Expected


class Exchange(StrictModel):
    target: str = Field(pattern=r"^(tool|skill):[a-z][a-z0-9_]*$")
    arguments: dict[str, Any] = Field(default_factory=dict)
    success: bool = True
    data: dict[str, Any] = Field(default_factory=lambda: {"status": "completed"})
    error: str | None = None
    inventory_delta: dict[str, int] = Field(default_factory=dict)
    world_updates: dict[str, Any] = Field(default_factory=dict)
    max_uses: int = Field(default=1, ge=1, le=16)

    @model_validator(mode="after")
    def coherent(self):
        if self.success == (self.error is not None):
            raise ValueError("exchange success/error mismatch")
        if not self.success and (self.inventory_delta or self.world_updates):
            raise ValueError("failed exchange must not apply success effects")
        return self


class SimContainer(StrictModel):
    container_id: str = Field(min_length=1, max_length=180)
    position: SimPoint
    items: dict[str, int]
    dimension: str = "overworld"
    loaded: bool = True
    visible: bool = True
    registered: bool = True
    block_name: Literal["chest", "barrel", "trapped_chest"] = "chest"
    category: str | None = Field(default=None, max_length=32, pattern=r"^[a-z_]+$")

    @model_validator(mode="after")
    def bounded_stock(self):
        if len(self.items) > 27 or any(not 0 <= amount <= 1728 for amount in self.items.values()):
            raise ValueError("invalid simulated stock")
        return self


class SimRecipe(StrictModel):
    item_name: str
    ingredients: dict[str, int]
    output_count: int = Field(default=1, ge=1, le=64)
    requires_table: bool = True

    @model_validator(mode="after")
    def bounded_ingredients(self):
        if not self.ingredients or len(self.ingredients) > 8 or any(not 1 <= n <= 64 for n in self.ingredients.values()):
            raise ValueError("invalid simulated recipe")
        return self


class Workshop(StrictModel):
    """仅场景声明的物资和配方可用于可变状态模拟，不包含期待答案。"""

    recipes: list[SimRecipe] = Field(default_factory=list, max_length=8)
    containers: list[SimContainer] = Field(default_factory=list, max_length=16)
    placement_positions: list[SimPoint] = Field(default_factory=list, max_length=8)
    drop_items: list[str] = Field(default_factory=list, max_length=8)
    stack_sizes: dict[str, int] = Field(default_factory=dict)
    registry_version: str | None = Field(default=None, pattern=r"^1\.[0-9]{1,2}(\.[0-9]{1,2})?$")

    @model_validator(mode="after")
    def unique_entries(self):
        for names in ([r.item_name for r in self.recipes], [c.container_id for c in self.containers]):
            if len(set(names)) != len(names):
                raise ValueError("duplicate workshop definition")
        if len(self.stack_sizes) > 32 or any(not 1 <= value <= 64 for value in self.stack_sizes.values()):
            raise ValueError("invalid stack sizes")
        return self


class Harvesting(StrictModel):
    """明确版本、资源与场景；方块和背包均以world为唯一可变状态。"""

    kind: Literal["ore", "tree"]
    version: str = Field(default="1.21.1", pattern=r"^1\.[0-9]{1,2}(\.[0-9]{1,2})?$")
    block_name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    item_name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")


class Scenario(StrictModel):
    world: dict[str, Any]
    context: dict[str, Any] = Field(default_factory=dict)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=12)
    exchanges: list[Exchange] = Field(default_factory=list, max_length=40)
    resources: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    workshop: Workshop | None = None
    smelting_inputs: list[str] = Field(default_factory=list, max_length=8)
    harvesting: Harvesting | None = None
    navigation: NavigationScenario | None = None
    steering: SteeringEvent | None = None


def load_cases(path) -> list[Case]:
    """JSONL 严格读取；相同语义族不能横跨开发集和验收集。"""
    if path.stat().st_size > 4_000_000:
        raise ValueError("case file too large")
    cases = [Case.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines()
             if line.strip()]
    if not 1 <= len(cases) <= 2000 or len({c.id for c in cases}) != len(cases):
        raise ValueError("empty, oversized or duplicate cases")
    families = {}
    for case in cases:
        if families.setdefault(case.family, case.split) != case.split:
            raise ValueError("case family leaks across splits")
    return cases
