import copy
import json
import asyncio
import re
from contextlib import contextmanager

from app.execution.manager import ExecutionContext, ExecutionError, TaskManager, evidence
from app.llm_client import LLMError

from .models import SkillRequest, SkillResult, SkillVerification
from .registry import SkillRegistry


class SkillRuntime:
    """Skill 只拿到受限的工具入口，不持有 Minecraft 连接或裸 HTTP 客户端。"""

    def __init__(self, execution: ExecutionContext, *, receipt_windows=None, player: str = ""):
        self._execution = execution
        self._receipt_windows = receipt_windows if receipt_windows is not None else {}
        self._player = player.lower()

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

    async def submit(self, request: SkillRequest, *, expected_context: dict | None = None) -> dict:
        skill = self.registry.get(request.skill)
        parameters = self.registry.validate(request.skill, request.arguments)

        def prepare(catalog: dict) -> None:
            if any(tool not in catalog for tool in skill.required_tools):
                raise LLMError(409, "SKILL_TOOL_UNAVAILABLE", "该 Skill 依赖的游戏工具尚未注册。")

        async def program(execution: ExecutionContext) -> None:
            runtime = SkillRuntime(execution, receipt_windows=self._receipt_windows, player=request.player)
            before = await runtime.snapshot()
            if before.get("availability", {}).get("player") != "available" or before.get("player", {}).get("alive") is False:
                raise ExecutionError("BOT_NOT_READY")
            await skill.check_preconditions(runtime, parameters, copy.deepcopy(before))
            data = await skill.execute(runtime, parameters)
            if not isinstance(data, dict) or len(json.dumps(data, allow_nan=False).encode()) > 16384:
                raise ExecutionError("INVALID_SKILL_RESULT", uncertain=True)
            after = await runtime.snapshot()
            verification = skill.verify(parameters, copy.deepcopy(data), before, after)
            if not isinstance(verification, SkillVerification):
                raise ExecutionError("INVALID_SKILL_VERIFICATION", uncertain=True)
            if {check.criterion for check in verification.checks} != set(skill.success_criteria):
                raise ExecutionError("MISSING_SUCCESS_CRITERION", uncertain=True)
            execution.finish(data, {"before": evidence(before), "after": evidence(after),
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
