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
        review: PlanDecision | None = None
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
                # Chat goals can ask for a workbench both as an intermediate station
                # and as a carried item. Resolve this during planning, before accepting
                # any terminal inventory predicate. Never relax a running task.
                checks = decision.outcome.verify_inventory
                if (review is None and attempt + 1 < self.max_attempts and decision.mode == "plan"
                        and len(checks) > 1 and any(c.item == "crafting_table" for c in checks)):
                    review = decision
                    logger.info("[Planner] 复核工作台的最终位置 attempt=%d", attempt + 1)
                    attempt_messages = [*messages, {"role": "assistant", "content": review.model_dump_json(exclude_none=True)},
                                        {"role": "system", "content": (
                        "上一方案把工作台和成品同时列入了最终背包验收。请根据玩家原话重新输出完整计划。"
                        "工作台若用于接下来的加工，制作时在该步骤核验新增，放下后在现场核验，"
                        "从 outcome.verify_inventory 排除已放置的工作台。"
                        "若玩家要求最终背包中也有工作台，保留该项。"
                        "原样保留其他成品的 item、count、mode 以及 required_skill 和 dimension，原来省略的仍省略。"
                    )}]
                    continue
                if review is not None:
                    if (decision.mode != "plan" or decision.outcome.required_skill != review.outcome.required_skill
                            or decision.outcome.dimension != review.outcome.dimension
                            or any(c not in checks for c in review.outcome.verify_inventory if c.item != "crafting_table")):
                        return review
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
        if review is not None:
            logger.warning("[Planner] 工作台位置复核未通过，保留原计划全部验收条件。")
            return review
        logger.warning("[Planner] 规划失败，回退直接执行。")
        return PlanDecision(mode="direct", reason="planner_fallback")
