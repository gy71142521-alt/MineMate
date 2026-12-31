"""Planned task runtime: plan -> act -> observe -> replan -> explicit finish.

The runtime owns only orchestration. Minecraft operations still go through
Node's tool registry; skills and the background TaskManager are untouched.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from .. import diagnostics
from ..config import Settings
from ..execution.manager import ExecutionError, inventory_counts
from ..intent import MessageRequest, redact
from ..llm_client import LLMClient, LLMError
from ..memory.manager import MemoryManager, MemoryTurn
from ..persona import humanize_reply
from ..tool_client import ToolClient, validate
from ..tool_loop import (
    MAX_CALLS_PER_RESPONSE,
    ToolCall,
    ToolOutputError,
    display_reply,
    parse_arguments,
)
from .models import FinishArgs, PlanDecision, UpdatePlanArgs, plan_validation_errors
from .checks import Access, Evidence, inventory_matches, point, record_step
from .context import ActiveContext
from .checkpoints import capture_inventory_step, recheck_inventory_steps
from .progress import RuntimeProgress
from .lifecycle import Lifecycle, StopReason, resume_policy, stopped, unknown_effects
from .craft_confirmation import confirm_checkpoint_craft, confirm_returned_craft, craft_fingerprint
from .skill_confirmation import confirm_craft_supply
from .survival_feedback import Obstacle, inspection_request, obstacle_for, vague_stop
from .smelt_confirmation import confirm_smelt_load, settled_smelt_load
from .withdrawal_progress import (ProgressError, has_withdrawal_progress, progress_value,
                                  check_inventory as check_withdrawal_inventory,
                                  summary as withdrawal_summary, remaining_arguments, advance_progress,
                                  verify_completed_progress)
from . import deposit_progress
from . import source_haul_progress
from . import work_recovery
from .execution_ledger import (begin_operation, checkpoint_entries, reconcile_craft, settle_operation,
                               reconcile_furnace_load, reconcile_placed_block, reconcile_container_transfer,
                               summarize_for_resume,
                               unresolved, upsert)
from .planner import Planner
from .coordinate_guard import incomplete_coordinate_navigation
from .prompts import orchestrator_system, render_plan
from .tools import CONTROL_TOOL_NAMES, FINISH_TOOL, UPDATE_PLAN_TOOL, SINGLE_CONTROL_CALL_RULE, execute_skill_tool, skill_first_toolset
from skills import SkillManager, SkillRequest
from skills.runtime import SkillSubmissionRejected

logger = logging.getLogger("minemate.orchestration")
_RESUME_MESSAGE = re.compile(r"^(?:继续|继续任务|接着做|接着继续|恢复任务|恢复执行|继续刚才的任务)$")


def prospect_return_note(result: dict, plan: PlanDecision | None) -> str | None:
    """仅提示本次探采的实际回程，不代替 finish_task 对整轮目标的复核。"""
    envelope = result.get("data") or {}
    details = envelope.get("data") or {}
    verification = envelope.get("verification") or {}
    if (result.get("success") is not True or envelope.get("status") != "completed"
            or envelope.get("skill") != "mine_vein" or details.get("strategy") != "prospect"
            or details.get("returned") is not True or not details.get("last_entrance")
            or verification.get("verified") is not True):
        return None
    for check in verification.get("checks") or []:
        if not isinstance(check, dict) or check.get("criterion") != "mining_scope_verified" or check.get("passed") is not True:
            continue
        actual = check.get("observed")
        if not isinstance(actual, dict) or actual.get("returned") is not True or actual.get("feet") != details["last_entrance"]:
            continue
        note = "本次探采已核验入包和返回地面入口。无需再检查头顶、附近方块或猜更高的坐标。"
        if plan and plan.steps and all(s.status == "done" for s in plan.steps):
            return note + "原计划步骤均已完成。如果玩家没有额外要求，下一次单独调用 finish_task 汇报数量和回程。"
        return note + "继续其余目标，若已全部完成则单独调用 finish_task。"
    return None


def skill_observation(result: dict) -> dict:
    """保留逐步状态、真实错误及独立验收，避免向模型重复发送每次调用的两份世界快照。"""
    data = result.get("data") or {}
    steps = data.get("steps")
    if not steps:
        return result
    summary = []
    for step in steps:
        detail = {key: step[key] for key in ("tool", "status") if key in step}
        receipt = step.get("result") or {}
        error = receipt.get("error") or (receipt.get("data") or {}).get("error")
        if error:
            detail["error"] = error
        summary.append(detail)
    observation = {**data, "steps": summary}
    verification = data.get("verification") or {}
    if verification.get("verified") is True:
        try:
            before = inventory_counts(verification.get("before"))
            after = inventory_counts(verification.get("after"))
        except ExecutionError:
            pass  # 旧回执没有可用快照时不推断剩余量。
        else:
            observation["inventory_after"] = {name: after.get(name, 0) for name in sorted(before.keys() | after.keys())}
    return {**result, "data": observation}


@dataclass
class RuntimeState:
    player: str = ""
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    task_status: str = "running"
    lifecycle: Lifecycle = field(default_factory=Lifecycle)
    effects_unsettled: bool = False
    stop_guard: StopReason | None = None
    confirmed_craft_fingerprints: set[str] = field(default_factory=set)
    active_step_id: str | None = None
    plan_version: int = 1
    task_decision: PlanDecision | None = None
    node_context: dict | None = None
    can_inspect: bool = False
    uncertain: set[str] = field(default_factory=set)
    route_history: list[dict] = field(default_factory=list)
    evidence: Evidence = field(default_factory=Evidence)
    access: Access = field(default_factory=Access)
    pending_request: str | None = None
    pending_task: int | None = None
    steered: bool = False
    goal_text: str = ""
    skill_names: set[str] = field(default_factory=set)
    plan: PlanDecision | None = None
    tool_calls: int = 0
    llm_steps: int = 0
    text_only: int = 0
    replans: int = 0
    consecutive_errors: int = 0
    invalid_outputs: int = 0
    navigation_failures: int = 0
    navigation_nudged: bool = False
    navigation_nudge_pending: bool = False
    relocation_checked: bool = False
    error_counts: dict[tuple[str, str, str], int] = field(default_factory=dict)
    error_nudged: bool = False
    error_nudge_pending: bool = False
    tool_failures: dict[str, int] = field(default_factory=dict)
    tool_failure_nudged: set[str] = field(default_factory=set)
    tool_failure_nudge_pending: list[str] = field(default_factory=list)
    obstacle: Obstacle | None = None
    obstacle_hint_pending: bool = False
    last_text: str | None = None
    executing: bool = False
    pending: bool = False
    request_id: str | None = None
    skill_execution_id: str | None = None
    preferred_skills: dict[str, str] = field(default_factory=dict)
    bot_unavailable: bool = False
    mutating_tools: set[str] = field(default_factory=set)
    blocked_skills: dict[str, str] = field(default_factory=dict)
    verified_step_ids: set[str] = field(default_factory=set)
    step_receipts: dict[str, dict] = field(default_factory=dict)
    resume_step_checks: list[dict] = field(default_factory=list)
    operation_ledger: list[dict] = field(default_factory=list)
    dispatch_call_id: str | None = None

    @property
    def needs_inspection(self) -> bool:
        return bool(self.effects_unsettled or self.executing or self.pending or self.skill_execution_id
                    or self.uncertain or self.blocked_skills or unresolved(self.operation_ledger))


class AgentRuntime:
    def __init__(self, settings: Settings, llm: LLMClient, client: ToolClient,
                 memory: MemoryManager | None = None, planner: Planner | None = None,
                 skill_manager: SkillManager | None = None):
        self.settings, self.llm, self.client, self.memory = settings, llm, client, memory
        self.skill_manager = skill_manager
        self.planner = planner or Planner(llm, enabled=settings.task_planner_enabled)
        # Player -> generation of the currently running turn, and next-step
        # steering messages. The dict is owned by this single runtime process.
        self._active: dict[str, int | None] = {}
        self._steering: dict[str, list[tuple[str | None, str]]] = {}
        self._turns: dict[str, MemoryTurn | None] = {}
        self._inbox_locks: dict[str, asyncio.Lock] = {}
        self._progress = RuntimeProgress(api_key=settings.llm_api_key)

    def progress(self, player: str) -> dict:
        return self._progress.view(player)

    async def run(self, request: MessageRequest) -> dict:
        if not self.settings.llm_api_key or not self.settings.llm_model:
            raise LLMError(503, "LLM_NOT_CONFIGURED", "语言模型尚未配置。")
        secrets = (self.settings.llm_api_key,)
        state = RuntimeState(player=request.player, goal_text=request.message)
        memory_turn: MemoryTurn | None = None
        memory_reason = "error"
        player_key = request.player.lower()
        # This also protects direct callers of Runtime, through final cleanup.
        # _active is sealed earlier to stop steering and is not an admission lock.
        if player_key in self._inbox_locks:
            raise LLMError(429, "PLAYER_BUSY", "上一项任务仍在执行或清理，请稍后再试。")
        self._active[player_key] = request.generation
        self._inbox_locks[player_key] = asyncio.Lock()
        self._progress.begin(request.player, state)
        try:
            async with asyncio.timeout(self.settings.task_timeout):
                if self.skill_manager and callable(getattr(type(self.client), "session", None)):
                    catalog, state.node_context = await self.client.session()
                    generation = state.node_context["generation"]
                else:
                    catalog, generation = await self.client.catalog()
                state.mutating_tools = {name for name, definition in catalog.items()
                                        if definition.get("mutates", True) is True}
                if request.generation is not None and request.generation != generation:
                    raise LLMError(409, "STALE_TASK", "这条消息已被停止或新的移动任务替换。")
                self._active[player_key] = generation
                snapshot = await self.client.request("GET", "/api/world")
                state.evidence.initial = snapshot
                state.can_inspect = "inspect_block" in catalog
                node_tools = [
                    {"type": "function", "function": {key: definition[key] for key in ("name", "description", "parameters")}}
                    for definition in catalog.values()
                ]
                skill_definitions = self.skill_manager.registry.list() if self.skill_manager else []
                state.skill_names = {s["name"] for s in skill_definitions}
                visible_tools, state.preferred_skills = skill_first_toolset(node_tools, skill_definitions)
                skill_tool = execute_skill_tool(skill_definitions) if skill_definitions else None
                planner_tools = ([skill_tool] if skill_tool else []) + visible_tools
                memory_turn, messages = await self._initial_messages(
                    request, planner_tools, snapshot, memory_turn)
                self._turns[player_key] = memory_turn
                checkpoint = None
                craft_confirmation = None
                fresh_placements: set[str] = set()
                if self.memory and _RESUME_MESSAGE.fullmatch(request.message):
                    try:
                        checkpoint = await self.memory.latest_task_checkpoint(request.player)
                    except Exception as error:
                        logger.warning("[Runtime] 读取任务checkpoint失败 error=%s", type(error).__name__)
                if checkpoint:
                    # Check readiness and dimension before reading coordinates
                    # from an old task in the current world.
                    if (snapshot.get("availability", {}).get("player") != "available"
                            or snapshot.get("availability", {}).get("inventory") != "available"
                            or snapshot.get("player", {}).get("alive") is not True):
                        raise LLMError(409, "RESUME_NOT_READY", "当前游戏状态不可用，原任务未恢复；请在Bot出生后再继续。")
                    initial = checkpoint.get("initial_snapshot")
                    if initial and (initial.get("player", {}).get("dimension") !=
                                    snapshot.get("player", {}).get("dimension")):
                        raise LLMError(409, "RESUME_WORLD_CHANGED", "维度已变化，原任务未恢复；请重新指定任务。")
                if checkpoint and (resume_policy(checkpoint) != "continue"
                                   or any(settled_smelt_load(entry) for entry in checkpoint.get("operation_ledger", [])
                                          if isinstance(entry, dict))):
                    policy = resume_policy(checkpoint)
                    logger.info("[Runtime] 恢复前复查 status=%s policy=%s",
                                checkpoint.get("task_status"), policy)
                    if policy == "none":
                        raise LLMError(409, "RESUME_NOT_ALLOWED", "原任务已结束或需要澄清，请明确指定接下来要做什么。")
                    craft_confirmation = confirm_checkpoint_craft(checkpoint, snapshot)
                    working_checkpoint = copy.deepcopy(checkpoint)
                    reconciled_placement = await self._reconcile_checkpoint_placement(
                        working_checkpoint, request.player, generation, state.node_context)
                    if reconciled_placement is not None:
                        unknown_ids = {e.get("operation_id") for e in working_checkpoint.get("operation_ledger", []) if e.get("status") == "unknown"}
                        fresh_placements = {e["operation_id"] for e in reconciled_placement
                                            if e.get("operation_id") in unknown_ids and e.get("status") == "completed"}
                        working_checkpoint["operation_ledger"] = reconciled_placement
                    reconciled_operations = await self._reconcile_checkpoint_operations(
                        working_checkpoint, request.player, generation, state.node_context)
                    if reconciled_operations is not None:
                        working_checkpoint["operation_ledger"] = reconciled_operations
                    reconciled_ledger = working_checkpoint.get("operation_ledger", [])
                    if craft_confirmation is not None:
                        reconciled_ledger = [reconcile_craft(entry, craft_confirmation)
                                             for entry in reconciled_ledger if isinstance(entry, dict)]
                    if ((craft_confirmation is None and reconciled_placement is None
                         and reconciled_operations is None) or unresolved(reconciled_ledger)):
                        raise LLMError(409, "RESUME_INSPECTION_REQUIRED",
                                       "原任务不能直接续做：请先核实已执行的操作和剩余目标，再明确指定下一步。")
                    checkpoint["operation_ledger"] = reconciled_ledger
                    checkpoint["lifecycle"] = {
                        "version": 1, "state": "paused", "stop_reason": "partial",
                        "resume_policy": "continue", "effects_settled": True}
                    logger.info("[Runtime] 操作结果只读核验 task_id=%s；未重放请求", checkpoint.get("task_id"))
                if checkpoint and checkpoint.get("unresolved_operations_may_be_omitted") is True:
                    raise LLMError(409, "RESUME_INSPECTION_REQUIRED",
                                   "原任务账本因容量限制未能保留全部操作；请先核实现场，再明确指定下一步。")
                if checkpoint:
                    try:
                        decision = PlanDecision.model_validate(checkpoint["plan"])
                        if any(name and name not in state.skill_names for name in
                               [decision.outcome.required_skill, *(step.skill for step in decision.steps)]):
                            raise ValueError("checkpoint skill unavailable")
                        initial = checkpoint.get("initial_snapshot")
                        state.task_id = str(checkpoint.get("task_id") or state.task_id)
                        state.plan_version = max(1, int(checkpoint.get("plan_version", 1)))
                        state.task_status = "running"
                        saved_fingerprints = checkpoint.get("confirmed_craft_fingerprints", [])
                        if isinstance(saved_fingerprints, list):
                            state.confirmed_craft_fingerprints = {
                                value for value in saved_fingerprints[:8] if isinstance(value, str) and len(value) <= 1024}
                        state.goal_text = checkpoint.get("original_goal") or decision.goal or request.message
                        saved_ledger = checkpoint.get("operation_ledger", [])
                        if isinstance(saved_ledger, list):
                            state.operation_ledger = [copy.deepcopy(entry) for entry in saved_ledger[:32]
                                                      if isinstance(entry, dict)]
                        if craft_confirmation:
                            state.operation_ledger = [reconcile_craft(entry, craft_confirmation)
                                                      for entry in state.operation_ledger]
                        if initial:
                            state.evidence.initial = initial
                        messages.append({"role": "user", "content":
                            "[恢复任务] 已重新读取当前世界；继续原目标：" + state.goal_text +
                            "。已完成操作必须依据历史回执和当前状态核对，不要从头重做；未知结果不可盲目重试。"})
                        pending_ledger = unresolved(state.operation_ledger)
                        if pending_ledger:
                            messages.append({"role": "user", "content": (
                                "[任务执行账本待核对] 以下操作在上次任务中没有可确认的终态。"
                                "先用只读状态或原请求回执核对；不得重发这些操作，也不得仅凭模型记忆认定成功：" +
                                json.dumps(summarize_for_resume(pending_ledger), ensure_ascii=False)
                            )})
                            state.effects_unsettled = bool(unresolved(state.operation_ledger))
                        logger.info("[Runtime] 恢复任务 task_id=%s plan_version=%d mode=%s",
                                    state.task_id, state.plan_version, decision.mode)
                    except (ValidationError, TypeError, ValueError) as error:
                        logger.warning("[Runtime] 任务checkpoint无效 error=%s", type(error).__name__)
                        raise LLMError(409, "RESUME_CHECKPOINT_INVALID",
                                       "原任务记录无法验证，请核对现场后重新指定任务。") from error
                if not checkpoint:
                    if _RESUME_MESSAGE.fullmatch(request.message):
                        logger.info("[Runtime] 无可恢复checkpoint，未启动历史任务")
                        raise LLMError(409, "RESUME_NOT_FOUND", "没有可恢复的任务记录，请明确告诉我接下来做什么。")
                    self._progress.phase(request.player, state, "planning")
                    decision = await self.planner.decide(messages, planner_tools)
                state.task_decision = decision
                state.evidence.goal = decision.outcome
                if not checkpoint:
                    state.plan_version = 1
                if decision.mode == "plan":
                    state.plan = decision
                    messages.append({"role": "user", "content": render_plan(decision)})
                if checkpoint:
                    logger.info("[Runtime] 恢复策略 task_id=%s policy=continue；重新核对剩余目标，不重放旧请求", state.task_id)
                    await self._recheck_work(request, state, messages, snapshot, generation, fresh_placements=fresh_placements)
                    historical_actions = state.evidence.restore_completed_actions(state.operation_ledger)
                    if historical_actions:
                        logger.info("[Runtime] 恢复历史操作 task_id=%s actions=%s；最终目标另行核验",
                                    state.task_id, ",".join(sorted(historical_actions)))
                        messages.append({"role": "user", "content": (
                            "[已完成的历史操作] " + ", ".join(sorted(historical_actions)) +
                            "。这些Skill在原任务中有成功且已核验的终态；中间产物可能已被后续步骤消耗，"
                            "不能因此从头重做。这仅证明历史动作发生，不代表当前Skill或最终目标已达成；"
                            "仍须核验当前背包、箱存及世界状态。"
                        )})
                    if craft_confirmation:
                        self._record_craft_confirmation(state, messages, craft_confirmation)
                    supply_confirmations = [entry["evidence"] for entry in state.operation_ledger
                                            if (entry.get("evidence") or {}).get("reconciled_by") == "skill_supply_opposite_delta"]
                    if supply_confirmations:
                        messages.append({"role": "user", "content": (
                            "[Skill取料只读核验] " + json.dumps(supply_confirmations, ensure_ascii=False) +
                            "。仅确认这些材料已从箱子转入背包，不代表合成Skill或最终目标完成。"
                            "从当前背包重新检查配方、材料缺额和工作台，继续尚未完成的合成；不得重放这些取料请求。"
                        )})
                    smelt_confirmations = [entry["evidence"] for entry in state.operation_ledger if settled_smelt_load(entry)]
                    if smelt_confirmations:
                        state.evidence.actions.add("smelt_item")
                        state.evidence.verified_skills.add("smelt_item")
                        state.evidence.loading = True
                        state.evidence.observed = True
                        messages.append({"role": "user", "content": (
                            "[熔炼投料独立核验] " + json.dumps(smelt_confirmations, ensure_ascii=False) +
                            "。这些单炉投料已按原Skill全部完成条件重新核验，不要再次投入同种原料或重复添加本次燃料。"
                            "只完成投料，不代表熔炼完成或产物入包；核对用户剩余目标后查询炉况、取产品或如实结束。"
                        )})
                    for entry in state.operation_ledger:
                        if source_haul_progress.has_progress(entry):
                            try:
                                value = source_haul_progress.progress_value(entry)
                                source_haul_progress.check_inventory(value, snapshot)
                            except ProgressError as error:
                                raise LLMError(409, "RESUME_INSPECTION_REQUIRED", "源箱搬运货物与背包无法核对，请先检查已搬物品。") from error
                            if source_haul_progress.verify_completed_progress(value, snapshot):
                                state.evidence.actions.add("deposit_items")
                                state.evidence.verified_skills.add("deposit_items")
                                state.evidence.observed = True
                            note = source_haul_progress.summary(value)
                            logger.info("[Runtime] 源箱搬运剩余量 task_id=%s source=%s items=%s", state.task_id,
                                        value.source_id, json.dumps(note, ensure_ascii=False))
                            messages.append({"role": "user", "content": (
                                "[源箱搬运原授权与在途货物] " + json.dumps({"source_id": value.source_id,
                                    "source_position": value.source_positions[0].model_dump(), "items": note}, ensure_ascii=False) +
                                "。只用deposit_items mode=container继续原任务，items可保留原授权清单；程序固定原源箱，"
                                "进入Skill后先复查源箱再交付手中货物，只拿尚未取过的数量。不得重新识别新源箱、"
                                "改清单、换成背包/接收模式或通过withdraw_items重复取货。还有held或uncollected时不能说全部完成。"
                            )})
                        if deposit_progress.has_deposit_progress(entry):
                            try:
                                value = deposit_progress.progress_value(entry)
                                deposit_progress.check_inventory(value, snapshot)
                            except ProgressError as error:
                                raise LLMError(409, "RESUME_INSPECTION_REQUIRED",
                                    "入库记录与当前背包无法核对；请先检查已存物品和剩余目标。") from error
                            if deposit_progress.verify_completed_progress(value, snapshot):
                                state.evidence.actions.add("deposit_items")
                                state.evidence.verified_skills.add("deposit_items")
                                state.evidence.observed = True
                            note = deposit_progress.summary(value)
                            logger.info("[Runtime] 入库剩余量 task_id=%s items=%s", state.task_id, json.dumps(note, ensure_ascii=False))
                            if value.reception is not None:
                                logger.info("[Runtime] 接收入库接收已结束 task_id=%s end=%s items=%s", state.task_id,
                                            value.reception.end_reason, json.dumps(note, ensure_ascii=False))
                                messages.append({"role": "user", "content": (
                                    "[接收入库窗口已结束] 原接收窗口已关闭，清单和收到数量已固定。继续只存原批次剩余货物，"
                                    "选择deposit_items mode=inventory及下列原清单即可，不要让玩家重新丢物、不要开启新接收窗口。"
                                )})
                            messages.append({"role": "user", "content": (
                                "[入库原授权与剩余量] " + json.dumps(note, ensure_ascii=False) +
                                "。已存数量来自真实转移和重开箱核验。只允许deposit_items mode=inventory按原清单剩余量续做；"
                                "填写原总数会换算为剩余数，已填写剩余数不再扣一次。不得换成接收/源箱模式，"
                                "不得扩大数量或把未存完说成全部完成。已存物品不重复搬运，原有保留库存不可动用。"
                            )})
                        if not has_withdrawal_progress(entry):
                            continue
                        try:
                            progress = progress_value(entry)
                            if any(target.taken < target.requested for target in progress.targets):
                                check_withdrawal_inventory(progress, snapshot)
                        except ProgressError as error:
                            raise LLMError(409, "RESUME_INSPECTION_REQUIRED",
                                           "出库记录与当前背包无法核对；请先检查已取物品和剩余目标。") from error
                        note = withdrawal_summary(progress)
                        if verify_completed_progress(progress, snapshot):
                            state.evidence.actions.add("withdraw_items")
                            state.evidence.verified_skills.add("withdraw_items")
                            state.evidence.observed = True
                        logger.info("[Runtime] 出库剩余量 task_id=%s items=%s", state.task_id,
                                    json.dumps(note, ensure_ascii=False))
                        messages.append({"role": "user", "content": (
                            "[出库原授权与剩余量] " + json.dumps(note, ensure_ascii=False) +
                            "。以上taken来自真实已完成转移，不要重复取。再次调用withdraw_items时，"
                            "程序会将原授权总数换算为剩余量；也可直接请求不超过remaining的数量。"
                            "不得扩大原授权；全部取得后只核对递交等剩余目标，不再出库。取到背包不等于玩家收到。"
                        )})
                if checkpoint and state.plan:
                    state.step_receipts, state.verified_step_ids, state.resume_step_checks = recheck_inventory_steps(
                        state.plan, state.plan_version, checkpoint.get("step_receipts"), snapshot)
                    for step in state.plan.steps:
                        # Intermediate progress is not evidence of the final
                        # goal merely because both steps use craft_item.
                        if (step.step_id in state.verified_step_ids
                                and any(check.item == step.verify_inventory.item
                                        for check in decision.outcome.verify_inventory)):
                            state.evidence.actions.add(step.skill)
                            state.evidence.verified_skills.add(step.skill)
                            state.evidence.observed = True
                    if state.resume_step_checks:
                        messages.append({"role": "user", "content": (
                            "[恢复步骤核验] " + json.dumps(state.resume_step_checks, ensure_ascii=False) +
                            "。satisfied表示历史成功回执与当前库存条件一致，不要重做已完成步骤。"
                            "changed/unverifiable只表示目前无法复核，可能已被后续步骤消耗或搬走，"
                            "不代表历史操作失败；先核对当前依赖和剩余目标，不能自动从头重复执行。"
                            "这不是对容器、世界放置或投炉状态的核验。"
                        )})
                        logger.info("[Runtime] 恢复步骤核验 task_id=%s verified=%d changed=%d unverifiable=%d",
                                    state.task_id, len(state.verified_step_ids),
                                    sum(r["status"] == "changed" for r in state.resume_step_checks),
                                    sum(r["status"] == "unverifiable" for r in state.resume_step_checks))
                    else:
                        logger.info("[Runtime] 恢复步骤核验 task_id=%s receipts=0；无可用库存回执，需核对剩余目标", state.task_id)
                await self._checkpoint(state, memory_turn)
                if decision.outcome.model_fields_set:
                    messages.append({"role": "user", "content": "[终态核验条件] " + decision.outcome.model_dump_json()})
                tools = planner_tools + [FINISH_TOOL, UPDATE_PLAN_TOOL]
                # 采矿技能已负责探路、挖掘、拾取和回程。旧对话中可能保留逐格
                # 开路调用，执行侧也要拦截，防止一次受阻后改为垂直向下挖。
                if ("mine_vein" in state.skill_names and decision.outcome.kind == "inventory"
                        and (decision.outcome.required_skill == "mine_vein"
                             or any(s.skill == "mine_vein" for s in decision.steps))
                        and not re.search(r"逐格|单步|一格一格|开路|区域挖|挖空|指定坐标|terrain_step|excavate_region_batch",
                                          state.goal_text, re.I)):
                    internal = {"terrain_step", "excavate_region_batch"}
                    tools = [t for t in tools if t["function"]["name"] not in internal]
                    state.preferred_skills.update({name: "mine_vein" for name in internal if name in catalog})
                # Apply coordinate/registration guards to the original intent,
                # not the literal continuation word, when resuming.
                execution_request = request.model_copy(update={"message": state.goal_text}) if checkpoint else request
                result = await self._loop(
                    execution_request, state, messages, tools, catalog, generation, memory_turn)
                memory_reason = "completed" if result["reply"] else memory_reason
                return result
        except asyncio.CancelledError:
            memory_reason = "cancelled"
            state.task_status = "cancelled"
            self._stop_lifecycle(state, "cancelled")
            await self._cancel(state, request.player)
            await self._checkpoint(state, memory_turn)
            raise
        except TimeoutError:
            memory_reason = "timeout"
            state.task_status = ("paused" if not state.executing and not state.pending
                                 and not state.skill_execution_id and not state.uncertain else "failed")
            logger.warning("[Runtime] 任务超时 steps=%d tools=%d", state.llm_steps, state.tool_calls)
            return await self._fallback(request, state, memory_turn, "timeout")
        except LLMError:
            memory_reason = "error"
            state.task_status = "failed"
            self._stop_lifecycle(state, "model_error")
            await self._cancel(state, request.player)
            await self._checkpoint(state, memory_turn)
            raise
        except Exception as error:
            memory_reason = "error"
            state.task_status = "failed"
            self._stop_lifecycle(state, "internal_error")
            await self._cancel(state, request.player)
            await self._checkpoint(state, memory_turn)
            diagnostics.log_error(
                logger, "[Runtime] 任务执行异常", error,
                secrets=secrets, level=logging.ERROR,
                player=request.player, steps=state.llm_steps, tools=state.tool_calls,
            )
            raise LLMError(502, "AGENT_ERROR", "任务执行失败，请稍后再试。") from error
        finally:
            if memory_turn is not None and not memory_turn.closed:
                await self._end_memory(memory_turn, memory_reason)
            # Hold admission until memory and inbox cleanup have both settled.
            # Do not pop the lock before awaiting it: another direct run could
            # otherwise install a new turn which this finalizer then removes.
            async with self._inbox_locks[player_key]:
                self._progress.close(request.player, state)
                self._active.pop(player_key, None)
                self._turns.pop(player_key, None)
                if self._steering.pop(player_key, None):
                    logger.warning("[Runtime] 任务结束时仍有未处理的插话，已持久化的插话留作未答复记录。")
                self._inbox_locks.pop(player_key)

    async def _initial_messages(self, request: MessageRequest, node_tools: list[dict],
                                snapshot: Any, memory_turn: MemoryTurn | None
                                ) -> tuple[MemoryTurn | None, list[dict]]:
        system = orchestrator_system()
        fallback_messages = [{"role": "system", "content": system}, {"role": "user", "content": json.dumps({
            "player": request.player, "message": request.message, "world": snapshot,
        }, ensure_ascii=False)}]
        if self.memory is None:
            return None, fallback_messages
        try:
            memory_turn = await self.memory.begin_turn(
                request.player, request.message, system_prompt=system)
            messages = await self.memory.build_context(memory_turn, system, snapshot, node_tools)
            return memory_turn, messages
        except asyncio.CancelledError:
            if memory_turn is not None:
                await self._end_memory(memory_turn, "cancelled")
            raise
        except Exception as error:
            logger.warning("[Runtime] 记忆上下文不可用，使用无记忆上下文：%s", type(error).__name__)
            if memory_turn is not None:
                await self._end_memory(memory_turn, "error")
            return None, fallback_messages

    async def _loop(self, request: MessageRequest, state: RuntimeState, messages: list[dict],
                    tools: list[dict], catalog: dict, generation: int,
                    memory_turn: MemoryTurn | None) -> dict:
        max_steps = self.settings.task_max_steps
        self._ensure_tool_protocol(messages)
        context = ActiveContext(
            prefix_size=len(messages),
            threshold_tokens=max(512, int(self.settings.memory_context_window *
                                          self.settings.memory_compaction_threshold)),
            output_reserve=self.settings.tool_llm_max_tokens,
            window_tokens=self.settings.memory_context_window,
            enabled=self.settings.memory_auto_compact,
        )
        for _ in range(max_steps):
            state.llm_steps += 1
            if memory_turn and self.memory:
                try:
                    if memory_turn.step_open:
                        await self.memory.end_step(memory_turn)
                    await self.memory.start_step(memory_turn)
                except Exception as error:
                    logger.warning("[Runtime] 步骤记录失败 error=%s", type(error).__name__)
            await self._inject_steering(request, state, messages, memory_turn)
            if state.evidence.idle >= 10:
                return await self._fallback(request, state, memory_turn, "no_progress")
            if state.invalid_outputs >= 4:
                return await self._fallback(request, state, memory_turn, "invalid_limit")
            if state.navigation_failures >= 5:
                return await self._fallback(request, state, memory_turn, "navigation_limit")
            if any(count >= 5 for count in state.tool_failures.values()):
                return await self._fallback(request, state, memory_turn, "tool_failure_limit")
            budget_reason = ("tool_limit" if state.tool_calls >= self.settings.task_max_tool_calls else
                             "step_limit" if state.llm_steps >= max_steps else None)
            if budget_reason:
                return await self._finalize_budget(
                    request, state, messages, context, memory_turn, budget_reason)
            self._ensure_tool_protocol(messages)
            model_messages = context.prepare(messages, tools, self._context_state(state))
            self._progress.phase(request.player, state, "thinking")
            response = await self.llm.tool_completion(model_messages, tools, final=False)
            # A steering message may arrive while awaiting the model. Let the
            # next decision see it before dispatching actions for the old goal.
            if self._steering.get(request.player.lower()) and await self._inject_steering(request, state, messages, memory_turn):
                logger.info("[Runtime] 插话使旧决策失效 task_id=%s；未提交旧调用", state.task_id)
                continue
            if not isinstance(response, dict):
                await self._invalid(state, messages, "模型响应不是对象")
                continue
            calls = response.get("tool_calls")
            if calls is None:
                calls = []
            if not isinstance(calls, list):
                await self._invalid(state, messages, "tool_calls 不是列表")
                continue

            if not calls:
                content = response.get("content")
                try:
                    text = display_reply(content)
                except ValueError:
                    await self._invalid(state, messages, "最终文字格式无效")
                    continue
                state.last_text = text
                state.text_only += 1
                messages.append({"role": "assistant", "content": text})
                await self._record_assistant(memory_turn, text, [])
                if state.text_only >= self.settings.task_max_text_only:
                    summary = text if not state.plan and state.tool_calls == 0 and state.consecutive_errors == 0 else None
                    return await self._fallback(
                        request, state, memory_turn, "text_only", summary=summary)
                messages.append({
                    "role": "user",
                    "content": "[编排器提示] 如果任务已经结束，请调用 finish_task；否则继续调用工具。",
                })
                continue

            state.text_only = 0
            # A natural line only counts as the finish reply if no tool action
            # happened after it; otherwise it may be an intermediate remark.
            try:
                parsed = self._validate_calls(calls, catalog)
            except ToolOutputError as error:
                tool = str(error.context.get("tool", ""))[:64]
                detail = f"工具调用无效（{error.code}）" + (f"：{tool}" if tool else "")
                await self._invalid(state, messages, detail)
                continue

            if parsed[0][1] != "finish_task":
                state.last_text = None
            control = [item for item in parsed if item[1] in CONTROL_TOOL_NAMES]
            if control:
                if len(parsed) != 1:
                    # 不拆分、不执行混合批次，以免意外提交依赖尚未满足的副作用。
                    await self._invalid(state, messages, SINGLE_CONTROL_CALL_RULE + "本批次未执行任何调用，请仅重发下一项。")
                    continue
                call, name, arguments, _ = parsed[0]
                if name == "finish_task":
                    result = await self._finish(request, state, messages, memory_turn, call, arguments)
                    if result is not None:
                        return result
                    continue
                if name == "execute_skill":
                    waiting = await self._execute_skill(request, state, messages, memory_turn, call, arguments)
                    self._append_hints(state, messages)
                    if waiting:
                        return await self._fallback(request, state, memory_turn, "awaiting_materials", summary=waiting)
                    continue
                updated = await self._update_plan(request, state, messages, memory_turn, call, arguments)
                if not updated:
                    return await self._fallback(request, state, memory_turn, "replan_limit")
                continue

            payload = [item[0].model_dump() for item in parsed]
            await self._record_assistant(memory_turn, None, payload)
            messages.append({"role": "assistant", "content": None, "tool_calls": payload})
            outcome_notes = []
            for call, name, arguments, fingerprint in parsed:
                state.dispatch_call_id = call.id
                tracked_move = name == "goto_position" or (name == "get_movement_task"
                    and state.pending_task is not None and arguments.get("task_id") == state.pending_task)
                result = await self._execute_one(
                    request, state, name, arguments, fingerprint, generation)
                state.dispatch_call_id = None
                state.access.observe(name, arguments, result)
                if catalog[name].get("mutates", True):
                    state.access.inspected.clear()
                state.evidence.observe(name, result, catalog[name].get("mutates", True))
                if tracked_move and await self._new_search_area(state, result):
                    outcome_notes.append("已到新的搜索区域。只核实了位移，未确认新物品，按原目标重新找资源。")
                await self._record_tool_result(memory_turn, call.id, name, result)
                messages.append({
                    "role": "tool", "tool_call_id": call.id,
                    "content": json.dumps(result, ensure_ascii=False),
                })
                await self._observe(state, result, name, fingerprint)
                if state.plan:
                    state.route_history.append({"tool": name, "status": (result.get("data") or {}).get("status"),
                                                "error": (result.get("error") or {}).get("code")})
                note = self._outcome_note(name, result)
                if note:
                    outcome_notes.append(note)
            if state.plan:
                await self._checkpoint(state, memory_turn)
            self._append_hints(state, messages)
            # 整批tool result写回后再提示，保持OpenAI工具消息配对完整。
            if outcome_notes:
                messages.append({"role": "user", "content": "[编排器结果核验] " + " ".join(dict.fromkeys(outcome_notes))})
            if state.error_nudged and state.consecutive_errors >= self.settings.task_max_consecutive_errors * 2:
                return await self._fallback(request, state, memory_turn, "error_limit")
            if state.invalid_outputs >= 4:
                return await self._fallback(request, state, memory_turn, "invalid_limit")
            if state.navigation_failures >= 5:
                return await self._fallback(request, state, memory_turn, "navigation_limit")
            if any(count >= 5 for count in state.tool_failures.values()):
                return await self._fallback(request, state, memory_turn, "tool_failure_limit")
        return await self._fallback(request, state, memory_turn, "step_limit")

    async def _new_search_area(self, state: RuntimeState, result: dict) -> bool:
        """在原预算内只复核一次长距离换区。普通移动不算库存进展。"""
        evidence = state.evidence
        data = result.get("data") or {}
        if (state.relocation_checked or evidence.idle < 6 or not evidence.goal.verify_inventory
                or result.get("success") is not True or data.get("status") != "completed"
                or (data.get("movement") or {}).get("status") != "arrived"):
            return False
        state.relocation_checked = True
        try:
            current = await self.client.request("GET", "/api/world")
        except LLMError:
            return False
        positions = []
        for world in (evidence.initial, current):
            if not isinstance(world, dict) or (world.get("availability") or {}).get("player") != "available":
                return False
            player = world.get("player") or {}
            p = player.get("position") or {}
            if (not player.get("dimension") or player.get("alive") is False
                    or not isinstance(p, dict)
                    or any(type(p.get(a)) not in (float, int) or not math.isfinite(p[a]) for a in ("x", "z"))):
                return False
            positions.append((p["x"], p["z"]))
        if (evidence.initial["player"]["dimension"] != current["player"]["dimension"]
                or math.dist(*positions) < 16):
            return False
        evidence.idle = 0
        return True

    async def _finalize_budget(self, request: MessageRequest, state: RuntimeState,
                               messages: list[dict], context: ActiveContext,
                               memory_turn: MemoryTurn | None, reason: str) -> dict:
        """Spend one remaining model step on finishing, never on game actions.

        Called inside the normal step/time budget. There is no correction loop:
        invalid output, late steering or an unavailable model uses the existing
        honest fallback and cancellation path.
        """
        logger.info("[Runtime] 进入预算收尾 task_id=%s reason=%s steps=%d tools=%d",
                    state.task_id, reason, state.llm_steps, state.tool_calls)
        messages.append({"role": "user", "content": (
            "[编排器预算收尾] 工具次数已用完或已到最后一次模型请求。"
            "本次仅允许单独调用 finish_task，不能再启动 Tool、Skill 或修改计划。"
            "根据真实回执汇报；未完成、失败、pending 或 uncertain 不得声称完成。"
            "若确已完成可请求 completed，系统仍会核验；否则如实报告 partial 或 blocked。"
            "受阻说清已核实的进度和原因，需要帮助时问玩家一个具体问题。"
            "本次没有纠错重试机会。"
        )})
        self._ensure_tool_protocol(messages)
        finish_tools = [FINISH_TOOL]
        model_messages = context.prepare(messages, finish_tools, self._context_state(state))
        self._progress.phase(request.player, state, "thinking")
        try:
            # final=True disables all function calls in the OpenAI client.
            response = await self.llm.tool_completion(model_messages, finish_tools, final=False)
        except LLMError as error:
            logger.warning("[Runtime] 预算收尾模型不可用 code=%s", error.code)
            return await self._fallback(request, state, memory_turn, reason)
        calls = response.get("tool_calls") if isinstance(response, dict) else None
        try:
            if not isinstance(calls, list) or len(calls) != 1:
                raise ToolOutputError("FINISH_ONLY", "one finish call required")
            # An empty game catalog plus the explicit name check also rejects
            # hallucinated game/Skill calls, even if the provider ignores tools.
            call, name, arguments, _ = self._validate_calls(calls, {})[0]
            if name != "finish_task":
                raise ToolOutputError("FINISH_ONLY", "only finish allowed")
        except ToolOutputError:
            logger.warning("[Runtime] 预算收尾输出无效 reason=FINISH_ONLY")
            return await self._fallback(request, state, memory_turn, reason)
        if arguments.get("status") in {"partial", "blocked"} and not arguments.get("reason"):
            arguments = {**arguments, "reason": "budget"}
        result = await self._finish(request, state, messages, memory_turn, call, arguments)
        if result is not None:
            return result
        # A late steering message or invalid finish arguments cannot reopen the
        # execution phase or obtain extra model/tool budget.
        return await self._fallback(request, state, memory_turn, reason)

    @staticmethod
    def _append_hints(state: RuntimeState, messages: list[dict]) -> None:
        # Wait for the full tool batch. Unknown effects take precedence over retry advice.
        nudge = bool(state.navigation_nudge_pending or state.tool_failure_nudge_pending or state.error_nudge_pending)
        if state.obstacle and (state.obstacle_hint_pending or nudge):
            messages.append({"role": "user", "content": state.obstacle.hint(
                inspect=state.needs_inspection, stalled=nudge or state.evidence.idle >= 6)})
            state.obstacle_hint_pending = state.navigation_nudge_pending = state.error_nudge_pending = False
            state.tool_failure_nudge_pending.clear()
            return
        if state.needs_inspection:
            if nudge or state.obstacle_hint_pending:
                messages.append({"role": "user", "content": (
                    "[编排器提示] 仍有动作未核实。只查原任务或只读核对现场，不能重复操作。"
                    "无法确认就 finish_task 说明具体疑点并请玩家协助核对。")})
                state.obstacle_hint_pending = state.navigation_nudge_pending = state.error_nudge_pending = False
                state.tool_failure_nudge_pending.clear()
            return
        if state.evidence.idle >= 6:
            messages.append({"role": "user", "content": "[编排器提示] 连续多次查询或失败没有取得进展。没有新依据就 finish_task，说清卡点并请玩家提供一条具体线索。"})
        if state.tool_failure_nudge_pending:
            names = "、".join(state.tool_failure_nudge_pending)
            state.tool_failure_nudge_pending.clear()
            messages.append({
                "role": "user",
                "content": f"[编排器提示] {names} 已经多次失败。先查实际掉落/背包/站位，不要继续重复；无法确认就结束。",
            })
        if state.navigation_nudge_pending:
            messages.append({
                "role": "user",
                "content": "[编排器提示] 导航连续失败。不要反复去同一个实心/不可达位置；先用 inspect_block 检查脚部和头部，换站位或结束。",
            })
            state.navigation_nudge_pending = False
        if state.error_nudge_pending:
            messages.append({
                "role": "user",
                "content": "[编排器提示] 连续失败次数较多。请根据错误改变参数/工具或调用 update_plan，仍无法继续则 finish_task。",
            })
            state.error_nudge_pending = False

    @staticmethod
    def _ensure_tool_protocol(messages: list[dict]) -> None:
        """Repair a missing tool result before a provider sees an invalid turn.

        The normal runtime always appends one tool result per call. This guard
        is for recovered/corrupted context or a future control-tool branch: an
        assistant tool_calls message without every immediate tool result makes
        OpenAI-compatible providers reject the whole request.
        """
        index = 0
        while index < len(messages):
            message = messages[index]
            if message.get("role") == "tool":
                messages.pop(index)
                logger.warning("[Runtime] 已隔离孤立工具回执")
                continue
            calls = message.get("tool_calls")
            if message.get("role") != "assistant" or not isinstance(calls, list) or not calls:
                index += 1
                continue
            expected = [str(call.get("id", "")) for call in calls if isinstance(call, dict) and call.get("id")]
            seen: set[str] = set()
            cursor = index + 1
            while cursor < len(messages) and messages[cursor].get("role") == "tool":
                call_id = str(messages[cursor].get("tool_call_id", ""))
                if call_id not in expected or call_id in seen:
                    messages.pop(cursor)
                    logger.warning("[Runtime] 已隔离重复或不匹配的工具回执")
                    continue
                seen.add(call_id)
                cursor += 1
            missing = [call_id for call_id in expected if call_id not in seen]
            if missing:
                insert_at = cursor
                for call_id in missing:
                    messages.insert(insert_at, {
                        "role": "tool", "tool_call_id": call_id,
                        "content": json.dumps({
                            "success": False, "tool": "unknown", "data": None,
                            "error": {"code": "MISSING_TOOL_RESULT", "message": "缺少对应工具结果，已跳过该调用。"},
                        }, ensure_ascii=False),
                    })
                    insert_at += 1
                logger.warning("[Runtime] 修复缺失的工具结果 count=%d", len(missing))
            index = cursor if not missing else insert_at

    def _validate_calls(self, calls: list, catalog: dict) -> list[tuple[ToolCall, str, dict, str]]:
        if len(calls) > MAX_CALLS_PER_RESPONSE:
            raise ToolOutputError("TOO_MANY_CALLS", "too many calls", count=len(calls))
        parsed: list[tuple[ToolCall, str, dict, str]] = []
        ids: set[str] = set()
        for raw in calls:
            try:
                call = ToolCall.model_validate(raw)
                name = call.function.name
                arguments = parse_arguments(call.function.arguments)
                if call.id in ids:
                    raise ToolOutputError("DUPLICATE_CALL_ID", "duplicate id", tool=name)
                ids.add(call.id)
                if name in CONTROL_TOOL_NAMES:
                    pass
                elif name not in catalog:
                    raise ToolOutputError("UNKNOWN_TOOL", "unregistered tool", tool=name)
                elif not validate(catalog[name]["parameters"], arguments):
                    raise ToolOutputError("INVALID_ARGUMENT", "invalid arguments", tool=name)
                fingerprint = json.dumps([name, arguments], sort_keys=True)
            except ToolOutputError:
                raise
            except Exception as error:
                raise ToolOutputError("INVALID_TOOL_CALL", "malformed tool call",
                                      tool=str(raw.get("function", {}).get("name", "unknown"))
                                      if isinstance(raw, dict) and isinstance(raw.get("function"), dict) else "unknown") from error
            parsed.append((call, name, arguments, fingerprint))
        return parsed

    async def _execute_one(self, request: MessageRequest, state: RuntimeState,
                           name: str, arguments: dict, fingerprint: str, generation: int,
                           *, call_id: str | None = None) -> dict:
        call_id = call_id or state.dispatch_call_id
        if state.tool_calls >= self.settings.task_max_tool_calls:
            return self._failure(name, "CALL_LIMIT", "本次任务的工具调用次数已达到上限。")
        state.tool_calls += 1
        if state.bot_unavailable and name in state.mutating_tools:
            return self._failure(name, "BOT_NOT_READY", "当前任务已确认Bot未连接，未执行后续游戏修改；请结束本轮并等待重新连接后再试。")
        if name == "drop_item" and not arguments.get("if_full_for"):
            goal = state.evidence.goal
            # 成品是本轮要求留包验收的物品时，不能只因“帮我做”就把它抛出。
            # 明确交付、普通丢弃及满包处理仍走原工具与回执核验。
            if ((goal.required_skill == "craft_item" or "craft_item" in state.evidence.verified_skills)
                    and any(c.item == arguments.get("item_name") for c in goal.verify_inventory)
                    and not re.search(r"给|递|交付|交到|丢|扔|抛|送|投掷|拿来|拿过来|带来|带回来|"
                                      r"\b(?:drop|give|throw|toss|deliver|bring|hand|pass)\b",
                                      state.goal_text or request.message, re.I)):
                return self._failure(name, "KEEP_CRAFTED_ITEM", "当前任务要求成品留包，未抛出。请核对库存后结束，不要重试递交。")
        if name == "goto_position" and arguments.get("canopy_descent") and "chop_tree" in state.skill_names:
            return self._failure(name, "SKILL_REQUIRED", "树冠下降仅供砍树技能接近树根。")
        if name in work_recovery.WORLD_TOOLS or name == "collect_item":
            if any(work_recovery.active(e) and work_recovery.value(e).state == "partial" for e in state.operation_ledger):
                return self._failure(name, "WORK_USE_SKILL", "原采集/矿脉/砍树任务尚未完成，请使用原Skill复查固定目标与剩余量，不改用底层工具绕过。")
        if name == "place_block" and any(e.get("world_effect") and e.get("world_retired") is not True
                and point(e["world_effect"]) == point(arguments) for e in state.operation_ledger):
            return self._failure(name, "WORLD_ACTION_ALREADY_CONFIRMED", "该坐标已有确定放置记录，不重复放置；请先只读核对现场并继续剩余目标。")
        if name == "transfer_item" and any(source_haul_progress.has_progress(entry) for entry in state.operation_ledger):
            return self._failure(name, "HAUL_USE_SKILL", "此任务已有源箱搬运账目，请通过deposit_items复查原源箱与在途货物，不直接存取。")
        if name == "transfer_item" and arguments.get("direction") == "withdraw":
            for entry in state.operation_ledger:
                if has_withdrawal_progress(entry):
                    try:
                        progress = progress_value(entry)
                        if any(target.item_name == arguments.get("item_name") for target in progress.targets):
                            return self._failure(name, "WITHDRAW_USE_SKILL", "此任务已有出库进度，请用withdraw_items按剩余量续做，不绕过原授权直接转移。")
                    except ProgressError:
                        return self._failure(name, "WITHDRAW_PROGRESS_INVALID", "原出库记录无法核对，未执行转移。")
        if name == "transfer_item" and arguments.get("direction") == "deposit":
            for entry in state.operation_ledger:
                if deposit_progress.has_deposit_progress(entry):
                    try:
                        value = deposit_progress.progress_value(entry)
                        if any(target.item_name == arguments.get("item_name") for target in value.targets):
                            return self._failure(name, "DEPOSIT_USE_SKILL", "此任务已有入库进度，请用deposit_items按剩余量续做，不能直接转移绕过原授权。")
                    except ProgressError:
                        return self._failure(name, "DEPOSIT_PROGRESS_INVALID", "原入库记录无法核对，未执行转移。")
        if name == "goto_position" and incomplete_coordinate_navigation(request.message):
            logger.info("[Runtime] 坐标导航前置校验拒绝 tool=goto_position reason=INCOMPLETE_COORDINATES")
            return self._failure(name, "INCOMPLETE_COORDINATES", "坐标导航必须提供完整的X、Y、Z三个坐标；当前指令信息不足，未启动移动。请先询问玩家补齐坐标。")
        if any(settled_smelt_load(entry) and (
                name == "furnace_add_input" and arguments.get("item_name") == entry["recovery_probe"]["input_name"]
                or name == "furnace_add_fuel" and arguments.get("position") == entry["recovery_probe"]["position"]
                and arguments.get("fuel_name") in {None, entry["recovery_probe"]["fuel_plan"]["name"]})
               for entry in state.operation_ledger):
            return self._failure(name, "SMELT_LOAD_ALREADY_CONFIRMED", "原任务的单炉投料已核验，不重复投料；请核对剩余目标。")
        if any(n >= 5 for n in state.tool_failures.values()) or state.evidence.idle >= 10:
            return self._failure(name, "NO_PROGRESS", "本批次已达到失败或无进展上限，停止执行。")
        reason = state.access.reject(name, arguments)
        if reason:
            return self._failure(name, "TARGET_ABANDONED", reason)
        if name == "mine_block" and state.can_inspect:
            if state.access.inspected.get(point(arguments)) != arguments.get("block_name"):
                return self._failure(name, "INSPECTION_REQUIRED", "先 inspect_block 确认可见、可挖和名称。采集交给已注册技能。")
        if fingerprint in state.uncertain:
            return self._failure(name, "UNCONFIRMED_RESULT", "前次执行结果未知，本轮不能重发相同操作。")
        if state.pending_task is not None and name == "goto_position":
            return self._failure(name, "NAVIGATION_PENDING", f"先查询原移动任务 {state.pending_task} 或明确停止。")
        # 旧记忆可能仍含同名 Node 调用；即使模型输出隐藏入口也不执行副作用。
        preferred = state.preferred_skills.get(name)
        if preferred and (name != "smelt_item" or arguments.get("action") == "start"):
            logger.info("[Skills] 底层调用已拦截 tool=%s preferred_skill=%s", name, preferred)
            return self._failure(name, "SKILL_REQUIRED",
                                 f"请调用 execute_skill，skill={preferred}，arguments 必须符合该 Skill 定义；不要直接调用同名或被替代的 Node 工具。")
        # Do not repeat an identical failed call indefinitely. The model sees the
        # error and must change the plan/arguments or finish.
        if any(existing[0] == name and existing[1] == fingerprint and count >= self.settings.task_max_same_error
               for existing, count in state.error_counts.items()):
            return self._failure(name, "REPEATED_FAILURE", "同一操作已经失败多次，请换方案或结束。")
        request_id = uuid.uuid4().hex
        ledger_entry = begin_operation(request_id, "tool", name, arguments, call_id=call_id)
        if name in {"furnace_add_input", "furnace_add_fuel"}:
            try:
                pre_read = await self.client.execute(
                    "open_furnace", {"position": arguments.get("position")}, request.player,
                    f"ledger-pre-{request_id}", generation,
                    **({"context": state.node_context} if state.node_context else {}))
                if pre_read.get("success") is True and isinstance(pre_read.get("data"), dict):
                    ledger_entry["pre_state"] = pre_read["data"]
            except Exception as error:
                logger.info("[Runtime] 熔炉账本前读不可用 tool=%s error=%s", name, type(error).__name__)
        elif name == "transfer_item":
            try:
                position = arguments.get("position")
                container_read = await self.client.execute(
                    "open_container", {"position": position}, request.player,
                    f"ledger-pre-container-{request_id}", generation,
                    **({"context": state.node_context} if state.node_context else {}))
                inventory_read = await self.client.execute(
                    "inspect_inventory", {}, request.player,
                    f"ledger-pre-inventory-{request_id}", generation,
                    **({"context": state.node_context} if state.node_context else {}))
                container_data = container_read.get("data") if isinstance(container_read, dict) else None
                inventory_data = inventory_read.get("data") if isinstance(inventory_read, dict) else None
                if (container_read.get("success") is True and inventory_read.get("success") is True
                        and isinstance(container_data, dict) and isinstance(inventory_data, dict)
                        and container_data.get("inventoryObserved") is True
                        and inventory_data.get("available") is True
                        and isinstance(container_data.get("containerId"), str)):
                    ledger_entry["pre_state"] = {
                        "containerId": container_data["containerId"],
                        "containerItems": copy.deepcopy(container_data.get("items")),
                        "inventoryItems": copy.deepcopy(inventory_data.get("items")),
                    }
            except Exception as error:
                logger.info("[Runtime] 容器转移账本前读不可用 error=%s", type(error).__name__)
        state.operation_ledger = upsert(state.operation_ledger, ledger_entry)
        checkpointed = await self._checkpoint(state, self._turns.get(request.player.lower()))
        if not checkpointed:
            result = self._failure(name, "TASK_CHECKPOINT_FAILED", "操作账本未能保存，本次操作没有发送到游戏层。")
            state.operation_ledger = upsert(state.operation_ledger, settle_operation(ledger_entry, "rejected", result))
            return result
        state.executing = True
        state.request_id = request_id
        if name in state.mutating_tools:
            state.obstacle = None
        self._progress.phase(request.player, state, "executing", kind="tool", name=name)
        try:
            options = {"context": state.node_context} if state.node_context else {}
            result = await self.client.execute(name, arguments, request.player, request_id, generation, **options)
        except asyncio.CancelledError:
            # 保留执行标识，交给外层统一取消。
            state.operation_ledger = upsert(state.operation_ledger,
                settle_operation(ledger_entry, "unknown", self._failure(name, "CANCELLED", "结果待核对。")))
            state.effects_unsettled = True
            await self._checkpoint(state, self._turns.get(request.player.lower()))
            raise
        except LLMError as error:
            result = self._failure(name, error.code, error.message)
        except Exception as error:
            logger.warning("[Runtime] 工具执行异常 tool=%s error=%s", name, type(error).__name__)
            result = self._failure(name, "EXECUTION_FAILED", "工具执行异常。")
        state.executing = False
        if unknown_effects(result):
            ledger_status = "unknown"
        elif (result.get("success") is True and (result.get("data") or {}).get("status", "completed")
              in {"completed", "arrived", "cancelled", "failed"}):
            ledger_status = "completed"
        elif (result.get("data") or {}).get("status") == "pending":
            ledger_status = "submitted"
        else:
            ledger_status = "failed"
        state.operation_ledger = upsert(state.operation_ledger, settle_operation(ledger_entry, ledger_status, result))
        data = result.get("data") or {}
        if name in {"goto_position", "follow_player"} and data.get("status") == "pending":
            state.pending_request = request_id
            state.pending_task = (data.get("movement") or {}).get("taskId")
        elif (name == "stop_movement" and result.get("success")) or (
                name == "get_movement_task" and arguments.get("task_id") == state.pending_task
                and data.get("status") in {"completed", "failed", "cancelled"}):
            if state.pending_request:
                prior = next((entry for entry in state.operation_ledger
                              if entry.get("operation_id") == state.pending_request), None)
                if prior is not None:
                    settled_result = (result if name == "get_movement_task" else {
                        "success": True, "data": {"status": "cancelled"}, "error": None})
                    prior_status = ("completed" if name == "get_movement_task" and data.get("status") == "completed"
                                    else "failed")
                    state.operation_ledger = upsert(state.operation_ledger,
                        settle_operation(prior, prior_status, settled_result))
            state.pending_request = state.pending_task = None
        await self._checkpoint(state, self._turns.get(request.player.lower()))
        return result

    async def _reconcile_checkpoint_placement(self, checkpoint: dict, player: str,
                                              generation: int, context: dict | None) -> list[dict] | None:
        ledger = checkpoint.get("operation_ledger")
        if not isinstance(ledger, list):
            return None
        changed = False
        result = copy.deepcopy(ledger[:32])
        for index, entry in enumerate(result):
            if (not isinstance(entry, dict) or entry.get("status") not in {"dispatching", "submitted", "unknown"}
                    or entry.get("kind") != "tool" or entry.get("name") != "place_block"
                    or not isinstance(entry.get("arguments"), dict)):
                continue
            position = entry["arguments"].get("position")
            if (not isinstance(position, dict) or set(position) != {"x", "y", "z"}
                    or any(type(position[key]) is not int for key in ("x", "y", "z"))):
                continue
            try:
                options = {"context": context} if context else {}
                observed = await self.client.execute(
                    "inspect_block", {"position": position}, player,
                    f"reconcile-{uuid.uuid4().hex}", generation, **options)
            except Exception as error:
                logger.info("[Runtime] 放置结果复查不可用 error=%s", type(error).__name__)
                continue
            data = observed.get("data") if isinstance(observed, dict) else None
            if isinstance(data, dict) and observed.get("success") is True and observed.get("error") is None:
                reconciled = reconcile_placed_block(entry, data)
                if reconciled.get("status") == "completed":
                    result[index] = reconciled
                    changed = True
        return result if changed else None

    async def _reconcile_checkpoint_operations(self, checkpoint: dict, player: str,
                                               generation: int, context: dict | None) -> list[dict] | None:
        ledger = checkpoint.get("operation_ledger")
        if not isinstance(ledger, list):
            return None
        changed = False
        result = copy.deepcopy(ledger[:32])
        for index, entry in enumerate(result):
            if (isinstance(entry, dict) and entry.get("kind") == "skill" and entry.get("name") == "smelt_item"
                    and isinstance(entry.get("recovery_probe"), dict)
                    and entry["recovery_probe"].get("kind") == "smelt_load"
                    and (settled_smelt_load(entry) or entry.get("status") == "unknown"
                         and (checkpoint.get("lifecycle") or {}).get("state") == "needs_inspection"
                         and (checkpoint.get("lifecycle") or {}).get("stop_reason") == "unknown_result")):
                probe = entry["recovery_probe"]
                proof = None
                try:
                    observed = await self.client.execute(
                        "open_furnace", {"position": probe.get("position")}, player,
                        f"reconcile-smelt-{uuid.uuid4().hex}", generation,
                        **({"context": context} if context else {}))
                    if (isinstance(observed, dict) and observed.get("success") is True and observed.get("error") is None):
                        current = await self.client.request("GET", "/api/world")
                        proof = confirm_smelt_load(probe, observed.get("data"), current)
                except Exception as error:
                    logger.info("[Runtime] 熔炼投料复查不可用 error=%s", type(error).__name__)
                if proof is not None:
                    result[index]["status"] = "failed"
                    result[index]["evidence"] = {**entry.get("evidence", {}), **proof}
                    result[index]["evidence"].pop("requires_inspection", None)
                    logger.info("[Runtime] 熔炼投料独立核验 request_id=%s input_count=%d；未重放请求",
                                proof["request_id"], proof["input_count"])
                    changed = True
                elif settled_smelt_load(entry):
                    result[index]["status"] = "unknown"
                    result[index]["evidence"] = {**entry["evidence"], "effects_settled": False, "skill_completed": False,
                                                "requires_inspection": True}
                    changed = True
                continue
            if (isinstance(entry, dict) and entry.get("kind") == "skill" and entry.get("name") == "craft_item"
                    and entry.get("status") == "unknown" and isinstance(entry.get("recovery_probe"), dict)
                    and (checkpoint.get("lifecycle") or {}).get("state") == "needs_inspection"
                    and (checkpoint.get("lifecycle") or {}).get("stop_reason") == "unknown_result"):
                probe = entry["recovery_probe"]
                try:
                    container = await self.client.execute(
                        "open_container", {"position": probe.get("position")}, player,
                        f"reconcile-skill-supply-{uuid.uuid4().hex}", generation,
                        **({"context": context} if context else {}))
                    if not isinstance(container, dict) or container.get("success") is not True or container.get("error") is not None:
                        continue
                    current = await self.client.request("GET", "/api/world")
                    proof = confirm_craft_supply(probe, container.get("data"), current)
                except Exception as error:
                    logger.info("[Runtime] Skill取料复查不可用 error=%s", type(error).__name__)
                    continue
                if proof is not None:
                    # The Skill failed before crafting. Only the effect of its
                    # last withdrawal is settled; preserve the failure receipt.
                    result[index]["status"] = "failed"
                    result[index]["evidence"] = {**entry.get("evidence", {}), **proof}
                    result[index]["evidence"].pop("requires_inspection", None)
                    changed = True
                    logger.info("[Runtime] Skill取料只读核验 request_id=%s moved=%d；未重放请求",
                                proof["request_id"], proof["moved"])
                continue
            if (not isinstance(entry, dict) or entry.get("status") not in {"dispatching", "submitted", "unknown"}
                    or entry.get("kind") != "tool"
                    or entry.get("name") not in {"furnace_add_input", "furnace_add_fuel", "transfer_item"}
                    or not isinstance(entry.get("arguments"), dict)
                    or not isinstance(entry.get("pre_state"), dict)):
                continue
            args = entry["arguments"]
            if entry.get("name") == "transfer_item":
                if not isinstance(entry.get("pre_state"), dict):
                    continue
                try:
                    position = args.get("position")
                    container = await self.client.execute(
                        "open_container", {"position": position}, player,
                        f"reconcile-container-{uuid.uuid4().hex}", generation,
                        **({"context": context} if context else {}))
                    inventory = await self.client.execute(
                        "inspect_inventory", {}, player,
                        f"reconcile-inventory-{uuid.uuid4().hex}", generation,
                        **({"context": context} if context else {}))
                except Exception as error:
                    logger.info("[Runtime] 容器转移结果复查不可用 error=%s", type(error).__name__)
                    continue
                container_data = container.get("data") if isinstance(container, dict) else None
                inventory_data = inventory.get("data") if isinstance(inventory, dict) else None
                if (isinstance(container_data, dict) and isinstance(inventory_data, dict)
                        and container.get("success") is True and inventory.get("success") is True):
                    reconciled = reconcile_container_transfer(entry, container_data, inventory_data)
                    if reconciled.get("status") == "completed":
                        result[index] = reconciled
                        changed = True
                continue
            if entry.get("name") == "furnace_add_fuel" and not isinstance(args.get("fuel_name"), str):
                # The Node tool selected fuel automatically; without its returned
                # result we cannot prove which item was transferred.
                continue
            position = args.get("position")
            if not isinstance(position, dict) or set(position) != {"x", "y", "z"}:
                continue
            try:
                current = await self.client.execute(
                    "open_furnace", {"position": position}, player,
                    f"reconcile-furnace-{uuid.uuid4().hex}", generation,
                    **({"context": context} if context else {}))
            except Exception as error:
                logger.info("[Runtime] 熔炉结果复查不可用 error=%s", type(error).__name__)
                continue
            data = current.get("data") if isinstance(current, dict) else None
            if isinstance(data, dict) and current.get("success") is True and current.get("error") is None:
                reconciled = reconcile_furnace_load(entry, data)
                if reconciled.get("status") == "completed":
                    result[index] = reconciled
                    changed = True
        return result if changed else None

    async def _production_guard(self, state: RuntimeState, skill: str, args: dict) -> dict | None:
        if skill == "build_house" and state.evidence.missing_building_harvest(state.goal_text, state.plan):
            return self._failure("execute_skill", "HARVEST_REQUIRED",
                                 "未开始建房。玩家和计划要求先采集材料，本任务尚无采集成功回执。"
                                 "按原要求先完成采集，再复用已加工的建材。采集受阻时报告缺项，不能重放结果未知的动作。")
        if skill == "craft_item":
            return await self._check_repeat_craft(state.evidence, args)
        return None

    async def _check_repeat_craft(self, evidence: Evidence, args: dict) -> dict | None:
        """不凭步骤序号重做成品。中间材料和未达标的分批制作仍可继续。"""
        item = args.get("item_name")
        goal = evidence.goal
        if (goal.kind != "inventory" or goal.required_skill != "craft_item"
                or not isinstance(item, str) or item not in evidence.verified_crafts):
            return None
        checks = [c for c in goal.verify_inventory if c.item == item]
        if not checks:
            return None
        try:
            current = await self.client.request("GET", "/api/world")
            dimension = (evidence.initial.get("player") or {}).get("dimension")
            if not dimension or (current.get("player") or {}).get("dimension") != dimension:
                raise ExecutionError("DIMENSION_CHANGED")
            if not inventory_matches(checks, evidence.initial, current):
                return None
        except (LLMError, ExecutionError):
            return self._failure("execute_skill", "CRAFT_RECHECK_UNAVAILABLE",
                                 "本轮已制作过该成品，暂时无法复核当前数量，不重复制作。")
        return self._failure("execute_skill", "CRAFT_TARGET_MET",
                             f"{item} 已制作且本轮背包目标仍满足，未重复制作。只做剩余目标，全部达标就单独调用 finish_task。")

    async def _execute_skill(self, request: MessageRequest, state: RuntimeState,
                             messages: list[dict], memory_turn: MemoryTurn | None,
                             call: ToolCall, arguments: dict) -> str | None:
        """Dispatch a model-selected Skill through the existing SkillManager."""
        payload = [call.model_dump()]
        await self._record_assistant(memory_turn, None, payload)
        fingerprint = json.dumps([arguments.get("skill"), arguments.get("arguments")], sort_keys=True)
        budget_exhausted = state.tool_calls >= self.settings.task_max_tool_calls
        if not budget_exhausted:
            # 一次 Skill 选择只消耗一个外层名额；失败尝试同样计数。
            state.tool_calls += 1
        skill_name = arguments.get("skill")
        current_operation_id = None
        duplicate_craft = False
        work_root = work_args = work_error = None
        if skill_name in work_recovery.WORK_SKILLS and not budget_exhausted:
            try:
                work_args, work_root = await self._work_admission(request, state, skill_name, arguments.get("arguments"))
            except (ProgressError, ValueError, TypeError, KeyError):
                work_error = "WORK_RESUME_REJECTED"
        haul_root = effective_haul_args = haul_error = None
        hauling = any(source_haul_progress.has_progress(entry) for entry in state.operation_ledger)
        if hauling and skill_name == "withdraw_items":
            haul_error = "HAUL_USE_SKILL"
        if hauling and skill_name == "deposit_items" and not budget_exhausted:
            try:
                effective_haul_args, haul_root = await self._source_haul_admission(request, state, arguments.get("arguments"))
                fingerprint = json.dumps([skill_name, effective_haul_args], sort_keys=True)
            except ProgressError as error:
                haul_error = error.code
        deposit_root = effective_deposit_args = deposit_error = None
        if (skill_name == "deposit_items" and isinstance(arguments.get("arguments"), dict) and not budget_exhausted
                and any(deposit_progress.has_deposit_progress(entry) for entry in state.operation_ledger)):
            try:
                effective_deposit_args, deposit_root = await self._deposit_admission(request, state, arguments["arguments"])
                fingerprint = json.dumps([skill_name, effective_deposit_args], sort_keys=True)
            except ProgressError as error:
                deposit_error = error.code
        withdrawal_root = effective_withdrawal_args = withdrawal_error = None
        if (skill_name == "withdraw_items" and isinstance(arguments.get("arguments"), dict) and not budget_exhausted
                and any(has_withdrawal_progress(entry) for entry in state.operation_ledger)):
            try:
                effective_withdrawal_args, withdrawal_root = await self._withdrawal_admission(
                    request, state, arguments["arguments"])
                if effective_withdrawal_args is not None:
                    fingerprint = json.dumps([skill_name, effective_withdrawal_args], sort_keys=True)
            except ProgressError as error:
                withdrawal_error = error.code
        smelt_repeat = False
        if skill_name == "smelt_item" and isinstance(arguments.get("arguments"), dict):
            confirmed = [entry["recovery_probe"] for entry in state.operation_ledger if settled_smelt_load(entry)]
            query = arguments["arguments"].get("item_name")
            if confirmed and isinstance(query, str) and 1 <= len(query) <= 64:
                smelt_repeat = any(query in {probe["input_name"], probe["parameters"]["item_name"]} for probe in confirmed)
                if not smelt_repeat and not budget_exhausted:
                    try:
                        resolved = await self.client.execute("resolve_resource", {"query": query, "kind": "item"},
                            request.player, f"smelt-repeat-check-{uuid.uuid4().hex}",
                            (state.node_context or {}).get("generation", self._active.get(request.player.lower())),
                            **({"context": state.node_context} if state.node_context else {}))
                        data = resolved.get("data") or {}
                        candidates = data.get("candidates") or []
                        smelt_repeat = (resolved.get("success") is not True or data.get("ambiguous") is not False
                            or len(candidates) != 1 or any(candidates[0].get("name") == probe["input_name"] for probe in confirmed))
                    except Exception:
                        smelt_repeat = True
        if budget_exhausted:
            result = self._failure("execute_skill", "CALL_LIMIT", "本轮工具和 Skill 调用次数已达到上限。")
        elif work_error:
            result = self._failure("execute_skill", work_error, "原任务的目标/数量已固定或已完成；请核对剩余工作，不改数量、换树/矿脉或重做已完成动作。")
        elif haul_error:
            result = self._failure("execute_skill", haul_error, "源箱搬运续做未发送，请保持原源箱、原清单和背包货物；用deposit_items继续，不重复取货或换来源。")
        elif deposit_error:
            result = self._failure("execute_skill", deposit_error,
                "入库续做未发送：请核对原授权、已存数量和当前背包；只允许原背包清单的剩余量，不能重新接收或搬源箱。")
        elif withdrawal_error:
            result = self._failure("execute_skill", withdrawal_error,
                "出库续做未发送：请核对原授权、已取数量及当前背包；只能取剩余量，已经取足的物品不重复取。")
        elif smelt_repeat:
            result = self._failure("execute_skill", "SMELT_LOAD_ALREADY_CONFIRMED", "原任务的该种原料已完成投料核验；不得改变数量或熔炉位置重复投料，请核对剩余目标。")
        elif (fingerprint in state.access.abandoned_skills
              and not work_recovery.can_detour(work_root, state.access.blocked)):
            result = self._failure("execute_skill", "TARGET_ABANDONED", "这条路线已无法安全完成，换来源或结束。")
        elif fingerprint in state.uncertain:
            result = self._failure("execute_skill", "UNCONFIRMED_RESULT", "前次技能结果未知，请核对现场，不要重做。")
        elif (skill_name == "craft_item" and isinstance(arguments.get("arguments"), dict)
              and craft_fingerprint(arguments["arguments"]) in state.confirmed_craft_fingerprints):
            result = self._failure("execute_skill", "CRAFT_ALREADY_CONFIRMED", "这次合成的产物及材料消耗已通过背包核验，不重复合成；请继续剩余目标。")
        elif any(key[:2] == ("execute_skill", fingerprint) and count >= self.settings.task_max_same_error
                 for key, count in state.error_counts.items()):
            result = self._failure("execute_skill", "REPEATED_FAILURE", "请改变方案或如实结束。")
        elif state.bot_unavailable:
            result = self._failure("execute_skill", "BOT_NOT_READY", "当前任务已确认Bot未连接，未重新启动游戏Skill。请结束本轮并等待重新连接后再试。")
        elif skill_name in state.blocked_skills:
            previous = state.blocked_skills[skill_name]
            result = self._failure("execute_skill", "UNCERTAIN_SKILL_RETRY_BLOCKED",
                f"Skill {skill_name} 之前返回 {previous}，本轮已阻止重复执行以避免重复副作用。请先核对只读状态并向玩家报告；需要重试时开始新的指令轮次。")
        elif self.skill_manager is None:
            result = self._failure("execute_skill", "SKILLS_NOT_CONFIGURED", "Skill 系统尚未就绪。")
        elif (isinstance(arguments.get("arguments"), dict)
              and (refusal := await self._production_guard(state, skill_name, arguments["arguments"]))):
            result = refusal
            duplicate_craft = refusal["error"]["code"] == "CRAFT_TARGET_MET"
            guard = begin_operation(f"guard-{uuid.uuid4().hex}", "skill", skill_name,
                                    arguments["arguments"], call_id=call.id)
            state.operation_ledger = upsert(state.operation_ledger, settle_operation(guard, "rejected", result))
            await self._checkpoint(state, memory_turn)
        elif (skill_name == "register_containers"
              and (arguments.get("arguments") or {}).get("action", "scan") == "scan"
              and not self._explicit_container_registration(request.message)):
            result = self._failure(
                "execute_skill", "CLARIFICATION_REQUIRED",
                "当前指令没有明确要求登记或记住箱子。整理物品前请先说明要整理什么、目标箱子在哪里；只读发现附近箱子不代表授权登记。",
            )
        else:
            ledger_entry = None
            try:
                skill_name = arguments["skill"]
                skill_args = (work_args if work_args is not None else effective_haul_args if effective_haul_args is not None else
                              effective_deposit_args if effective_deposit_args is not None else
                              effective_withdrawal_args if effective_withdrawal_args is not None else arguments["arguments"])
                if not isinstance(skill_name, str) or not isinstance(skill_args, dict):
                    raise LLMError(422, "INVALID_SKILL_ARGUMENT", "Skill 参数无效。")
                # 记录模型最终选择的 Skill 和参数，便于排查自然语言路由问题。
                # 参数只用于诊断：限长并沿用日志脱敏规则，不记录内部执行对象。
                skill_args_text = diagnostics.safe_text(
                    json.dumps(arguments["arguments"], ensure_ascii=False, sort_keys=True, default=str),
                    (self.settings.llm_api_key,),
                    limit=1200,
                )
                logger.info(
                    "[Skills] 模型选择 skill=%s arguments=%s player=%s call_id=%s",
                    diagnostics.safe_text(skill_name, (self.settings.llm_api_key,), 120),
                    skill_args_text,
                    diagnostics.safe_text(request.player, (self.settings.llm_api_key,), 120),
                    diagnostics.safe_text(call.id, (self.settings.llm_api_key,), 120),
                )
                skill_request = SkillRequest.model_validate({
                    "player": request.player,
                    "goal": state.goal_text or request.message,
                    "request_id": f"runtime-skill-{uuid.uuid4().hex}",
                    "skill": skill_name,
                    "arguments": skill_args,
                    "timeout_seconds": min(600, self.settings.task_timeout),
                    "max_tool_calls": self.settings.skill_max_tool_calls,
                })
                ledger_entry = begin_operation(skill_request.request_id, "skill", skill_name,
                                                skill_args, call_id=call.id)
                current_operation_id = ledger_entry["operation_id"]
                if work_root is not None:
                    ledger_entry["work_root_id"] = work_root["operation_id"]
                    ledger_entry["requested_arguments"] = copy.deepcopy(arguments["arguments"])
                if withdrawal_root is not None:
                    ledger_entry["withdrawal_root_id"] = withdrawal_root["operation_id"]
                    ledger_entry["requested_arguments"] = copy.deepcopy(arguments["arguments"])
                if deposit_root is not None:
                    ledger_entry["deposit_root_id"] = deposit_root["operation_id"]
                    ledger_entry["requested_arguments"] = copy.deepcopy(arguments["arguments"])
                if haul_root is not None:
                    ledger_entry["source_haul_root_id"] = haul_root["operation_id"]
                    ledger_entry["source_haul_revision"] = source_haul_progress.progress_value(haul_root).revision
                    ledger_entry["requested_arguments"] = copy.deepcopy(arguments["arguments"])
                state.operation_ledger = upsert(state.operation_ledger, ledger_entry)
                if not await self._checkpoint(state, memory_turn):
                    raise SkillSubmissionRejected(503, "TASK_CHECKPOINT_FAILED",
                                                   "操作账本未能保存，本次 Skill 没有提交到执行器。")
                options = {"expected_context": state.node_context} if state.node_context else {}
                if work_root is not None:
                    options["continuation"] = work_recovery.value(work_root).model_dump()
                if haul_root is not None:
                    options["continuation"] = source_haul_progress.progress_value(haul_root).model_dump()
                self._progress.phase(request.player, state, "executing", kind="skill", name=skill_name)
                state.request_id = None
                state.executing = True
                state.obstacle = None
                submitted = await self.skill_manager.submit(skill_request, **options)
                execution_id = submitted["execution_id"]
                state.skill_execution_id = execution_id
                ledger_entry = settle_operation(ledger_entry, "submitted", {
                    "success": False, "data": {"status": submitted.get("status")}, "error": submitted.get("error")
                }, execution_id=execution_id)
                state.operation_ledger = upsert(state.operation_ledger, ledger_entry)
                await self._checkpoint(state, memory_turn)
                result_view = submitted
                # 从类型上判断接口，避免测试替身/动态对象的 AsyncMock 属性被误当成真实等待器。
                wait_view = getattr(type(self.skill_manager), "wait_view", None)
                if callable(wait_view):
                    # 不能只看 completed：Skill 的验证先写终态，TaskManager
                    # 随后才释放 Node 租约；必须等清理完成再交给模型下一步。
                    result_view = await self.skill_manager.wait_view(execution_id, request.player)
                else:
                    # 兼容旧的测试替身/外部 SkillManager 实现。
                    while result_view["status"] in {"pending", "running"}:
                        await asyncio.sleep(0.05)
                        result_view = self.skill_manager.view(execution_id, request.player)
                state.skill_execution_id = None
                state.executing = False
                logger.info(
                    "[Skills] 执行结算 internal_calls=%d internal_limit=%d round_calls=%d round_limit=%d",
                    result_view.get("calls", 0), skill_request.max_tool_calls,
                    state.tool_calls, self.settings.task_max_tool_calls,
                )
                result = {
                    "success": result_view["success"], "tool": "execute_skill",
                    "data": {key: result_view.get(key) for key in
                              ("execution_id", "skill", "status", "data", "verification", "calls", "steps")},
                    "error": result_view.get("error"),
                }
                ledger_status = ("unknown" if unknown_effects(result) else
                                 "completed" if result.get("success") is True else "failed")
                settled_entry = settle_operation(ledger_entry, ledger_status, result, execution_id=execution_id,
                    building_supplies=(state.evidence.goal.required_skill == "build_house"
                                       and not state.evidence.goal.verify_inventory))
                if work_root is not None:
                    contract = work_recovery.capture(result, skill_args, work_recovery.value(work_root))
                    if contract is None or contract["state"] == "inspect":
                        settled_entry["status"] = "unknown"
                        settled_entry["evidence"]["requires_inspection"] = True
                    else:
                        updated_root = copy.deepcopy(work_root)
                        updated_root["work_progress"] = contract
                        state.operation_ledger = upsert(state.operation_ledger, updated_root)
                if skill_name in work_recovery.WORK_SKILLS and settled_entry.get("status") == "unknown":
                    state.effects_unsettled = True
                if haul_root is not None and ledger_status != "unknown":
                    receipt = source_haul_progress.receipt(result, skill_args, source_haul_progress.progress_value(haul_root).model_dump())
                    if receipt is not None:
                        settled_entry["source_haul_receipt"] = receipt
                if (skill_name == "deposit_items" and ledger_status == "failed"
                        and not ((settled_entry.get("deposit_receipt") and
                                  (deposit_root is not None or deposit_progress.has_deposit_progress(settled_entry)))
                                 or (settled_entry.get("source_haul_receipt") and
                                     (haul_root is not None or source_haul_progress.has_progress(settled_entry))))
                        and ((skill_args.get("mode", "receive") != "inventory"
                              and (result.get("error") or {}).get("code") == "DEPOSIT_INCOMPLETE")
                             or any(step.get("tool") == "transfer_item" and (step.get("result") or {}).get("success") is True
                                    for step in result["data"].get("steps") or [] if isinstance(step, dict)))):
                    settled_entry["status"] = "unknown"
                    settled_entry["evidence"]["requires_inspection"] = True
                    state.effects_unsettled = True
                if (skill_name == "withdraw_items" and ledger_status == "failed"
                        and (result.get("error") or {}).get("code") == "ITEMS_INSUFFICIENT"
                        and (not settled_entry.get("withdrawal_receipt")
                             or withdrawal_root is None and not has_withdrawal_progress(settled_entry))
                        and any(step.get("tool") == "transfer_item" and (step.get("result") or {}).get("success") is True
                                for step in result["data"].get("steps") or [] if isinstance(step, dict))):
                    settled_entry["status"] = "unknown"
                    settled_entry["evidence"]["requires_inspection"] = True
                    state.effects_unsettled = True
                state.operation_ledger = upsert(state.operation_ledger, settled_entry)
                if skill_name == "chop_tree" and not state.evidence.collection_required(state.goal_text):
                    work_recovery.reconcile_log_searches(state.operation_ledger, settled_entry, state.plan)
                if haul_root is not None and ledger_status != "unknown":
                    receipt = settled_entry.get("source_haul_receipt")
                    if receipt is not None:
                        try:
                            updated_root = copy.deepcopy(haul_root)
                            updated_root["source_haul_progress"] = source_haul_progress.advance_progress(
                                source_haul_progress.progress_value(haul_root), receipt, ledger_entry["operation_id"])
                            state.operation_ledger = upsert(state.operation_ledger, updated_root)
                        except ProgressError:
                            receipt = None
                    if receipt is None:
                        settled_entry["status"] = "unknown"
                        settled_entry["evidence"]["requires_inspection"] = True
                        state.operation_ledger = upsert(state.operation_ledger, settled_entry)
                        state.effects_unsettled = True
                if settled_entry.get("source_haul_receipt") is not None:
                    receipt = settled_entry["source_haul_receipt"]
                    settled_entry["source_haul_receipt"] = {key: receipt[key] for key in ("dimension", "source_id", "targets")}
                    state.operation_ledger = upsert(state.operation_ledger, settled_entry)
                if deposit_root is not None and ledger_status != "unknown":
                    receipt = settled_entry.get("deposit_receipt")
                    if receipt is not None:
                        try:
                            updated_root = copy.deepcopy(deposit_root)
                            updated_root["deposit_progress"] = deposit_progress.advance_progress(
                                deposit_progress.progress_value(deposit_root), receipt, ledger_entry["operation_id"])
                            state.operation_ledger = upsert(state.operation_ledger, updated_root)
                        except ProgressError:
                            receipt = None
                    if receipt is None:
                        settled_entry["status"] = "unknown"
                        settled_entry["evidence"]["requires_inspection"] = True
                        state.operation_ledger = upsert(state.operation_ledger, settled_entry)
                        state.effects_unsettled = True
                if settled_entry.get("deposit_receipt") is not None:
                    receipt = settled_entry["deposit_receipt"]
                    settled_entry["deposit_receipt"] = {key: receipt[key] for key in ("dimension", "targets")}
                    state.operation_ledger = upsert(state.operation_ledger, settled_entry)
                if withdrawal_root is not None and ledger_status != "unknown":
                    receipt = settled_entry.get("withdrawal_receipt")
                    if receipt is not None:
                        try:
                            updated_root = copy.deepcopy(withdrawal_root)
                            updated_root["withdrawal_progress"] = advance_progress(
                                progress_value(withdrawal_root), receipt, ledger_entry["operation_id"])
                            state.operation_ledger = upsert(state.operation_ledger, updated_root)
                        except ProgressError:
                            receipt = None
                    if receipt is None:
                        settled_entry["status"] = "unknown"
                        settled_entry["evidence"]["requires_inspection"] = True
                        state.operation_ledger = upsert(state.operation_ledger, settled_entry)
                        state.effects_unsettled = True
                if settled_entry.get("withdrawal_receipt") is not None:
                    # Full before/after maps were used above; retain one
                    # baseline on the root and bounded per-attempt totals.
                    receipt = settled_entry["withdrawal_receipt"]
                    settled_entry["withdrawal_receipt"] = {key: receipt[key] for key in ("dimension", "targets")}
                    # When this attempt is the root, upsert its newly created
                    # progress; otherwise only replace the attempt summary.
                    state.operation_ledger = upsert(state.operation_ledger, settled_entry)
            except LLMError as error:
                rejected_before_execution = isinstance(error, SkillSubmissionRejected) and not state.skill_execution_id
                if rejected_before_execution:
                    logger.info("[Skills] 提交前拒绝，未执行 skill=%s code=%s",
                                diagnostics.safe_text(skill_name, (self.settings.llm_api_key,), 120), error.code)
                else:
                    state.effects_unsettled |= state.executing or bool(state.skill_execution_id)
                    state.uncertain.add(fingerprint)
                    if isinstance(skill_name, str):
                        state.blocked_skills[skill_name] = error.code
                if state.skill_execution_id:
                    await self._cancel(state, request.player)
                result = self._failure("execute_skill", error.code, error.message)
                if ledger_entry is not None:
                    state.operation_ledger = upsert(state.operation_ledger,
                        settle_operation(ledger_entry, "rejected" if rejected_before_execution else "unknown", result,
                                         execution_id=state.skill_execution_id))
                state.executing = False
            except asyncio.CancelledError:
                if ledger_entry is not None:
                    state.operation_ledger = upsert(state.operation_ledger,
                        settle_operation(ledger_entry, "unknown",
                                         self._failure("execute_skill", "CANCELLED", "结果待核对。"),
                                         execution_id=state.skill_execution_id))
                    state.effects_unsettled = True
                    await self._checkpoint(state, memory_turn)
                raise
            except Exception as error:
                state.effects_unsettled |= state.executing or bool(state.skill_execution_id)
                if state.skill_execution_id:
                    await self._cancel(state, request.player)
                logger.warning("[Runtime] Skill 执行异常 skill=%s error=%s",
                               arguments.get("skill", "-"), type(error).__name__)
                result = self._failure("execute_skill", "SKILL_EXECUTION_FAILED", "Skill 执行异常。")
                if ledger_entry is not None:
                    state.operation_ledger = upsert(state.operation_ledger,
                        settle_operation(ledger_entry, "unknown", result, execution_id=state.skill_execution_id))
                state.executing = False
            if ledger_entry is None and result.get("error", {}).get("code") in {
                    "CALL_LIMIT", "TARGET_ABANDONED", "UNCONFIRMED_RESULT", "CRAFT_ALREADY_CONFIRMED",
                    "REPEATED_FAILURE", "BOT_NOT_READY", "UNCERTAIN_SKILL_RETRY_BLOCKED",
                    "SKILLS_NOT_CONFIGURED", "CLARIFICATION_REQUIRED"}:
                # Guard refusals are recorded too, without claiming a dispatch occurred.
                guard_id = f"guard-{uuid.uuid4().hex}"
                guard = begin_operation(guard_id, "skill", str(skill_name or "unknown"),
                                        arguments.get("arguments") if isinstance(arguments.get("arguments"), dict) else {},
                                        call_id=call.id)
                state.operation_ledger = upsert(state.operation_ledger,
                                                settle_operation(guard, "rejected", result))
            await self._checkpoint(state, memory_turn)
        state.access.observe_skill(fingerprint, result)
        # A declined duplicate is neither new evidence nor a failed game action.
        if not duplicate_craft:
            state.evidence.observe("execute_skill", result, True)
        await self._record_tool_result(memory_turn, call.id, "execute_skill", result)
        messages.append({"role": "assistant", "content": None, "tool_calls": payload})
        messages.append({"role": "tool", "tool_call_id": call.id,
                         "content": json.dumps(skill_observation(result), ensure_ascii=False)})
        if work_root is not None:
            root = next(e for e in state.operation_ledger if e.get("operation_id") == work_root["operation_id"])
            progress = work_recovery.value(root)
            messages.append({"role": "user", "content": "[固定目标续做] " + json.dumps({
                "skill": progress.skill, "item": progress.item_name, "state": progress.state,
                "target_total": progress.arguments.get("count")}, ensure_ascii=False) +
                "。本次沿用原目标和累计现场，不能更改原授权或用一小批成功替代整体核验。"})
        if haul_root is not None:
            root = next(entry for entry in state.operation_ledger if entry.get("operation_id") == haul_root["operation_id"])
            messages.append({"role": "user", "content": "[源箱搬运累计已确认] " +
                json.dumps(source_haul_progress.summary(source_haul_progress.progress_value(root)), ensure_ascii=False) +
                "。acquired表示已从原源箱取出，held表示手中货物；只有deposited达到原授权总量才完成搬运。"})
        if deposit_root is not None:
            root = next(entry for entry in state.operation_ledger if entry.get("operation_id") == deposit_root["operation_id"])
            messages.append({"role": "user", "content": "[入库累计已确认数量] " +
                             json.dumps(deposit_progress.summary(deposit_progress.progress_value(root)), ensure_ascii=False) +
                             "。本批成功不表示原目标已全部完成；还须核对原清单总量，不要动用保留物品。"})
        if withdrawal_root is not None:
            root = next(entry for entry in state.operation_ledger if entry.get("operation_id") == withdrawal_root["operation_id"])
            messages.append({"role": "user", "content": "[出库累计已确认数量] " +
                             json.dumps(withdrawal_summary(progress_value(root)), ensure_ascii=False) +
                             "。本次Skill仅处理换算后的剩余请求；整体完成仍按原授权总量核对。"})
        earlier_unknown = bool(state.effects_unsettled or state.uncertain or state.blocked_skills
                               or state.pending or state.pending_request or state.skill_execution_id or state.executing
                               or any(e.get("operation_id") != current_operation_id
                                      for e in unresolved(state.operation_ledger)))
        detour = False
        if skill_name == "gather_resource" and (result.get("error") or {}).get("code") == "CALL_LIMIT":
            entry = next((e for e in state.operation_ledger if e.get("operation_id") == current_operation_id
                          and work_recovery.active(e)), None)
            detour = work_recovery.can_detour(entry, state.access.blocked)
        await self._observe(state, result, "execute_skill", fingerprint, detour=detour)
        if not earlier_unknown and skill_name == "craft_item" and unknown_effects(result):
            try:
                current = await self.client.request("GET", "/api/world")
                confirmation = confirm_returned_craft(result, current)
            except LLMError:
                confirmation = None
            if confirmation:
                state.operation_ledger = [reconcile_craft(entry, confirmation, preserve_skill_failure=True)
                                          for entry in state.operation_ledger]
                state.effects_unsettled = False
                state.uncertain.discard(fingerprint)
                state.blocked_skills.pop("craft_item", None)
                state.evidence.last_failure = False
                self._record_craft_confirmation(state, messages, confirmation)
        if state.plan:
            data = result.get("data") or {}
            details = data.get("data") or {}
            previously_done = {s.step_id for s in state.plan.steps if s.status == "done"}
            withdrawal_pending = any(has_withdrawal_progress(entry)
                and any(target.taken < target.requested for target in progress_value(entry).targets)
                for entry in state.operation_ledger)
            deposit_pending = any(deposit_progress.has_deposit_progress(entry)
                and any(target.deposited < target.requested for target in deposit_progress.progress_value(entry).targets)
                for entry in state.operation_ledger)
            work_pending = any(work_recovery.active(e) and work_recovery.value(e).state != "completed" for e in state.operation_ledger)
            haul_pending = any(source_haul_progress.has_progress(entry)
                and any(t.deposited < t.requested for t in source_haul_progress.progress_value(entry).targets)
                for entry in state.operation_ledger)
            if not (skill_name in work_recovery.WORK_SKILLS and work_pending) and (skill_name != "withdraw_items" or not withdrawal_pending) and (skill_name != "deposit_items" or not (deposit_pending or haul_pending)):
                record_step(state.plan, result)
            newly_verified = {s.step_id for s in state.plan.steps
                              if s.status == "done" and s.step_id not in previously_done}
            state.verified_step_ids.update(newly_verified)
            for step in state.plan.steps:
                if step.step_id in newly_verified:
                    receipt = capture_inventory_step(step, state.plan_version, result)
                    if receipt is not None:
                        state.step_receipts[step.step_id] = receipt
            for step_id in sorted(newly_verified):
                logger.info("[Runtime] 步骤已核验 task_id=%s step_id=%s verified=%d/%d",
                            state.task_id, step_id, len(state.verified_step_ids), len(state.plan.steps))
            state.route_history.append({"skill": data.get("skill") or str(arguments.get("skill"))[:64], "status": data.get("status"),
                                        "item": details.get("item_name"), "error": (result.get("error") or {}).get("code"),
                                        "verified": (data.get("verification") or {}).get("verified") is True})
            await self._checkpoint(state, memory_turn)
        if note := prospect_return_note(result, state.plan):
            messages.append({"role": "user", "content": note})
        envelope = result.get("data") or {}
        details = envelope.get("data") or {}
        goal = state.evidence.goal
        if (skill_name == "craft_item" and result.get("success") is True
                and envelope.get("status") == "completed" and (envelope.get("verification") or {}).get("verified") is True
                and goal.kind == "inventory" and goal.required_skill == "craft_item"
                and all(c.item in state.evidence.verified_crafts for c in goal.verify_inventory)
                and state.evidence.check(state.goal_text, envelope["verification"].get("after")) is None):
            messages.append({"role": "user", "content": "本轮所有成品均已制作并核对背包数量。计划中未标记的步骤不代表缺货，"
                             "不要重复合成。若无其他要求，下一次单独调用 finish_task 汇报。"})
        if (arguments.get("skill") in {"craft_item", "smelt_item"}
                and envelope.get("status") == "failed" and details.get("awaiting_player") is True):
            missing = details.get("missing_items") or []
            names = [f"{item['name']} × {item['missing']}" for item in missing[:8]
                     if isinstance(item, dict) and isinstance(item.get("name"), str)
                     and type(item.get("missing")) is int and item["missing"] > 0]
            shortage = "、".join(names) or "所需材料或工作方块"
            note = "已取出的材料留在背包里。" if details.get("supplied_items") else ""
            if details.get("input_submitted_count", 0):
                note = "已有部分原料投入熔炉，没有撤回。"
            return f"这次检查后还缺 {shortage}。{note}我先停下来等你，能帮我补一下吗？"
        return None

    async def _work_observation(self, progress, player: str, generation, context) -> dict | None:
        if progress.skill == "gather_resource":
            return None
        if progress.skill == "chop_tree":
            tree = progress.data["tree"]
            tool, args = "inspect_tree", {"root_position": tree["root"], "block_name": tree["blockName"], "height": tree["height"]}
        else:
            tool, args = "inspect_excavation_region", {"bounds": progress.data["bounds"], "block_name": progress.data["seed"]["name"]}
        raw = await self.client.execute(tool, args, player, f"work-check-{uuid.uuid4().hex}", generation,
                                        **({"context": context} if context else {}))
        if raw.get("success") is not True or raw.get("error") or (raw.get("data") or {}).get("status", "completed") != "completed":
            raise ProgressError("WORK_SCOPE_UNAVAILABLE")
        return raw["data"]

    async def _recheck_work(self, request, state, messages, snapshot, generation, *, fresh_placements=None) -> None:
        for entry in state.operation_ledger:
            if not work_recovery.active(entry):
                continue
            try:
                progress = work_recovery.value(entry)
                if progress.state == "inspect":
                    raise ProgressError("WORK_INSPECTION_REQUIRED")
                if progress.state == "partial":
                    work_recovery.check_inventory(progress, snapshot)
                else:
                    observed = await self._work_observation(progress, request.player, generation, state.node_context)
                    if work_recovery.verify_completed(progress, snapshot, observed):
                        state.evidence.actions.add(progress.skill)
                        state.evidence.verified_skills.add(progress.skill)
                        state.evidence.observed = True
                logger.info("[Runtime] 剩余工作核验 task_id=%s skill=%s state=%s item=%s target=%s", state.task_id,
                            progress.skill, progress.state, progress.item_name, progress.arguments.get("count"))
                messages.append({"role": "user", "content": "[固定目标恢复] " + json.dumps({
                    "skill": progress.skill, "state": progress.state, "arguments": progress.arguments,
                    "current_count": inventory_counts(snapshot).get(progress.item_name, 0)}, ensure_ascii=False) +
                    "。completed表示历史已核验，不可重复执行；partial必须沿用原数量、原树/原矿脉。"
                    "数量为背包总数，不扣成新的count。程序核对现场后只执行剩余工作，不重放旧请求；"
                    "垫块未回收或结果未知时必须停下要求核对。"})
            except (ProgressError, LLMError, KeyError, TypeError, ValueError):
                raise LLMError(409, "RESUME_INSPECTION_REQUIRED", "原采集/矿脉/砍树的现场或库存无法核对，请先检查剩余工作。") from None
        for entry in state.operation_ledger:
            if entry.get("world_effect") and entry.get("world_retired") is not True:
                effect = entry["world_effect"]
                if entry.get("operation_id") in (fresh_placements or set()):
                    state.evidence.actions.add("place_block")
                    state.evidence.observed = True
                    continue
                raw = await self.client.execute("inspect_block", {"position": effect["position"]}, request.player,
                    f"building-check-{uuid.uuid4().hex}", generation, **({"context": state.node_context} if state.node_context else {}))
                data = raw.get("data") or {}
                if (raw.get("success") is True and not raw.get("error") and data.get("status", "completed") == "completed"
                        and data.get("position") == effect["position"] and data.get("name") == effect["name"]):
                    state.evidence.actions.add("place_block")
                    state.evidence.observed = True
                    logger.info("[Runtime] 建造位置核验 task_id=%s operation=%s verified=True", state.task_id, entry["operation_id"])
                else:
                    raise LLMError(409, "RESUME_INSPECTION_REQUIRED", "原已放置方块发生变化或无法读取，请先核对建造现场。")

    async def _work_admission(self, request, state, skill, arguments) -> tuple:
        # New tasks retain the existing selection logging and validation path.
        # Recovery checks apply only when this task actually has prior work.
        if not any(work_recovery.active(e) or (e.get("kind") == "skill" and e.get("name") == skill
                   and e.get("status") == "completed" and e.get("work_retired") is not True)
                   for e in state.operation_ledger):
            return None, None
        args = work_recovery.parameters(skill, arguments)
        for entry in state.operation_ledger:
            if (entry.get("kind") == "skill" and entry.get("name") == skill and entry.get("status") == "completed"
                    and entry.get("work_retired") is not True and isinstance(entry.get("arguments"), dict)):
                try:
                    if work_recovery.parameters(skill, entry["arguments"]) == args:
                        raise ProgressError("WORK_ALREADY_CONFIRMED")
                except (KeyError, TypeError, ValueError):
                    pass
        roots = [e for e in state.operation_ledger if work_recovery.active(e)]
        if not roots:
            return None, None
        if state.effects_unsettled or unresolved(state.operation_ledger) or state.executing or state.skill_execution_id:
            raise ProgressError("WORK_INSPECTION_REQUIRED")
        candidates = []
        for entry in roots:
            progress = work_recovery.value(entry)
            if skill == "chop_tree":
                if progress.skill != skill:
                    continue
                explicit = args.get("root_position")
                if explicit and explicit != progress.arguments.get("root_position") and progress.state == "completed":
                    continue
                candidates.append((entry, progress))
            else:
                query = args["resource"]
                aliases = {progress.item_name, (entry.get("arguments") or {}).get("resource")}
                canonical = query
                if query not in aliases:
                    raw = await self.client.execute("resolve_resource", {"query": query, "kind": "item"}, request.player,
                        f"work-resolve-{uuid.uuid4().hex}", (state.node_context or {}).get("generation", self._active.get(request.player.lower())),
                        **({"context": state.node_context} if state.node_context else {}))
                    data = raw.get("data") or {}
                    choices = data.get("candidates") or []
                    if (raw.get("success") is not True or raw.get("error") or data.get("ambiguous") is not False
                            or len(choices) != 1 or choices[0].get("kind") != "item"):
                        raise ProgressError("WORK_TARGET_CHANGED")
                    canonical = choices[0]["name"]
                else:
                    canonical = progress.item_name
                if canonical == progress.item_name:
                    if skill != progress.skill:
                        # 已核验的开荒砍树和后续按量补材料是两个独立目标。
                        # 原树进度保留；不能借此解锁固定树根、未完成任务或清障。
                        if (skill == "gather_resource" and progress.skill == "chop_tree"
                                and progress.state == "completed" and entry.get("status") == "completed"
                                and (entry.get("arguments") or {}).get("explore") is True
                                and not entry["arguments"].get("root_position")
                                and state.evidence.goal.required_skill in {"craft_item", "build_house"}
                                and args["allow_clearing"] is False and not args["explore"]
                                and not args.get("block_name")):
                            continue
                        raise ProgressError("WORK_USE_ORIGINAL_SKILL")
                    explicit = args.get("seed_position")
                    if explicit and explicit != progress.arguments.get("seed_position") and progress.state == "completed":
                        continue
                    args["resource"] = canonical
                    candidates.append((entry, progress))
                elif progress.state == "partial" and progress.skill == skill:
                    raise ProgressError("WORK_TARGET_CHANGED")
        if not candidates:
            return None, None
        if len(candidates) != 1:
            raise ProgressError("WORK_TARGET_AMBIGUOUS")
        entry, progress = candidates[0]
        effective = work_recovery.continuation_arguments(progress, args)
        work_recovery.check_inventory(progress, await self.client.request("GET", "/api/world"))
        logger.info("[Runtime] 固定目标续做 root=%s skill=%s target=%s", entry["operation_id"], skill, effective.get("count"))
        return effective, copy.deepcopy(entry)

    async def _source_haul_admission(self, request: MessageRequest, state: RuntimeState, arguments: dict) -> tuple:
        from skills.deposit_items import DepositParameters
        if state.effects_unsettled or unresolved(state.operation_ledger) or state.executing or state.skill_execution_id:
            raise ProgressError("HAUL_PROGRESS_UNVERIFIABLE")
        try:
            parameters = DepositParameters.model_validate(arguments)
        except ValueError:
            raise ProgressError("INVALID_SKILL_ARGUMENT") from None
        roots = [entry for entry in state.operation_ledger if source_haul_progress.has_progress(entry)]
        if len(roots) != 1 or any(deposit_progress.has_deposit_progress(entry) for entry in state.operation_ledger):
            raise ProgressError("HAUL_TARGET_CHANGED")
        root = roots[0]
        value = source_haul_progress.progress_value(root)
        if parameters.mode != "container":
            raise ProgressError("HAUL_MODE_CHANGED")
        aliases = {alias: t.item_name for t in value.targets for alias in (t.item_name, t.query)}
        canonical = []
        for item in parameters.items:
            name = aliases.get(item.item_name)
            if name is None:
                try:
                    raw = await self.client.execute("resolve_resource", {"query": item.item_name, "kind": "item"},
                        request.player, f"haul-resolve-{uuid.uuid4().hex}",
                        (state.node_context or {}).get("generation", self._active.get(request.player.lower())),
                        **({"context": state.node_context} if state.node_context else {}))
                    data = raw.get("data") or {}
                    candidates = data.get("candidates") or []
                    if (raw.get("success") is not True or raw.get("error") is not None
                            or data.get("status", "completed") != "completed" or data.get("ambiguous") is not False
                            or len(candidates) != 1 or candidates[0].get("kind") != "item"
                            or not isinstance(candidates[0].get("name"), str)):
                        raise ProgressError("HAUL_TARGET_CHANGED")
                    name = candidates[0]["name"]
                except (LLMError, TypeError, ValueError, KeyError, AttributeError):
                    raise ProgressError("HAUL_PROGRESS_UNAVAILABLE") from None
            canonical.append(name)
        effective = source_haul_progress.continuation_arguments(value, arguments, canonical)
        try:
            source_haul_progress.check_inventory(value, await self.client.request("GET", "/api/world"))
        except LLMError:
            raise ProgressError("HAUL_PROGRESS_UNAVAILABLE") from None
        logger.info("[Runtime] 源箱搬运续做 root=%s source=%s items=%s", root["operation_id"], value.source_id,
                    json.dumps(source_haul_progress.summary(value), ensure_ascii=False))
        return effective, copy.deepcopy(root)

    async def _deposit_admission(self, request: MessageRequest, state: RuntimeState, arguments: dict) -> tuple:
        """Keep inventory-mode deposits within the original explicit list."""
        from skills.deposit_items import DepositParameters
        if state.effects_unsettled or unresolved(state.operation_ledger) or state.executing or state.skill_execution_id:
            raise ProgressError("DEPOSIT_PROGRESS_UNVERIFIABLE")
        try:
            parameters = DepositParameters.model_validate(arguments)
        except ValueError:
            raise ProgressError("INVALID_SKILL_ARGUMENT") from None
        roots = [(entry, deposit_progress.progress_value(entry)) for entry in state.operation_ledger
                 if deposit_progress.has_deposit_progress(entry)]
        if parameters.mode == "receive":
            if len(roots) != 1 or roots[0][1].reception is None:
                raise ProgressError("DEPOSIT_MODE_CHANGED")
            # A repeated model choice is still the same closed batch, never a
            # fresh invitation/wait window. No context is exposed in HTTP Schema.
            arguments = {**parameters.model_dump(), "mode": "inventory", "items": (
                [item.model_dump() for item in parameters.items] or
                [{"item_name": t.item_name, "count": t.requested} for t in roots[0][1].targets])}
            parameters = DepositParameters.model_validate(arguments)
        if parameters.mode != "inventory":
            raise ProgressError("DEPOSIT_MODE_CHANGED")
        aliases = {alias: target.item_name for _, value in roots for target in value.targets
                   for alias in (target.item_name, target.query)}
        names = []
        for item in parameters.items:
            name = aliases.get(item.item_name)
            if name is None:
                try:
                    raw = await self.client.execute("resolve_resource", {"query": item.item_name, "kind": "item"},
                        request.player, f"deposit-resolve-{uuid.uuid4().hex}",
                        (state.node_context or {}).get("generation", self._active.get(request.player.lower())),
                        **({"context": state.node_context} if state.node_context else {}))
                    data = raw.get("data") or {}
                    candidates = data.get("candidates") or []
                    if (raw.get("success") is not True or raw.get("error") is not None
                            or data.get("status", "completed") != "completed" or data.get("ambiguous") is not False
                            or len(candidates) != 1 or candidates[0].get("kind") != "item"
                            or not isinstance(candidates[0].get("name"), str)):
                        raise ProgressError("DEPOSIT_TARGET_CHANGED")
                    name = candidates[0]["name"]
                except (LLMError, TypeError, ValueError, KeyError, AttributeError):
                    raise ProgressError("DEPOSIT_PROGRESS_UNAVAILABLE") from None
            names.append(name)
        matched = [(entry, value) for entry, value in roots if set(names) & {target.item_name for target in value.targets}]
        if len(matched) != 1:
            raise ProgressError("DEPOSIT_TARGET_CHANGED")
        entry, value = matched[0]
        try:
            deposit_progress.check_inventory(value, await self.client.request("GET", "/api/world"))
        except LLMError:
            raise ProgressError("DEPOSIT_PROGRESS_UNAVAILABLE") from None
        effective = deposit_progress.remaining_arguments(value, arguments, names)
        logger.info("[Runtime] 入库续做 root=%s effective=%s", entry["operation_id"], json.dumps(effective["items"], ensure_ascii=False))
        if value.reception is not None:
            logger.info("[Runtime] 接收入库续做 root=%s effective=%s", entry["operation_id"], json.dumps(effective["items"], ensure_ascii=False))
        return effective, copy.deepcopy(entry)

    async def _withdrawal_admission(self, request: MessageRequest, state: RuntimeState, arguments: dict) -> tuple:
        """Use the original authorization; normalize only proven remaining amounts."""
        from skills.withdraw_items import WithdrawParameters
        if state.effects_unsettled or unresolved(state.operation_ledger) or state.executing or state.skill_execution_id:
            raise ProgressError("WITHDRAW_PROGRESS_UNVERIFIABLE")
        try:
            parameters = WithdrawParameters.model_validate(arguments)
        except ValueError:
            raise ProgressError("INVALID_SKILL_ARGUMENT") from None
        roots = [(entry, progress_value(entry)) for entry in state.operation_ledger if has_withdrawal_progress(entry)]
        aliases = {alias: target.item_name for _, value in roots for target in value.targets
                   for alias in (target.item_name, target.query)}
        names = []
        for item in parameters.items:
            name = aliases.get(item.item_name)
            if name is None:
                try:
                    raw = await self.client.execute("resolve_resource", {"query": item.item_name, "kind": "item"},
                        request.player, f"withdraw-resolve-{uuid.uuid4().hex}",
                        (state.node_context or {}).get("generation", self._active.get(request.player.lower())),
                        **({"context": state.node_context} if state.node_context else {}))
                    data = raw.get("data") or {}
                    candidates = data.get("candidates") or []
                    if (raw.get("success") is not True or raw.get("error") is not None
                            or data.get("status", "completed") != "completed"
                            or data.get("ambiguous") is not False or len(candidates) != 1
                            or candidates[0].get("kind") != "item" or not isinstance(candidates[0].get("name"), str)):
                        raise ProgressError("WITHDRAW_TARGET_CHANGED")
                    name = candidates[0]["name"]
                except (LLMError, TypeError, ValueError, KeyError, AttributeError):
                    raise ProgressError("WITHDRAW_PROGRESS_UNAVAILABLE") from None
            names.append(name)
        matched = [(entry, value) for entry, value in roots if set(names) & {target.item_name for target in value.targets}]
        if not matched and all(all(target.taken == target.requested for target in value.targets) for _, value in roots):
            return None, None
        if len(matched) != 1:
            raise ProgressError("WITHDRAW_TARGET_CHANGED")
        entry, value = matched[0]
        try:
            check_withdrawal_inventory(value, await self.client.request("GET", "/api/world"))
        except LLMError:
            raise ProgressError("WITHDRAW_PROGRESS_UNAVAILABLE") from None
        effective = remaining_arguments(value, arguments, names)
        logger.info("[Runtime] 出库续做 root=%s effective=%s", entry["operation_id"], json.dumps(effective["items"], ensure_ascii=False))
        return effective, copy.deepcopy(entry)

    @staticmethod
    def _explicit_container_registration(message: str) -> bool:
        """Container scan writes persistent memory and needs explicit user intent."""
        if not isinstance(message, str):
            return False
        return bool(re.search(
            r"(?<!已)(?:登记|记住|记录)(?:一下|下|好)?(?:附近|周围|这些|所有)?(?:的)?(?:箱子|箱|容器)|"
            r"(?:扫描|盘点)(?:一下|下)?(?:附近|周围|这些|所有)?(?:的)?(?:箱子|箱|容器)|"
            r"(?:看看|查看|检查).{0,10}(?:箱子|箱|容器).{0,8}(?:分类|分别存|用途)|"
            r"箱子分类|箱子分别存放什么",
            message,
        ))

    @staticmethod
    def _outcome_note(name: str, result: dict) -> str | None:
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        confirmed = result.get("success") is True and data.get("status") == "completed"
        if name == "sort_container" and not (confirmed and data.get("verified") is True):
            return "sort_container未确认整理完成，不能声称箱子已经整理好或整整齐齐。主任务若已核验完成可如实汇报，但须区分附加整理的失败或未确认。"
        if name == "drop_item":
            if not confirmed or not isinstance(data.get("dropped"), (int, float)) or data["dropped"] <= 0:
                return "drop_item未确认抛出物品，不能声称已经丢出、递交或玩家已收到；读取背包实际状态后汇报。"
            if data.get("deliveryConfirmed") is not True:
                return "drop_item只确认抛出，不证明玩家已拾取或收到，回复必须区分。"
        return None

    async def _observe(self, state: RuntimeState, result: dict,
                       name: str, fingerprint: str, *, detour: bool = False) -> None:
        self._progress.observe(state.player, state, name, result)
        self._progress.phase(state.player, state, "thinking")
        has_unknown = unknown_effects(result)
        state.effects_unsettled |= has_unknown
        success = result.get("success") is True
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        status = data.get("status")
        failed = has_unknown or not success or status in ("uncertain", "failed", "cancelled", "finished_unverified")
        if status == "pending":
            state.pending = True
        else:
            state.pending = state.pending_request is not None
        # Keep the underlying cause across read-only checks and guard rejections.
        # A new action, a verified recovery or a new instruction supersedes it.
        if has_unknown or state.pending:
            state.obstacle = None
            state.obstacle_hint_pending = has_unknown
        elif failed:
            negative_search = (data.get("skill") == "explore_and_find" and state.evidence.goal.kind == "query"
                               and not state.evidence.last_failure)
            obstacle = None if negative_search else obstacle_for(name, result, detour=detour)
            if obstacle or data.get("skill"):
                state.obstacle = obstacle
                state.obstacle_hint_pending = obstacle is not None
        elif name in state.mutating_tools or name in {"execute_skill", "get_movement_task", "goto_position"}:
            state.obstacle = None
            state.obstacle_hint_pending = False
        if failed:
            state.consecutive_errors += 1
            error = result.get("error") if isinstance(result.get("error"), dict) else {}
            code = str(error.get("code", "TOOL_FAILED"))
            if code in {"CLARIFICATION_REQUIRED", "INCOMPLETE_COORDINATES"}:
                state.stop_guard = "clarification"
            if has_unknown or status == "uncertain" or code in {"TOOL_API_TIMEOUT", "TIMEOUT", "UNCONFIRMED_REQUEST",
                                                  "NODE_UNAVAILABLE", "INVALID_TOOL_RESPONSE", "EXECUTION_FAILED"}:
                state.uncertain.add(fingerprint)
            if code == "BOT_NOT_READY":
                state.bot_unavailable = True
            if name == "execute_skill":
                skill_name = data.get("skill")
                if isinstance(skill_name, str) and (has_unknown or status == "uncertain" or code in {"TIMEOUT", "UNCONFIRMED_RESULT"}):
                    state.blocked_skills[skill_name] = code if code != "TOOL_FAILED" else str(status)
            if name == "goto_position" and code in ("NAVIGATION_FAILED", "TARGET_OCCUPIED"):
                state.navigation_failures += 1
                if state.navigation_failures >= 3 and not state.navigation_nudged:
                    state.navigation_nudged = True
                    state.navigation_nudge_pending = True
            key = (name, fingerprint, code)
            state.error_counts[key] = state.error_counts.get(key, 0) + 1
            failures = state.tool_failures.get(name, 0) + 1
            state.tool_failures[name] = failures
            if failures >= 3 and name not in state.tool_failure_nudged:
                state.tool_failure_nudged.add(name)
                state.tool_failure_nudge_pending.append(name)
            if state.consecutive_errors >= self.settings.task_max_consecutive_errors and not state.error_nudged:
                state.error_nudged = True
                state.error_nudge_pending = True
        else:
            state.consecutive_errors = 0
            state.error_nudged = False
            state.error_nudge_pending = False
            state.tool_failures.pop(name, None)
            # A read of unrelated state must not reset failed actions.
            state.error_counts = {k: n for k, n in state.error_counts.items() if k[:2] != (name, fingerprint)}

    async def _finish(self, request: MessageRequest, state: RuntimeState, messages: list[dict],
                      memory_turn: MemoryTurn | None, call: ToolCall, arguments: dict) -> dict | None:
        # A steering message that arrived while the tool batch was settling must
        # be seen before the model closes the turn.
        if await self._inject_steering(request, state, messages, memory_turn):
            return None
        try:
            finish = FinishArgs.model_validate(arguments)
        except Exception:
            result = self._failure("finish_task", "INVALID_ARGUMENT", "finish_task 参数无效。")
            await self._record_assistant(memory_turn, None, [call.model_dump()])
            await self._record_tool_result(memory_turn, call.id, "finish_task", result)
            messages.append({"role": "assistant", "content": None, "tool_calls": [call.model_dump()]})
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": json.dumps(result, ensure_ascii=False)})
            return None
        if finish.status == "completed":
            self._progress.phase(request.player, state, "verifying")
            evidence = state.evidence
            final = evidence.initial
            deposit_roots = [entry for entry in state.operation_ledger if deposit_progress.has_deposit_progress(entry)]
            haul_roots = [entry for entry in state.operation_ledger if source_haul_progress.has_progress(entry)]
            work_roots = [e for e in state.operation_ledger if work_recovery.active(e)]
            if evidence.goal.verify_inventory or evidence.goal.dimension or evidence.inferred or deposit_roots or haul_roots or work_roots:
                try:
                    final = await self.client.request("GET", "/api/world")
                except LLMError as error:
                    logger.warning("[Runtime] 终态快照不可用 code=%s", error.code)
                    final = {}
            withdrawal_pending = any(has_withdrawal_progress(entry)
                and any(target.taken < target.requested for target in progress_value(entry).targets)
                for entry in state.operation_ledger)
            deposit_pending = any(deposit_progress.has_deposit_progress(entry)
                and any(target.deposited < target.requested for target in deposit_progress.progress_value(entry).targets)
                for entry in state.operation_ledger)
            work_pending = any(work_recovery.active(e) and work_recovery.value(e).state != "completed" for e in state.operation_ledger)
            work_verified = True
            for entry in work_roots:
                progress = work_recovery.value(entry)
                if progress.skill == evidence.goal.required_skill and progress.state == "completed":
                    try:
                        observed = await self._work_observation(progress, request.player,
                            (state.node_context or {}).get("generation", self._active.get(request.player.lower())), state.node_context)
                        work_verified &= work_recovery.verify_completed(progress, final, observed)
                    except (LLMError, ProgressError, KeyError, TypeError, ValueError):
                        work_verified = False
            rejected = ("移动尚未完成。" if state.pending else
                        "原采集/矿脉/砍树还有尚未核验的剩余工作。" if work_pending else
                        "采集目标或原树/矿脉的最终现场尚未核验。" if not work_verified else
                        "原出库目标还有尚未取足的数量。" if withdrawal_pending else
                        "原入库目标还有尚未存完的数量。" if deposit_pending else
                        "原源箱搬运尚未完成或当前货物无法核对。" if any(not source_haul_progress.verify_completed_progress(
                            source_haul_progress.progress_value(entry), final) for entry in haul_roots) else
                        "原入库累计结果与当前背包无法核对。" if any(not deposit_progress.verify_completed_progress(
                            deposit_progress.progress_value(entry), final) for entry in deposit_roots)
                        else evidence.check(state.goal_text, final))
            if rejected:
                logger.warning("[Runtime] GOAL_NOT_VERIFIED steps=%d reason=%s", state.llm_steps, rejected)
                finish = FinishArgs(status="partial", summary=evidence.partial_summary(rejected),
                                    reason="verification_failed")
            elif evidence.removal_only and not evidence.goal.verify_inventory:
                state.last_text = None
                finish = FinishArgs(status="completed", summary="方块已挖掉，掉落物还没确认入包。")
            elif evidence.loading and "furnace_take_output" not in evidence.actions:
                state.last_text = None
                finish = FinishArgs(status="completed", summary="原料和燃料已放进炉子，还没确认成品入包。")
        # Close admission atomically with the final drain, including messages
        # received while the verification request was in flight.
        if await self._inject_steering(request, state, messages, memory_turn, seal=True):
            return None
        if finish.status == "completed" and state.needs_inspection:
            finish = FinishArgs(status="partial", summary="部分操作结果尚未确认，请先核对现场。", reason="unknown_result")
        reason = finish.reason or ("completed" if finish.status == "completed" else
                                   "waiting_player" if finish.status == "blocked" else "partial")
        # Completion is owned by verification, never by a conflicting reason.
        if finish.status != "completed" and reason == "completed":
            reason = "partial"
        if reason == "cancelled" and finish.status == "completed":
            finish = FinishArgs(status="partial", summary="已停止当前任务。", reason="cancelled")
        elif finish.status == "completed" and reason != "completed":
            finish = FinishArgs(status="partial", summary=finish.summary, reason=reason)
        if (finish.status != "completed" and not state.stop_guard and not state.bot_unavailable
                and reason in {"partial", "waiting_player", "budget", "tool_failure",
                               "verification_failed", "unknown_result"}):
            inspect = state.needs_inspection or reason == "unknown_result"
            if state.obstacle:
                summary = state.obstacle.assist(finish.summary, inspect=inspect)
                if not inspect and not finish.reason:
                    reason = "waiting_player"
                finish = finish.model_copy(update={"summary": summary})
            elif inspect and vague_stop(finish.summary):
                finish = finish.model_copy(update={"summary": inspection_request(state.blocked_skills)})
        self._stop_lifecycle(state, reason)
        if state.pending:
            await self._cancel(state, request.player)
        # A normal preflight can finish blocked without ever invoking a Skill.
        # Unknown results/disconnections are not a material-wait checkpoint.
        state.task_status = ("waiting_player" if state.lifecycle.state == "waiting_player" else
                             "cancelled" if state.lifecycle.state == "cancelled" else finish.status)
        await self._checkpoint(state, memory_turn)
        # The model often writes the natural player-facing line just before
        # calling finish_task, then repeats a technical summary in the tool.
        # For a completed task, prefer that last natural line; partial/blocked
        # results keep the explicit summary so nothing is overstated.
        source = state.last_text if finish.status == "completed" and state.last_text else finish.summary
        reply = redact(humanize_reply(source), self.settings.llm_api_key) or "好了。"
        await self._record_assistant(memory_turn, None, [call.model_dump()])
        result = {"success": True, "tool": "finish_task",
                  "data": {"status": finish.status, "summary": finish.summary}, "error": None}
        await self._record_tool_result(memory_turn, call.id, "finish_task", result)
        await self._record_assistant(memory_turn, reply, [])
        if memory_turn is not None:
            await self._end_memory(memory_turn, finish.status)
        logger.info("[Runtime] 完成任务 status=%s steps=%d tools=%d", finish.status,
                    state.llm_steps, state.tool_calls)
        return {"intent": "conversation", "arguments": {}, "reply": reply}

    async def _update_plan(self, request: MessageRequest, state: RuntimeState, messages: list[dict],
                           memory_turn: MemoryTurn | None, call: ToolCall, arguments: dict) -> bool:
        try:
            update = UpdatePlanArgs.model_validate(arguments)
            goal = update.goal or (state.plan.goal if state.plan else request.message)
            if any(s.skill and s.skill not in state.skill_names for s in update.steps):
                raise ValueError("unknown skill")
            outcome = state.evidence.goal
            if update.outcome and update.outcome != outcome:
                if not state.steered or (update.outcome.required_skill and update.outcome.required_skill not in state.skill_names):
                    raise ValueError("cannot replace original success criteria")
                outcome = update.outcome
            # Revisions describe remaining work, never model-certified progress.
            for step in update.steps:
                step.status = "pending"
            plan = PlanDecision(mode="plan", goal=goal, steps=update.steps, outcome=outcome)
        except ValidationError as error:
            result = self._failure("update_plan", "INVALID_ARGUMENT", "update_plan 参数无效。")
            result["error"]["message"] = (
                "计划字段结构不符合 Schema；每个步骤的 verify_inventory 只能是单个对象或省略，"
                "outcome.verify_inventory 才是对象列表。请按字段诊断修正。"
            )
            result["error"]["details"] = {"fields": plan_validation_errors(error)}
            await self._record_assistant(memory_turn, None, [call.model_dump()])
            await self._record_tool_result(memory_turn, call.id, "update_plan", result)
            messages.append({"role": "assistant", "content": None, "tool_calls": [call.model_dump()]})
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": json.dumps(result, ensure_ascii=False)})
            return True
        except ValueError as error:
            reason = str(error)
            message = ("计划引用了当前未注册的 Skill。" if reason == "unknown skill" else
                       "没有玩家改目标的插话时，不能更改原任务的最终完成条件。" if reason == "cannot replace original success criteria" else
                       "update_plan 参数无效，请按当前工具 Schema 修正。")
            result = self._failure("update_plan", "INVALID_ARGUMENT", message)
            await self._record_assistant(memory_turn, None, [call.model_dump()])
            await self._record_tool_result(memory_turn, call.id, "update_plan", result)
            messages.append({"role": "assistant", "content": None, "tool_calls": [call.model_dump()]})
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": json.dumps(result, ensure_ascii=False)})
            return True
        state.replans += 1
        if state.replans > self.settings.task_max_replans:
            return False
        state.plan = plan
        state.task_decision = plan
        state.verified_step_ids.clear()
        state.step_receipts.clear()
        state.resume_step_checks.clear()
        state.plan_version += 1
        if update.outcome and state.steered:
            state.evidence = Evidence(initial=await self.client.request("GET", "/api/world"), goal=outcome)
            state.goal_text = goal
            state.route_history.clear()
            for entry in state.operation_ledger:
                entry["history_retired"] = True
                if work_recovery.active(entry) or entry.get("kind") == "skill" and entry.get("name") in work_recovery.WORK_SKILLS:
                    entry["work_retired"] = True
                if entry.get("world_effect"):
                    entry["world_retired"] = True
                if has_withdrawal_progress(entry):
                    entry["withdrawal_retired"] = True
                if deposit_progress.has_deposit_progress(entry):
                    entry["deposit_retired"] = True
                if source_haul_progress.has_progress(entry):
                    entry["source_haul_retired"] = True
        state.steered = False
        await self._checkpoint(state, memory_turn)
        state.error_counts.clear()
        state.consecutive_errors = 0
        state.error_nudged = False
        result = {"success": True, "tool": "update_plan",
                  "data": {"status": "completed", "steps": [s.model_dump() for s in plan.steps]},
                  "error": None}
        await self._record_assistant(memory_turn, None, [call.model_dump()])
        await self._record_tool_result(memory_turn, call.id, "update_plan", result)
        messages.append({"role": "assistant", "content": None, "tool_calls": [call.model_dump()]})
        messages.append({"role": "tool", "tool_call_id": call.id,
                         "content": json.dumps(result, ensure_ascii=False)})
        messages.append({"role": "user", "content": render_plan(plan)})
        logger.info("[Runtime] 计划已更新 replans=%d steps=%d", state.replans, len(plan.steps))
        return True

    async def _invalid(self, state: RuntimeState, messages: list[dict], reason: str) -> None:
        state.invalid_outputs += 1
        state.consecutive_errors += 1
        logger.warning("[Runtime] 模型输出无效 reason=%s count=%d", reason, state.invalid_outputs)
        messages.append({
            "role": "user",
            "content": f"[编排器提示] {reason}。请修正工具调用或结束；不要重复同一无效输出。",
        })

    async def _fallback(self, request: MessageRequest, state: RuntimeState,
                        memory_turn: MemoryTurn | None, reason: str,
                        summary: str | None = None) -> dict:
        self._active.pop(request.player.lower(), None)
        stop_reason = ("waiting_player" if reason == "awaiting_materials" else
                       "timeout" if reason == "timeout" else
                       "budget" if reason in {"step_limit", "tool_limit", "replan_limit", "call_limit"} else
                       "model_error" if reason in {"invalid_limit", "text_only", "final_invalid", "final_error"} else
                       "tool_failure")
        if stop_reason == "tool_failure" and state.obstacle and not state.needs_inspection and not state.bot_unavailable:
            stop_reason = "waiting_player"
        self._stop_lifecycle(state, stop_reason)
        await self._cancel(state, request.player)
        state.task_status = ("waiting_player" if state.lifecycle.state == "waiting_player" else
                             "paused" if reason == "timeout" and state.task_status == "paused" else "failed")
        await self._checkpoint(state, memory_turn)
        if summary:
            reply = summary
        elif state.bot_unavailable:
            reply = "还没连上游戏，任务还没确认完成，我先停一下。能帮我确认一下游戏连接吗？"
        elif state.obstacle and not state.stop_guard:
            reply = state.obstacle.reply(inspect=state.lifecycle.state == "needs_inspection")
        elif state.lifecycle.state == "needs_inspection":
            reply = inspection_request(state.blocked_skills)
        elif reason in {"no_progress", "navigation_limit", "tool_failure_limit", "error_limit"} and not state.stop_guard:
            reply = "连续几次都没确认到新进展，我先停一下。你能给我一条新的线索吗？"
        elif reason == "timeout":
            reply = "这轮时间用完了，还没确认完成，我先停一下。"
        elif stop_reason == "budget":
            reply = "这轮能做的步骤用完了，还没确认完成，我先停一下。"
        elif state.evidence.needs_action(state.goal_text) or state.evidence.goal.verify_inventory:
            reply = "还没确认完成，我先停一下。"
        elif state.last_text and not state.plan and state.tool_calls == 0 and state.consecutive_errors == 0:
            reply = state.last_text
        elif state.consecutive_errors > 0:
            reply = "卡了一下，我先停停。"
        elif state.plan:
            reply = "还没弄完，我先停一下。"
        else:
            reply = "我先停一下，还没弄完。"
        reply = redact(humanize_reply(reply), self.settings.llm_api_key) or "这次先到这儿。"
        await self._record_assistant(memory_turn, reply, [])
        memory_reason = "blocked" if state.task_status == "waiting_player" else "timeout" if reason == "timeout" else "limit"
        await self._end_memory(memory_turn, memory_reason)
        logger.warning("[Runtime] 兜底结束 reason=%s steps=%d tools=%d errors=%d",
                       reason, state.llm_steps, state.tool_calls, state.consecutive_errors)
        return {"intent": "conversation", "arguments": {}, "reply": reply}

    def _stop_lifecycle(self, state: RuntimeState, reason: StopReason) -> None:
        state.effects_unsettled = state.needs_inspection
        effective_reason = state.stop_guard if state.stop_guard and reason != "cancelled" else reason
        state.lifecycle = stopped(
            effective_reason, game_goal=(state.evidence.needs_action(state.goal_text)
                                         or state.evidence.goal.kind == "query"
                                         or state.plan is not None and state.evidence.goal.kind != "conversation"),
            unsettled=state.effects_unsettled, bot_unavailable=state.bot_unavailable)
        logger.info("[Runtime] 任务生命周期 task_id=%s state=%s reason=%s resume=%s settled=%s",
                    state.task_id, state.lifecycle.state, state.lifecycle.stop_reason,
                    state.lifecycle.resume_policy, state.lifecycle.effects_settled)

    @staticmethod
    def _record_craft_confirmation(state: RuntimeState, messages: list[dict], confirmation: dict) -> None:
        state.confirmed_craft_fingerprints.add(confirmation["fingerprint"])
        messages.append({"role": "user", "content": (
            "[合成只读核验] 原合成已返回，当前背包的产物增加、配方材料消耗和其他物品数量全部一致：" +
            json.dumps({k: v for k, v in confirmation.items() if k != "fingerprint"}, ensure_ascii=False) +
            "。无需重做这次合成，请用已有物品继续剩余目标；这不表示原任务的最终产物已经完成，最终目标仍须正常核验。"
        )})
        logger.info("[Runtime] 合成只读核验 task_id=%s item=%s before=%d current=%d expected=%d；未重放请求",
                    state.task_id, confirmation["item_name"], confirmation["before_count"],
                    confirmation["current_count"], confirmation["expected"])

    @staticmethod
    def _failure(tool: str, code: str, message: str) -> dict:
        return {"success": False, "tool": tool, "data": None,
                "error": {"code": code, "message": message}}

    def steer(self, player: str, message: str, generation: int | None = None) -> bool:
        """Queue a mid-turn instruction for the next execution step.

        Returns False when the player has no running turn (the caller should
        fall back to a normal message) or when the generation is stale.
        """
        key = player.lower()
        if key not in self._active:
            return False
        active_generation = self._active[key]
        if generation is not None and active_generation is not None and generation != active_generation:
            return False
        queue = self._steering.setdefault(key, [])
        if len(queue) >= 8:
            return False
        queue.append((None, message))
        return True

    async def accept_steering(self, request: MessageRequest) -> dict:
        """Acknowledge only after appending to the current player's event log."""
        key = request.player.lower()
        lock = self._inbox_locks.get(key)
        if lock is None:
            return {"accepted": False}
        async with lock:
            if key not in self._turns or self._inbox_locks.get(key) is not lock or (
                    self._turns[key] and self._turns[key].closed):
                return {"accepted": False}
            if not self.steer(request.player, request.message, request.generation):
                return {"accepted": False}
            identity = uuid.uuid4().hex
            self._steering[key][-1] = (identity, request.message)
            turn = self._turns[key]
            durable = False
            if self.memory and turn:
                try:
                    durable = await self.memory.accept_steering(turn, identity, request.message)
                except Exception as error:
                    logger.warning("[Runtime] 插话暂存于内存 error=%s", type(error).__name__)
            return {"accepted": True, "id": identity, "status": "accepted", "persisted": durable}

    async def _inject_steering(self, request: MessageRequest, state: RuntimeState,
                               messages: list[dict], memory_turn: MemoryTurn | None, *, seal: bool = False) -> bool:
        key = request.player.lower()
        async with self._inbox_locks[key]:
            pending = self._steering.pop(key, [])
            if not pending and seal:
                self._active.pop(key, None)
        if not pending:
            return False
        for identity, message in pending:
            messages.append({"role": "user", "content": f"[玩家插话] {message}"})
            await self._record_user(memory_turn, message, identity)
        state.steered = True
        state.obstacle = None
        state.obstacle_hint_pending = False
        state.text_only = 0
        state.last_text = None
        logger.info("[Runtime] 插入玩家插话 player=%s count=%d", request.player, len(pending))
        return True

    def _context_state(self, state: RuntimeState) -> dict:
        decision = state.plan or state.task_decision
        return {
            "task_id": state.task_id, "plan_version": state.plan_version,
            "task_status": state.task_status, "original_goal": state.goal_text,
            "lifecycle": state.lifecycle.model_dump(),
            "steering_pending": state.steered,
            "plan": decision.model_dump() if decision else None,
            "outcome": state.evidence.goal.model_dump(),
            "initial_inventory": state.evidence.initial.get("inventory"),
            "initial_availability": state.evidence.initial.get("availability"),
            "initial_dimension": (state.evidence.initial.get("player") or {}).get("dimension"),
            "confirmed_actions": sorted(state.evidence.actions),
            "historical_actions": sorted(state.evidence.historical_actions),
            "verified_skills": sorted(state.evidence.verified_skills),
            "last_failure_tool": state.evidence.last_failure_tool if state.evidence.last_failure else None,
            "uncertain_requests": sorted(state.uncertain),
            "blocked_skills": state.blocked_skills,
            "resume_step_checks": state.resume_step_checks,
            "bot_unavailable": state.bot_unavailable,
            "pending_request": state.pending_request, "pending_task": state.pending_task,
            "skill_execution_id": state.skill_execution_id,
            "operation_ledger": checkpoint_entries(state.operation_ledger),
            "tool_failures": state.tool_failures,
            "remaining_tool_calls": max(0, self.settings.task_max_tool_calls - state.tool_calls),
            "remaining_model_steps": max(0, self.settings.task_max_steps - state.llm_steps),
        }

    async def _checkpoint(self, state: RuntimeState, turn: MemoryTurn | None) -> bool:
        if not self.memory or not turn or not (state.plan or state.task_decision):
            return True
        try:
            decision = state.plan or state.task_decision
            checkpoint = decision.model_dump()
            if not checkpoint.get("goal"):
                checkpoint["goal"] = state.goal_text
            checkpoint["original_goal"] = state.goal_text
            checkpoint["task_id"] = state.task_id
            checkpoint["task_status"] = state.task_status
            checkpoint["lifecycle"] = state.lifecycle.model_dump()
            checkpoint["confirmed_craft_fingerprints"] = sorted(state.confirmed_craft_fingerprints)[:8]
            checkpoint["plan_version"] = state.plan_version
            checkpoint["active_step_id"] = next(
                (step.step_id for step in decision.steps if step.status in {"in_progress", "pending"}), None
            )
            checkpoint["initial_snapshot"] = {
                key: copy.deepcopy(state.evidence.initial.get(key))
                for key in ("availability", "player", "inventory", "timestamp")
                if key in state.evidence.initial
            }
            checkpoint["verified_skills"] = sorted(state.evidence.verified_skills)
            checkpoint["recent_attempts"] = state.route_history[-8:]
            checkpoint["step_receipts"] = list(state.step_receipts.values())[:8]
            checkpoint["operation_ledger"] = checkpoint_entries(state.operation_ledger)
            # Memory's existing event contract allows 12000 characters. Keep
            # receipt additions within it; omission never implies verification.
            while checkpoint["step_receipts"] and len(json.dumps(
                    {"turn": turn.turn, "plan": checkpoint}, ensure_ascii=False)) > 11900:
                checkpoint["step_receipts"].pop()
                checkpoint["step_receipts_truncated"] = True
            while checkpoint["operation_ledger"] and len(json.dumps(
                    {"turn": turn.turn, "plan": checkpoint}, ensure_ascii=False)) > 11900:
                # Keep every unsettled marker when possible; discard oldest settled entries first.
                settled_index = next((index for index, entry in enumerate(checkpoint["operation_ledger"])
                                      if entry.get("status") not in {"dispatching", "submitted", "unknown"}
                                      and not settled_smelt_load(entry) and not has_withdrawal_progress(entry)
                                      and not deposit_progress.has_deposit_progress(entry)
                                      and not source_haul_progress.has_progress(entry)
                                      and not work_recovery.active(entry)
                                      and not (entry.get("world_effect") and entry.get("world_retired") is not True)), None)
                if settled_index is None:
                    entry = checkpoint["operation_ledger"].pop(0)
                    checkpoint["operation_ledger_truncated"] = True
                    checkpoint["unresolved_operations_may_be_omitted"] = True
                else:
                    checkpoint["operation_ledger"].pop(settled_index)
                    checkpoint["operation_ledger_truncated"] = True
            return bool(await self.memory.checkpoint(turn, checkpoint))
        except Exception as error:
            logger.warning("[Runtime] 计划记录失败 error=%s", type(error).__name__)
            return False

    async def _record_user(self, turn: MemoryTurn | None, message: str, identity: str | None = None) -> None:
        if self.memory is None or turn is None:
            return
        try:
            await self.memory.record_user(turn, message, identity)
        except Exception as error:
            logger.warning("[Runtime] 记忆写入失败 label=user error=%s", type(error).__name__)

    async def _record_assistant(self, turn: MemoryTurn | None, content: str | None,
                                tool_calls: list[dict] | None) -> None:
        if self.memory is None or turn is None:
            return
        try:
            await self.memory.record_assistant(turn, content, tool_calls or [])
        except Exception as error:
            logger.warning("[Runtime] 记忆写入失败 label=assistant error=%s", type(error).__name__)

    async def _record_tool_result(self, turn: MemoryTurn | None, call_id: str, tool: str,
                                  result: dict) -> None:
        if self.memory is None or turn is None:
            return
        try:
            await self.memory.record_tool_result(turn, call_id, tool, result)
        except Exception as error:
            logger.warning("[Runtime] 记忆写入失败 label=tool_result error=%s", type(error).__name__)

    async def _end_memory(self, turn: MemoryTurn | None, reason: str) -> None:
        if self.memory is None or turn is None or turn.closed:
            return
        try:
            await asyncio.shield(self.memory.end_turn(turn, reason))
        except BaseException as error:
            logger.warning("[Runtime] 关闭记忆轮次失败 reason=%s error=%s", reason, type(error).__name__)

    async def _cancel(self, state: RuntimeState, player: str) -> None:
        if state.skill_execution_id and self.skill_manager is not None:
            try:
                await self.skill_manager.cancel(state.skill_execution_id, player)
            except Exception as error:
                logger.warning("[Runtime] 取消 Skill 失败 error=%s", type(error).__name__)
            state.skill_execution_id = None
        ids = set()
        if state.executing or state.pending and not state.pending_request:
            ids.add(state.request_id)
        if state.pending_request:
            ids.add(state.pending_request)
        for identity in ids - {None}:
            try:
                async with asyncio.timeout(3):
                    await self.client.cancel(player, identity)
            except Exception as error:
                logger.warning("[Runtime] 取消请求失败 error=%s", type(error).__name__)
        state.executing = state.pending = False
        state.pending_request = state.pending_task = None
