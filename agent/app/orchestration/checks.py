"""Per-turn guards derived only from observations, never a second game controller."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from ..execution.manager import ExecutionError, inventory_counts
from ..execution.models import InventoryCheck
from .models import Goal, PlanDecision

Point = tuple[int, int, int]


def point(args: dict) -> Point | None:
    if not isinstance(args, dict):
        return None
    pos = args.get("position", args)
    if isinstance(pos, dict) and all(type(pos.get(k)) in (int, float) and math.isfinite(pos[k]) for k in "xyz"):
        return (math.floor(pos["x"]), math.floor(pos["y"]), math.floor(pos["z"]))
    return None


@dataclass
class Access:
    blocked: set[Point] = field(default_factory=set)
    misses: dict[Point, int] = field(default_factory=dict)
    navigation: list[Point] = field(default_factory=list)
    drops: set[int] = field(default_factory=set)
    hidden: set[Point] = field(default_factory=set)
    inspected: dict[Point, str] = field(default_factory=dict)
    failed_items: set[str] = field(default_factory=set)
    abandoned_skills: set[str] = field(default_factory=set)

    def reject(self, name: str, args: dict) -> str | None:
        if self.blocked and name in {"jump_place", "terrain_step"}:
            return "已经遇到不可达区域，不能改用逐格开路或跳搭修路。"
        if name == "collect_item" and (args.get("entity_id") in self.drops or
                ("entity_id" not in args and args.get("item_name") in self.failed_items)):
            return "该掉落物此前未能安全拾取，请检查背包或选择其它可达实体。"
        target = point(args)
        if not target:
            return None
        if name == "mine_block" and target in self.hidden:
            return "目标被遮挡。先找安全站位并复查视线，或换暴露目标。"
        if name in {"mine_block", "goto_position", "clear_path", "place_block", "jump_place",
                    "terrain_step", "find_interaction_positions"}:
            radius = 3 if name in {"goto_position", "place_block", "clear_path", "find_interaction_positions"} else 0
            if any(math.dist(target, p) <= radius for p in self.blocked):
                return "本轮已排除这个目标或局部站位。换暴露目标或结束，不要在原地挖填。"
        return None

    def observe_skill(self, fingerprint: str, result: dict) -> None:
        """Keep the same reachability boundary when switching between tools and skills."""
        data = result.get("data") or {}
        blocked = len(self.blocked)
        for entry in data.get("steps") or []:
            if entry.get("result") and entry.get("arguments") is not None:
                self.observe(entry["tool"], entry["arguments"], entry["result"])
        self.inspected.clear()
        code = (result.get("error") or {}).get("code")
        if not result.get("success") and (len(self.blocked) > blocked or
                code in {"ITEM_UNREACHABLE", "ITEM_STILL_ON_GROUND"}):
            self.abandoned_skills.add(fingerprint)

    def observe(self, name: str, args: dict, result: dict) -> None:
        error, data = result.get("error") or {}, result.get("data") or {}
        code = error.get("code")
        target = point(args)
        if name == "collect_item" and (code in {"ITEM_UNREACHABLE", "ITEM_STILL_ON_GROUND"}
                                       or data.get("status") == "uncertain"):
            entity = (error.get("details") or {}).get("entityId", data.get("entityId", args.get("entity_id")))
            if type(entity) is int:
                self.drops.add(entity)
            self.failed_items.add(args.get("item_name", ""))
        if name == "get_movement_task":
            target = point((data.get("movement") or {}).get("target") or {})
        if not target:
            return
        if name == "find_interaction_positions" and data.get("candidates") == []:
            self.blocked.add(target)
        if name == "inspect_block" and result.get("success"):
            self.inspected.pop(target, None)
            if data.get("visible") is False or data.get("diggable") is False:
                self.hidden.add(target)
            elif data.get("visible") is True and data.get("diggable") is True:
                self.hidden.discard(target)
                self.inspected[target] = data.get("name", "")
        if code == "NO_LINE_OF_SIGHT":
            self.misses[target] = self.misses.get(target, 0) + 1
            if self.misses[target] >= 2:
                self.blocked.add(target)
        if name in ("goto_position", "get_movement_task") and (
                code in {"NAVIGATION_FAILED", "TARGET_OCCUPIED", "MOVEMENT_REJECTED"}
                or data.get("status") == "failed"):
            self.navigation.append(target)
            if sum(math.dist(p, target) <= 3 for p in self.navigation) >= 2:
                self.blocked.update(p for p in self.navigation if math.dist(p, target) <= 3)


def inventory_matches(checks: list[InventoryCheck], initial: dict, final: dict) -> bool:
    for snapshot in (initial, final):
        if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("inventory"), list)
                or not isinstance(snapshot.get("availability"), dict)
                or (snapshot.get("truncated") or {}).get("inventory")):
            raise ExecutionError("INVENTORY_UNAVAILABLE")
    before, after = inventory_counts(initial), inventory_counts(final)
    return all(after.get(c.item, 0) - (before.get(c.item, 0) if c.mode == "increase" else 0)
               >= c.count for c in checks)


def record_step(plan: PlanDecision, result: dict) -> None:
    """Only advance a matching checkpoint on verified Skill evidence."""
    data = result.get("data") or {}
    verification = data.get("verification") or {}
    if not result.get("success") or data.get("status") != "completed" or verification.get("verified") is not True:
        return
    item = (data.get("data") or {}).get("item_name")
    completed = {step.step_id for step in plan.steps if step.status == "done"}
    for step in plan.steps:
        if not step.skill or step.skill != data.get("skill") or step.status == "done":
            continue
        if any(dependency not in completed for dependency in step.depends_on):
            continue
        if step.verify_inventory:
            if item and item != step.verify_inventory.item:
                continue
            try:
                if not inventory_matches([step.verify_inventory], verification.get("before"), verification.get("after")):
                    continue
            except ExecutionError:
                continue
        elif item and plan.outcome.required_skill == step.skill and plan.outcome.verify_inventory:
            if all(check.item != item for check in plan.outcome.verify_inventory):
                continue
        step.status = "done"
        break


# 兼容旧 Planner 或不可用时的保守兜底。这里只判断是否需要动作凭证，
# 不解析物品、数量或改写调用参数。
_ACTION = re.compile(r"合成|制作|做[一0-9个把]|去做|造[一0-9个把]|[盖建搭].{0,10}(?:房|小屋|火柴盒)|采集|收集|砍|挖|入库|出库|拿取|取出|丢给|丢出|丢弃|放置|拾取|捡起|熔炼|烧炼|前往|跟随|跳一|攻击|"
                     r"\b(craft|mine|gather|smelt|collect|make|drop|withdraw|deposit|place|attack|jump|follow)\b", re.I)


@dataclass
class Evidence:
    initial: dict = field(default_factory=dict)
    goal: Goal = field(default_factory=Goal)
    actions: set[str] = field(default_factory=set)
    historical_actions: set[str] = field(default_factory=set)
    verified_skills: set[str] = field(default_factory=set)
    verified_crafts: set[str] = field(default_factory=set)
    last_failure: bool = False
    last_failure_tool: str | None = None
    idle: int = 0
    observed: bool = False
    loading: bool = False
    removal_only: bool = False
    tree_ground_unverified: bool = False
    inferred: InventoryCheck | None = None

    def partial_summary(self, rejected: str) -> str:
        # 只解释分项核验，不把失败的 Skill 加入 actions 或撤销待检查记录。
        built = self.goal.required_skill == "build_house" and "build_house" in self.verified_skills
        return ("小屋已建好并检查过。" if built else "还没确认完成。") + rejected

    def restore_completed_actions(self, ledger: list[dict]) -> set[str]:
        """Restore historical work, never current Skill or inventory verification.

        Intermediate materials may already have been consumed by later steps.
        Only deterministic, successful Skill receipts from this goal count;
        reconciled effects of a failed Skill remain a failure history.
        """
        restored = set()
        for entry in ledger:
            if (entry.get("kind") != "skill" or entry.get("status") != "completed"
                    or entry.get("name") not in {"gather_resource", "craft_item", "mine_vein", "chop_tree"}
                    or any(entry.get(key) is True for key in ("history_retired", "work_retired"))):
                continue
            evidence = entry.get("evidence") or {}
            if not isinstance(evidence, dict):
                continue
            verification = evidence.get("verification") or {}
            if not isinstance(verification, dict):
                continue
            if (evidence.get("success") is not True or evidence.get("status") != "completed"
                    or evidence.get("error_code") or evidence.get("requires_inspection")
                    or evidence.get("skill_completed") is False or verification.get("verified") is not True):
                continue
            restored.add(entry["name"])
        self.historical_actions.update(restored)
        return restored

    def needs_action(self, message: str) -> bool:
        return (self.goal.kind in {"action", "inventory"} or self.goal.kind != "query" and self.goal.required_skill is not None
                or self.goal.kind == "auto" and bool(_ACTION.search(message)) and
                not re.search(r"怎么|如何|教程|方法|配方|how (to|do)", message, re.I))

    def collection_required(self, message: str) -> bool:
        """区分单独要求的采集动作和建房缺料时才允许的补采。"""
        text = re.sub(r"(?:不要|不用|无需|不许|禁止|不能|别)(?:再|去|自己|自行|自动|擅自)*(?:采集|收集|捡起|拾取)", "", message)
        if self.goal.required_skill == "build_house":
            text = re.sub(r"(?:缺(?:材料|料|木材|木头)|不够|不足|短缺)(?:的话|时)?[，,\s]*"
                          r"(?:再|就|才|自己|自行|去|出去|帮我)*(?:采集|收集|捡起|拾取)", "", text)
        return bool(re.search(r"采集|收集|捡起|拾取|\b(gather|collect)\b", text, re.I))

    def missing_building_harvest(self, message: str, plan: PlanDecision | None) -> bool:
        # 只处理计划中排在建造之前、玩家明确要求的采集。不能从库存猜测原料来源，
        # 也不能把建造以后的独立采集任务提前。续做仅使用同一任务已核验的动作。
        if (self.goal.required_skill != "build_house" or not plan or not self.collection_required(message)
                or {"chop_tree", "gather_resource", "collect_item", "mine_vein"} & (self.actions | self.historical_actions)):
            return False
        harvest = False
        for step in plan.steps:
            if step.skill == "build_house":
                return harvest
            if step.skill in {"chop_tree", "gather_resource", "mine_vein"}:
                harvest = True
        return False

    def observe(self, name: str, result: dict, mutates: bool) -> None:
        data = result.get("data") or {}
        error_code = (result.get("error") or {}).get("code")
        details = data.get("data") or {}
        completed_negative_search = (name == "execute_skill" and self.goal.kind == "query"
            and result.get("success") is False and data.get("status") == "failed"
            and data.get("skill") == "explore_and_find" and error_code == "TARGET_NOT_FOUND"
            and details.get("found") is False and details.get("approach_requested") is False)
        if completed_negative_search:
            self.observed = True
            self.last_failure = False
            self.last_failure_tool = None
            self.idle = 0
            return
        complete = result.get("success") is True and data.get("status", "completed") == "completed"
        if name == "excavate_region_batch":
            reached = data.get("entryReached") if data.get("phase") == "enter" else data.get("done")
            complete = complete and not data.get("error") and reached is True
        self.idle += 1
        if name == "execute_skill":
            complete = complete and (data.get("verification") or {}).get("verified") is True
            if data.get("skill") == "chop_tree" and error_code == "GOAL_NOT_VERIFIED":
                checks = (data.get("verification") or {}).get("checks") or []
                passed = {c.get("criterion"): c.get("passed") for c in checks if isinstance(c, dict)}
                self.tree_ground_unverified = (passed.get("returned_to_ground") is False and all(
                    passed.get(key) is True for key in ("trunk_cleared", "logs_collected", "scaffolds_recovered", "same_dimension")))
            if complete:
                skill = data.get("skill")
                if skill == "chop_tree":
                    self.tree_ground_unverified = False
                self.verified_skills.add(skill)
                name = skill
                self.loading |= skill == "smelt_item"
                details = data.get("data") or {}
                if skill == "craft_item" and isinstance(details.get("item_name"), str):
                    self.verified_crafts.add(details["item_name"])
                mutates = skill != "explore_and_find" or bool(details.get("approached"))
                if (self.goal.required_skill == "build_house" and skill in {"gather_resource", "mine_vein"}
                        and details.get("collected") == 0):
                    mutates = False  # 背包原本已达标，没有实际采材。
                if skill in {"craft_item", "gather_resource"} and self.goal.kind == "auto" and not self.goal.verify_inventory:
                    count = details.get("requested_increase" if skill == "craft_item" else "requested_total")
                    if details.get("item_name") and type(count) is int:
                        try:
                            self.inferred = InventoryCheck(item=details["item_name"], count=count,
                                mode="increase" if skill == "craft_item" else "at_least")
                        except ValueError:
                            self.inferred = None
        if not complete:
            self.last_failure = True
            self.last_failure_tool = name
            return
        self.observed = True
        if name == "mine_block":
            self.removal_only = data.get("pickupVerified") is False
        elif name in {"collect_item", "gather_resource", "mine_vein", "chop_tree"}:
            self.removal_only = False
        if self.goal.kind == "query":
            self.idle = 0
            self.last_failure = False
        if name in {"open_container", "open_furnace", "open_workbench"}:
            return
        if mutates or name == "get_movement_task":
            self.actions.add(name)
            if name in {"place_block", "drop_item", "deposit_items", "build_house"}:
                self.inferred = None  # A planned handoff can consume previously crafted items.
            if not self.goal.verify_inventory or name not in {"set_sprint", "set_sneak", "goto_position",
                    "get_movement_task", "stop_movement", "jump", "follow_player", "explore_and_find"}:
                self.idle = 0
            self.last_failure = False

    def check(self, message: str, final: dict) -> str | None:
        # History can explain consumed intermediates only when this turn has
        # an independent final-goal criterion. Legacy auto goals without one
        # must not complete merely from past work and an unrelated new action.
        final_criterion = (self.goal.verify_inventory or self.inferred
                           or self.goal.required_skill in self.verified_skills)
        actions = self.actions | (self.historical_actions if final_criterion else set())
        optional_transfer_failure = (self.goal.kind == "action"
            and self.goal.required_skill in {"withdraw_items", "deposit_items"}
            and self.goal.required_skill in self.verified_skills
            and self.last_failure_tool in {"sort_container", "drop_item"})
        if self.last_failure and not optional_transfer_failure:
            return "上一次操作没有确认成功。"
        if self.goal.required_skill and self.goal.required_skill not in self.verified_skills:
            return "目标技能没有通过核验。"
        if self.goal.kind == "query" and not self.observed and not self.initial:
            return "没有可用的现场信息。"
        if self.needs_action(message) and not actions and not self.goal.verify_inventory:
            return "没有已确认的操作结果。"
        if self.needs_action(message) and self.collection_required(message):
            if not actions.intersection({"collect_item", "gather_resource", "chop_tree", "mine_vein", "withdraw_items", "furnace_take_output"}) and not self.goal.verify_inventory:
                if self.goal.required_skill == "build_house" and self.tree_ground_unverified:
                    return "原木也捡到了，但砍树后没能核实树根处的站位和地面。"
                return "没有确认材料入包。"
        if self.needs_action(message) and re.search(r"合成|制作|做[一0-9个把]|\b(craft|make)\b", message, re.I):
            if "craft_item" not in actions:
                return "没有确认合成结果。"
        if not isinstance(final, dict) or not isinstance(self.initial, dict):
            return "无法读取现场状态。"
        dimension = (final.get("player") or {}).get("dimension")
        if self.goal.dimension and dimension != self.goal.dimension:
            return "目标维度尚未确认。"
        checks = self.goal.verify_inventory or ([self.inferred] if self.inferred else [])
        if checks:
            if not dimension or (not self.goal.dimension and dimension != (self.initial.get("player") or {}).get("dimension")):
                return "无法确认前后维度。"
            try:
                if not inventory_matches(checks, self.initial, final):
                    return "背包数量或新增量还没有达到要求。"
            except ExecutionError:
                return "无法核实背包数量。"
        return None
