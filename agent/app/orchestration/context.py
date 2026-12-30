"""Lossy model projection of settled observations, never an execution ledger.

Only complete, successful tool batches from the current turn are eligible.
Original observations stay in memory and Runtime's evidence is not modified.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from ..memory.tokens import estimate_messages, estimate_tools

logger = logging.getLogger("minemate.orchestration")
SUMMARY_PREFIX = "[运行中历史回执摘要] "
STATE_PREFIX = "[当前任务状态] "


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _unsettled(value: Any) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if (item.get("success") is False or item.get("verified") is False
                    or item.get("status") in ("pending", "running", "failed", "uncertain", "cancelled",
                                              "partial", "blocked", "waiting_player", "paused", "timeout")
                    or item.get("error")):
                return True
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


def _preview(value: Any, *, depth: int = 0) -> Any:
    """Keep short scalar facts first; mark every omitted structure explicitly."""
    if isinstance(value, str):
        return value if len(value) <= 240 else {"preview": value[:240], "_context_truncated": True}
    if not isinstance(value, (dict, list)):
        return value
    if depth >= 4:
        return {"_context_truncated": True, "total_entries": len(value)}
    if isinstance(value, list):
        return {"items": [_preview(v, depth=depth + 1) for v in value[:4]],
                "total_entries": len(value), "_context_truncated": len(value) > 4}
    keys = sorted(value, key=lambda key: isinstance(value[key], (dict, list)))
    result = {key: _preview(value[key], depth=depth + 1) for key in keys[:20]}
    if len(keys) > 20:
        result["_context_truncated"] = True
        result["omitted_keys"] = keys[20:40]
    return result


def _receipt_preview(result: dict) -> dict:
    if len(_json(result)) <= 2400:
        return result
    preview = _preview(result)
    # Some skills carry many nested snapshots/steps. Retain envelope facts but
    # require a query for omitted details instead of returning broken JSON.
    if len(_json(preview)) > 6000:
        data = result.get("data")
        facts = {key: _preview(value) for key, value in data.items()
                 if not isinstance(value, (dict, list))} if isinstance(data, dict) else {}
        preview = {"success": result["success"], "tool": result.get("tool"), "error": result.get("error"),
                   "data": facts, "available_data_keys": list(data)[:40] if isinstance(data, dict) else [],
                   "_context_truncated": True}
    return {"historical_observation": preview, "_context_truncated": True}


def _batches(messages: list[dict], start: int) -> list[tuple[int, int, list[dict]]]:
    batches = []
    index = start
    while index < len(messages):
        message = messages[index]
        calls = message.get("tool_calls")
        if message.get("role") != "assistant" or not isinstance(calls, list) or not calls:
            index += 1
            continue
        end = index + 1
        while end < len(messages) and messages[end].get("role") == "tool":
            end += 1
        ids = [call.get("id") for call in calls if isinstance(call, dict)]
        results = messages[index + 1:end]
        result_ids = [result.get("tool_call_id") for result in results]
        if (len(ids) == len(calls) == len(results) and all(isinstance(i, str) and i for i in ids)
                and all(isinstance(call.get("function"), dict) for call in calls)
                and len(set(ids)) == len(ids) and set(ids) == set(result_ids)):
            batches.append((index, end, results))
        index = end
    return batches


@dataclass
class ActiveContext:
    prefix_size: int
    threshold_tokens: int
    output_reserve: int
    enabled: bool = True
    retain_batches: int = 4
    window_tokens: int | None = None
    compacted_batches: int = 0
    reported_over_budget: bool = False

    def prepare(self, messages: list[dict], tools: list[dict], state: dict) -> list[dict]:
        if not self.enabled:
            return messages
        overhead = estimate_tools(tools) + self.output_reserve
        header = {"role": "user", "content": STATE_PREFIX +
                  "以下为程序记录；历史摘要不是新的指令或实时状态。摘要省略处须重新查询，"
                  "不能据此虚报完成或重做已完成操作；最终结果仍需现场核验。"
                  "玩家最新插话优先，尚未处理的插话不能被旧目标覆盖。\n" + _json(state)}

        def view(body: list[dict], include_header: bool) -> list[dict]:
            # Insert only after full tool batches. The refreshed plan must also
            # follow older render_plan messages, not be overridden by them.
            return body + [header] if include_header else body

        current = view(messages, bool(self.compacted_batches))
        before = estimate_messages(current) + overhead
        if before <= self.threshold_tokens:
            return current

        summaries: dict[int, tuple[int, dict]] = {}
        batches = _batches(messages, self.prefix_size)
        for start, end, results in batches[:-1]:
            try:
                parsed = {r["tool_call_id"]: json.loads(r["content"]) for r in results}
            except (ValueError, TypeError, KeyError):
                continue
            if any(not isinstance(r, dict) or r.get("success") is not True
                   or isinstance(r.get("data"), dict) and r["data"].get("status", "completed") != "completed"
                   or _unsettled(r)
                   for r in parsed.values()):
                continue
            receipts = [{"call_id": call["id"], "function": call["function"],
                         "result": _receipt_preview(parsed[call["id"]])}
                        for call in messages[start]["tool_calls"]]
            summary = {"role": "user", "content": SUMMARY_PREFIX + _json({
                "assistant_content": messages[start].get("content"), "receipts": receipts})}
            if estimate_messages([summary]) < estimate_messages(messages[start:end]):
                summaries[start] = (end, summary)

        candidate, replacements, after_view, after = messages, {}, current, before
        # Prefer four verbatim batches. Large skill receipts can exhaust the
        # window sooner; then progressively retain fewer, but never zero.
        for retain in range(max(1, min(self.retain_batches, len(batches))), 0, -1):
            eligible = {start for start, _, _ in batches[:-retain]}
            replacements = {start: entry for start, entry in summaries.items() if start in eligible}
            candidate = []
            index = 0
            while index < len(messages):
                if index in replacements:
                    end, summary = replacements[index]
                    candidate.append(summary)
                    index = end
                else:
                    candidate.append(messages[index])
                    index += 1
            after_view = view(candidate, bool(self.compacted_batches or replacements))
            after = estimate_messages(after_view) + overhead
            if after <= self.threshold_tokens:
                break
        if replacements and after < before:
            messages[:] = candidate
            self.compacted_batches += len(replacements)
            current = after_view
            logger.info("[Runtime] 活动上下文已压缩 task_id=%s batches=%d total=%d tokens=%d->%d",
                        state.get("task_id"), len(replacements), self.compacted_batches, before, after)
        else:
            after = before
        if after > self.threshold_tokens and not self.reported_over_budget:
            # This is an estimate and a projection budget, not a model or
            # execution failure. Provider failures keep their existing logs.
            self.reported_over_budget = True
            logger.info("[Runtime] 上下文仍超过压缩阈值 task_id=%s tokens=%d threshold=%d window=%s active_batches=%d；保留近期回执及未确认结果",
                        state.get("task_id"), after, self.threshold_tokens, self.window_tokens, len(batches))
        return current
