"""回放响应与显式付费模型入口；共享全轮请求配额。"""

import copy

from app.llm_client import LLMClient, LLMError

from .sandbox import observe_plan


class RequestBudget:
    def __init__(self, maximum: int):
        self.maximum, self.used = maximum, 0

    def take(self):
        if self.used >= self.maximum:
            raise LLMError(429, "EVAL_REQUEST_BUDGET", "评测模型请求总配额已用完。")
        self.used += 1


class ReplayLLM:
    def __init__(self, fixture, trace):
        self.plans = iter(copy.deepcopy(fixture["plans"]))
        self.responses = iter(copy.deepcopy(fixture["responses"]))
        self.trace = trace

    async def plan(self, *_args, **_kwargs):
        self.trace["model_requests"] += 1
        value = next(self.plans, None)
        observe_plan(self.trace, value)
        if value is None:
            raise LLMError(502, "EVAL_REPLAY_EXHAUSTED", "规划回放耗尽。")
        return value

    async def tool_completion(self, *_args, **_kwargs):
        self.trace["model_requests"] += 1
        value = next(self.responses, None)
        if value is None:
            raise LLMError(502, "EVAL_REPLAY_EXHAUSTED", "工具回放耗尽。")
        self.trace["model_outputs"].append(copy.deepcopy(value))
        if "evaluation_error" in value:
            raise LLMError(502, value["evaluation_error"], "场景注入的模型异常。")
        return value


class LiveLLM(LLMClient):
    def __init__(self, settings, budget, trace, transport=None):
        super().__init__(settings, transport=transport)
        self.budget, self.trace = budget, trace

    async def _request(self, payload):
        self.budget.take()
        self.trace["model_requests"] += 1
        body = await super()._request(payload)
        usage = body.get("usage")
        if isinstance(usage, dict):
            self.trace["usage"].append({k: v for k, v in usage.items()
                                       if k in {"prompt_tokens", "completion_tokens", "total_tokens"} and type(v) is int and v >= 0})
        return body

    async def plan(self, *args, **kwargs):
        try:
            value = await super().plan(*args, **kwargs)
        except LLMError as error:
            self.trace["plans"].append({"valid": False, "error": error.code,
                                        "diagnostics": copy.deepcopy(error.diagnostics)})
            raise
        observe_plan(self.trace, value)
        return value

    async def tool_completion(self, *args, **kwargs):
        value = await super().tool_completion(*args, **kwargs)
        self.trace["model_outputs"].append(copy.deepcopy(value))
        return value
