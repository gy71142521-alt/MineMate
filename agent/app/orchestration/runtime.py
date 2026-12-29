"""Planned task runtime: plan -> act -> observe -> replan -> explicit finish.

The runtime owns only orchestration. Minecraft operations still go through
Node's tool registry; skills and the background TaskManager are untouched.
"""

from __future__ import annotations

import asyncio
import json
import logging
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
from .checks import Access, Evidence, point, record_step
from .planner import Planner
from .coordinate_guard import incomplete_coordinate_navigation
from .prompts import orchestrator_system, render_plan
from .tools import CONTROL_TOOL_NAMES, FINISH_TOOL, UPDATE_PLAN_TOOL, SINGLE_CONTROL_CALL_RULE, execute_skill_tool, skill_first_toolset
from skills import SkillManager, SkillRequest

logger = logging.getLogger("minemate.orchestration")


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
    error_counts: dict[tuple[str, str, str], int] = field(default_factory=dict)
    error_nudged: bool = False
    error_nudge_pending: bool = False
    tool_failures: dict[str, int] = field(default_factory=dict)
    tool_failure_nudged: set[str] = field(default_factory=set)
    tool_failure_nudge_pending: list[str] = field(default_factory=list)
    last_text: str | None = None
    executing: bool = False
    pending: bool = False
    request_id: str | None = None
    skill_execution_id: str | None = None
    preferred_skills: dict[str, str] = field(default_factory=dict)
    bot_unavailable: bool = False
    mutating_tools: set[str] = field(default_factory=set)
    blocked_skills: dict[str, str] = field(default_factory=dict)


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

    async def run(self, request: MessageRequest) -> dict:
        if not self.settings.llm_api_key or not self.settings.llm_model:
            raise LLMError(503, "LLM_NOT_CONFIGURED", "语言模型尚未配置。")
        secrets = (self.settings.llm_api_key,)
        state = RuntimeState(goal_text=request.message)
        memory_turn: MemoryTurn | None = None
        memory_reason = "error"
        player_key = request.player.lower()
        self._active[player_key] = request.generation
        self._inbox_locks[player_key] = asyncio.Lock()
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
                decision = await self.planner.decide(messages, planner_tools)
                state.evidence.goal = decision.outcome
                if decision.mode == "plan":
                    state.plan = decision
                    messages.append({"role": "user", "content": render_plan(decision)})
                    await self._checkpoint(state, memory_turn)
                if decision.outcome.model_fields_set:
                    messages.append({"role": "user", "content": "[终态核验条件] " + decision.outcome.model_dump_json()})
                tools = planner_tools + [FINISH_TOOL, UPDATE_PLAN_TOOL]
                result = await self._loop(
                    request, state, messages, tools, catalog, generation, memory_turn)
                memory_reason = "completed" if result["reply"] else memory_reason
                return result
        except asyncio.CancelledError:
            memory_reason = "cancelled"
            await self._cancel(state, request.player)
            raise
        except TimeoutError:
            memory_reason = "timeout"
            await self._cancel(state, request.player)
            logger.warning("[Runtime] 任务超时 steps=%d tools=%d", state.llm_steps, state.tool_calls)
            return await self._fallback(request, state, memory_turn, "timeout")
        except LLMError:
            memory_reason = "error"
            await self._cancel(state, request.player)
            raise
        except Exception as error:
            memory_reason = "error"
            await self._cancel(state, request.player)
            diagnostics.log_error(
                logger, "[Runtime] 任务执行异常", error,
                secrets=secrets, level=logging.ERROR,
                player=request.player, steps=state.llm_steps, tools=state.tool_calls,
            )
            raise LLMError(502, "AGENT_ERROR", "任务执行失败，请稍后再试。") from error
        finally:
            self._active.pop(player_key, None)
            async with self._inbox_locks.pop(player_key):
                self._turns.pop(player_key, None)
                if self._steering.pop(player_key, None):
                    logger.warning("[Runtime] 任务结束时仍有未处理的插话，已持久化的插话留作未答复记录。")
            if memory_turn is not None and not memory_turn.closed:
                await self._end_memory(memory_turn, memory_reason)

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
            if state.tool_calls >= self.settings.task_max_tool_calls:
                return await self._fallback(request, state, memory_turn, "tool_limit")
            self._ensure_tool_protocol(messages)
            response = await self.llm.tool_completion(messages, tools, final=False)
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
                result = await self._execute_one(
                    request, state, name, arguments, fingerprint, generation)
                state.access.observe(name, arguments, result)
                if catalog[name].get("mutates", True):
                    state.access.inspected.clear()
                state.evidence.observe(name, result, catalog[name].get("mutates", True))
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

    @staticmethod
    def _append_hints(state: RuntimeState, messages: list[dict]) -> None:
        if state.evidence.idle >= 6:
            messages.append({"role": "user", "content": "[编排器提示] 连续多次查询或失败没有取得进展。请更换来源、修改计划或如实结束。"})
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
                           name: str, arguments: dict, fingerprint: str, generation: int) -> dict:
        if state.tool_calls >= self.settings.task_max_tool_calls:
            return self._failure(name, "CALL_LIMIT", "本次任务的工具调用次数已达到上限。")
        state.tool_calls += 1
        if state.bot_unavailable and name in state.mutating_tools:
            return self._failure(name, "BOT_NOT_READY", "当前任务已确认Bot未连接，未执行后续游戏修改；请结束本轮并等待重新连接后再试。")
        if name == "goto_position" and arguments.get("canopy_descent") and "chop_tree" in state.skill_names:
            return self._failure(name, "SKILL_REQUIRED", "树冠下降仅供砍树技能接近树根。")
        if name == "goto_position" and incomplete_coordinate_navigation(request.message):
            logger.info("[Runtime] 坐标导航前置校验拒绝 tool=goto_position reason=INCOMPLETE_COORDINATES")
            return self._failure(name, "INCOMPLETE_COORDINATES", "坐标导航必须提供完整的X、Y、Z三个坐标；当前指令信息不足，未启动移动。请先询问玩家补齐坐标。")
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
        state.executing = True
        state.request_id = request_id
        try:
            options = {"context": state.node_context} if state.node_context else {}
            result = await self.client.execute(name, arguments, request.player, request_id, generation, **options)
        except asyncio.CancelledError:
            # 保留执行标识，交给外层统一取消。
            raise
        except LLMError as error:
            result = self._failure(name, error.code, error.message)
        except Exception as error:
            logger.warning("[Runtime] 工具执行异常 tool=%s error=%s", name, type(error).__name__)
            result = self._failure(name, "EXECUTION_FAILED", "工具执行异常。")
        state.executing = False
        data = result.get("data") or {}
        if name in {"goto_position", "follow_player"} and data.get("status") == "pending":
            state.pending_request = request_id
            state.pending_task = (data.get("movement") or {}).get("taskId")
        elif (name == "stop_movement" and result.get("success")) or (
                name == "get_movement_task" and arguments.get("task_id") == state.pending_task
                and data.get("status") in {"completed", "failed", "cancelled"}):
            state.pending_request = state.pending_task = None
        return result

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
        if budget_exhausted:
            result = self._failure("execute_skill", "CALL_LIMIT", "本轮工具和 Skill 调用次数已达到上限。")
        elif fingerprint in state.access.abandoned_skills:
            result = self._failure("execute_skill", "TARGET_ABANDONED", "这条路线已无法安全完成，换来源或结束。")
        elif fingerprint in state.uncertain:
            result = self._failure("execute_skill", "UNCONFIRMED_RESULT", "前次技能结果未知，请核对现场，不要重做。")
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
        elif (skill_name == "register_containers"
              and (arguments.get("arguments") or {}).get("action", "scan") == "scan"
              and not self._explicit_container_registration(request.message)):
            result = self._failure(
                "execute_skill", "CLARIFICATION_REQUIRED",
                "当前指令没有明确要求登记或记住箱子。整理物品前请先说明要整理什么、目标箱子在哪里；只读发现附近箱子不代表授权登记。",
            )
        else:
            try:
                skill_name = arguments["skill"]
                skill_args = arguments["arguments"]
                if not isinstance(skill_name, str) or not isinstance(skill_args, dict):
                    raise LLMError(422, "INVALID_SKILL_ARGUMENT", "Skill 参数无效。")
                # 记录模型最终选择的 Skill 和参数，便于排查自然语言路由问题。
                # 参数只用于诊断：限长并沿用日志脱敏规则，不记录内部执行对象。
                skill_args_text = diagnostics.safe_text(
                    json.dumps(skill_args, ensure_ascii=False, sort_keys=True, default=str),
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
                options = {"expected_context": state.node_context} if state.node_context else {}
                submitted = await self.skill_manager.submit(skill_request, **options)
                execution_id = submitted["execution_id"]
                state.skill_execution_id = execution_id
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
            except LLMError as error:
                if state.skill_execution_id:
                    await self._cancel(state, request.player)
                result = self._failure("execute_skill", error.code, error.message)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if state.skill_execution_id:
                    await self._cancel(state, request.player)
                logger.warning("[Runtime] Skill 执行异常 skill=%s error=%s",
                               arguments.get("skill", "-"), type(error).__name__)
                result = self._failure("execute_skill", "SKILL_EXECUTION_FAILED", "Skill 执行异常。")
        state.access.observe_skill(fingerprint, result)
        state.evidence.observe("execute_skill", result, True)
        await self._record_tool_result(memory_turn, call.id, "execute_skill", result)
        messages.append({"role": "assistant", "content": None, "tool_calls": payload})
        messages.append({"role": "tool", "tool_call_id": call.id,
                         "content": json.dumps(skill_observation(result), ensure_ascii=False)})
        await self._observe(state, result, "execute_skill", fingerprint)
        if state.plan:
            data = result.get("data") or {}
            details = data.get("data") or {}
            record_step(state.plan, result)
            state.route_history.append({"skill": data.get("skill") or str(arguments.get("skill"))[:64], "status": data.get("status"),
                                        "item": details.get("item_name"), "error": (result.get("error") or {}).get("code"),
                                        "verified": (data.get("verification") or {}).get("verified") is True})
            await self._checkpoint(state, memory_turn)
        envelope = result.get("data") or {}
        details = envelope.get("data") or {}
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
            return f"这次检查后还缺：{shortage}。{note}我先停下来，等你补充材料或告诉我下一步怎么做。"
        return None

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
                       name: str, fingerprint: str) -> None:
        success = result.get("success") is True
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        status = data.get("status")
        failed = not success or status in ("uncertain", "failed", "cancelled", "finished_unverified")
        if status == "pending":
            state.pending = True
        else:
            state.pending = state.pending_request is not None
        if failed:
            state.consecutive_errors += 1
            error = result.get("error") if isinstance(result.get("error"), dict) else {}
            code = str(error.get("code", "TOOL_FAILED"))
            if status == "uncertain" or code in {"TOOL_API_TIMEOUT", "TIMEOUT", "UNCONFIRMED_REQUEST",
                                                  "NODE_UNAVAILABLE", "INVALID_TOOL_RESPONSE", "EXECUTION_FAILED"}:
                state.uncertain.add(fingerprint)
            if code == "BOT_NOT_READY":
                state.bot_unavailable = True
            if name == "execute_skill":
                skill_name = data.get("skill")
                if isinstance(skill_name, str) and (status == "uncertain" or code in {"TIMEOUT", "UNCONFIRMED_RESULT"}):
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
            evidence = state.evidence
            final = evidence.initial
            if evidence.goal.verify_inventory or evidence.goal.dimension or evidence.inferred:
                try:
                    final = await self.client.request("GET", "/api/world")
                except LLMError as error:
                    logger.warning("[Runtime] 终态快照不可用 code=%s", error.code)
                    final = {}
            rejected = "移动尚未完成。" if state.pending else evidence.check(state.goal_text, final)
            if rejected:
                logger.warning("[Runtime] GOAL_NOT_VERIFIED steps=%d reason=%s", state.llm_steps, rejected)
                finish = FinishArgs(status="partial", summary="还没确认完成。" + rejected)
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
        if state.pending:
            await self._cancel(state, request.player)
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
        if update.outcome and state.steered:
            state.evidence = Evidence(initial=await self.client.request("GET", "/api/world"), goal=outcome)
            state.goal_text = goal
            state.route_history.clear()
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
        await self._cancel(state, request.player)
        if summary:
            reply = summary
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
        memory_reason = "blocked" if reason == "awaiting_materials" else "timeout" if reason == "timeout" else "limit"
        await self._end_memory(memory_turn, memory_reason)
        logger.warning("[Runtime] 兜底结束 reason=%s steps=%d tools=%d errors=%d",
                       reason, state.llm_steps, state.tool_calls, state.consecutive_errors)
        return {"intent": "conversation", "arguments": {}, "reply": reply}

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
        state.text_only = 0
        state.last_text = None
        logger.info("[Runtime] 插入玩家插话 player=%s count=%d", request.player, len(pending))
        return True

    async def _checkpoint(self, state: RuntimeState, turn: MemoryTurn | None) -> None:
        if not self.memory or not turn or not state.plan:
            return
        try:
            checkpoint = state.plan.model_dump()
            checkpoint["verified_skills"] = sorted(state.evidence.verified_skills)
            checkpoint["recent_attempts"] = state.route_history[-8:]
            await self.memory.checkpoint(turn, checkpoint)
        except Exception as error:
            logger.warning("[Runtime] 计划记录失败 error=%s", type(error).__name__)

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
