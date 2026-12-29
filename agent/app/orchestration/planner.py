"""Planner adapter: decide direct execution vs an explicit plan."""

from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import ValidationError

from ..llm_client import LLMClient, LLMError, PLAN_INITIAL_TOKENS, PLAN_MAX_TOKENS
from .models import PlanDecision, plan_validation_errors
from .prompts import planner_system

logger = logging.getLogger("minemate.orchestration.planner")


class UnavailableSkill(ValueError):
    """规划引用了当前模型视图没有注册的技能。"""


class Planner:
    def __init__(self, llm: LLMClient, *, enabled: bool = True, max_attempts: int = 2):
        self.llm = llm
        self.enabled = enabled
        self.max_attempts = max(1, min(3, max_attempts))

    async def decide(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> PlanDecision:
        if not self.enabled:
            return PlanDecision(mode="direct", reason="planner disabled")
        summaries = []
        for definition in tools[:64]:
            function = definition.get("function") if isinstance(definition, dict) else None
            if not isinstance(function, dict):
                continue
            summary = {
                "name": function.get("name"),
                "description": str(function.get("description", ""))[:240],
            }
            if function.get("name") == "execute_skill":
                # 描述截断不能让 Planner 只看到第一个 Skill；名称直接来自动态 Schema。
                summary["skills"] = function.get("parameters", {}).get("properties", {}).get("skill", {}).get("enum", [])
            summaries.append(summary)
        system_prompt = planner_system(summaries)
        attempt_messages = list(messages)
        token_budget = PLAN_INITIAL_TOKENS
        for attempt in range(self.max_attempts):
            try:
                data = await self.llm.plan(attempt_messages, summaries, system_prompt=system_prompt, max_tokens=token_budget)
                decision = PlanDecision.model_validate(data)
                available = {name for tool in summaries for name in tool.get("skills", [])}
                routes = [decision.outcome.required_skill, *(step.skill for step in decision.steps)]
                if any(route and route not in available for route in routes):
                    raise UnavailableSkill()
                for step in decision.steps:
                    step.status = "pending"
                logger.info("[Planner] mode=%s steps=%d attempt=%d",
                            decision.mode, len(decision.steps), attempt + 1)
                return decision
            except (LLMError, ValueError, TypeError, KeyError) as error:
                if isinstance(error, ValidationError):
                    feedback = {"reason": "PLAN_SCHEMA", "errors": plan_validation_errors(error)}
                elif isinstance(error, UnavailableSkill):
                    feedback = {"reason": "PLAN_UNKNOWN_SKILL", "available_skills": sorted(available)}
                elif isinstance(error, LLMError) and error.code == "LLM_INVALID_PLAN" and error.diagnostics:
                    feedback = error.diagnostics
                else:
                    feedback = {"reason": "PLAN_REQUEST_ERROR"}
                logger.warning("[Planner] 规划输出无效 attempt=%d error=%s diagnostic=%s",
                               attempt + 1, type(error).__name__, json.dumps(feedback, ensure_ascii=False))
                if feedback["reason"] == "PLAN_OUTPUT_LIMIT":
                    token_budget = PLAN_MAX_TOKENS
                # 有界重试使用具体错误，不重复相同请求；不修补或执行无效计划。
                attempt_messages = [*messages, {"role": "system", "content":
                    "上一轮规划未通过校验，请重新生成完整且简短的JSON；不要解释，不要工具调用。"
                    "仅使用规定的字段，direct不得有步骤，plan必须有goal和完整steps。诊断："
                    + json.dumps(feedback, ensure_ascii=False)}]
        logger.warning("[Planner] 规划失败，回退直接执行。")
        return PlanDecision(mode="direct", reason="planner_fallback")
