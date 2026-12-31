import copy
import json
import asyncio
import re
import logging
from contextlib import contextmanager

from app.execution.manager import ExecutionContext, ExecutionError, TaskManager, evidence
from app.llm_client import LLMError

from .models import SkillRequest, SkillResult, SkillVerification
from .registry import SkillRegistry


class SkillSubmissionRejected(LLMError):
    """Rejected locally before submitting any execution or acquiring a lease."""


class SkillRuntime:
    """Skill 只拿到受限的工具入口，不持有 Minecraft 连接或裸 HTTP 客户端。"""

    def __init__(self, execution: ExecutionContext, *, receipt_windows=None, player: str = "",
                 continuation: dict | None = None, goal: str = ""):
        self._execution = execution
        self.goal = goal
        self._receipt_windows = receipt_windows if receipt_windows is not None else {}
        self._player = player.lower()
        self._continuation = copy.deepcopy(continuation)
        self._last_progress: dict = {}

    def continuation(self) -> dict | None:
        """Trusted process-local state; never read from SkillRequest.arguments."""
        return copy.deepcopy(self._continuation)

    @contextmanager
    def receiving(self):
        """只在本次接收窗口内接受结束信号，取消/异常时也清理。"""
        finished = asyncio.Event()
        self._receipt_windows[self._player] = finished
        try:
            yield finished
        finally:
            if self._receipt_windows.get(self._player) is finished:
                self._receipt_windows.pop(self._player, None)

    async def call(self, name: str, arguments: dict, *, operation_id: str, wait_seconds: float = 90) -> dict:
        return await self._execution.call(name, arguments, operation_id=operation_id, wait_seconds=wait_seconds)

    async def snapshot(self) -> dict:
        return await self._execution.snapshot()

    def report_progress(self, data: dict) -> None:
        """只更新有界执行记录，供 HTTP 观察；不改变游戏状态。"""
        self._execution.report_progress(data)
        self._last_progress = copy.deepcopy(data)

    async def capture_failure(self, before: dict) -> None:
        """Read-only terminal observation, while the original lease is held."""
        data = copy.deepcopy(self._last_progress)
        data["recovery_observation"] = {"before": evidence(before), "after": evidence(await self.snapshot())}
        self.report_progress(data)


class SkillManager:
    def __init__(self, registry: SkillRegistry, executor: TaskManager):
        self.registry, self.executor = registry, executor
        self._names: dict[str, str] = {}
        self._receipt_windows: dict[str, asyncio.Event] = {}

    def finish_receipt(self, player: str, message: str) -> bool:
        text = re.sub(r"[\s\u200b-\u200f\u2060-\u206f\ufeff。！!，,.？?]", "", message)
        if text not in {"结束", "结束了", "结束接收", "结束等待", "停止接收", "不用等了", "不等了",
                        "好了", "好啦", "丢完了", "我丢完了", "扔完了", "给完了", "放完了", "放好了",
                        "就这些", "就这些了"}:
            return False
        event = self._receipt_windows.get(player.lower())
        if event is None:
            return False
        event.set()
        return True

    async def submit(self, request: SkillRequest, *, expected_context: dict | None = None,
                     continuation: dict | None = None) -> dict:
        try:
            skill = self.registry.get(request.skill)
            parameters = self.registry.validate(request.skill, request.arguments)
            if continuation is not None:
                from app.orchestration.source_haul_progress import progress_value, ProgressError
                try:
                    if continuation.get("kind") == "work_recovery":
                        from app.orchestration import work_recovery
                        value = work_recovery.value({"work_progress": continuation})
                        if value.skill != request.skill or work_recovery.continuation_arguments(value, request.arguments) != parameters.model_dump():
                            raise ProgressError("WORK_TARGET_CHANGED")
                    else:
                        value = progress_value({"source_haul_progress": continuation})
                    if continuation.get("kind") != "work_recovery" and (request.skill != "deposit_items" or getattr(parameters, "mode", None) != "container"
                            or parameters.source_position is None
                            or parameters.source_position.model_dump() != value.source_positions[0].model_dump()
                            or {i.item_name: i.count for i in parameters.items} != {t.item_name: t.requested for t in value.targets}):
                        raise ProgressError("HAUL_TARGET_CHANGED")
                    continuation = value.model_dump()
                except (ProgressError, AttributeError, TypeError, ValueError):
                    raise LLMError(422, "INVALID_SKILL_CONTINUATION", "内部续做记录与请求不符，未启动执行。") from None
        except LLMError as error:
            # Only this synchronous validation boundary certifies no execution.
            # Errors during submit_program, lease acquisition or waiting do not.
            raise SkillSubmissionRejected(error.status_code, error.code, error.message) from None

        def prepare(catalog: dict) -> None:
            if any(tool not in catalog for tool in skill.required_tools):
                raise LLMError(409, "SKILL_TOOL_UNAVAILABLE", "该 Skill 依赖的游戏工具尚未注册。")

        async def program(execution: ExecutionContext) -> None:
            runtime = SkillRuntime(execution, receipt_windows=self._receipt_windows, player=request.player,
                                   continuation=continuation, goal=request.goal)
            before = await runtime.snapshot()
            if before.get("availability", {}).get("player") != "available" or before.get("player", {}).get("alive") is False:
                raise ExecutionError("BOT_NOT_READY")
            await skill.check_preconditions(runtime, parameters, copy.deepcopy(before))
            original_before = (continuation["before"] if continuation and continuation.get("kind") == "work_recovery" else before)
            if continuation and continuation.get("kind") == "work_recovery":
                from app.orchestration import work_recovery
                try:
                    work_recovery.check_inventory(work_recovery.value({"work_progress": continuation}), before)
                except work_recovery.ProgressError as error:
                    raise ExecutionError(error.code) from None
            try:
                data = await skill.execute(runtime, parameters)
            except ExecutionError as error:
                if not error.uncertain:
                    from app.orchestration.work_recovery import WORK_SKILLS
                    if request.skill in WORK_SKILLS:
                        try:
                            await runtime.capture_failure(original_before)
                        except (ExecutionError, LLMError, ValueError, TypeError):
                            logging.getLogger("minemate.skills").info("[Skills] 恢复观察不可用 skill=%s", request.skill)
                raise
            if not isinstance(data, dict) or len(json.dumps(data, allow_nan=False).encode()) > 16384:
                raise ExecutionError("INVALID_SKILL_RESULT", uncertain=True)
            after = await runtime.snapshot()
            verification = skill.verify(parameters, copy.deepcopy(data), original_before, after)
            if not isinstance(verification, SkillVerification):
                raise ExecutionError("INVALID_SKILL_VERIFICATION", uncertain=True)
            if {check.criterion for check in verification.checks} != set(skill.success_criteria):
                raise ExecutionError("MISSING_SUCCESS_CRITERION", uncertain=True)
            execution.finish(data, {"before": evidence(original_before), "after": evidence(after),
                                    **verification.model_dump(),
                                    "verified": all(check.passed for check in verification.checks)})

        record = await self.executor.submit_program(request, prepare, program, expected_context=expected_context)
        self._names = {key: name for key, name in self._names.items() if key in self.executor.records}
        self._names[record["task_id"]] = request.skill
        return self.view(record["task_id"], request.player)

    def view(self, execution_id: str, player: str) -> dict:
        if execution_id not in self._names:
            raise LLMError(404, "SKILL_EXECUTION_NOT_FOUND", "没有该 Skill 执行记录。")
        record = self.executor.view(execution_id, player)
        return SkillResult(
            execution_id=execution_id, player=record["player"], request_id=record["request_id"],
            skill=self._names[execution_id], success=record["status"] == "completed", status=record["status"],
            data=record.get("program_data"), error=record["error"], verification=record["verification"],
            steps=record["ledger"], calls=record["calls"],
            created_at=record["created_at"], updated_at=record["updated_at"]
        ).model_dump()

    async def wait_view(self, execution_id: str, player: str) -> dict:
        """返回 Skill 结果前等待共享执行槽和 Node 租约完成清理。"""
        await self.executor.wait_settled(execution_id)
        return self.view(execution_id, player)

    async def cancel(self, execution_id: str, player: str) -> dict:
        self.view(execution_id, player)
        await self.executor.cancel(execution_id, player)
        return self.view(execution_id, player)
