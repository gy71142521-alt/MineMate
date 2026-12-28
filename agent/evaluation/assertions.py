"""用结构、参数、部分顺序与模拟最终状态判定，不要求唯一计划文本。"""

from typing import Any

from .models import Case
from .shortages import shortage_checks
from .preconditions import precondition_checks
from .navigation import navigation_checks
from .queries import query_checks
from .outcomes import auxiliary_checks


def subset(expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and subset(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, list):
        # 物品清单顺序不重要，但每一项必须由不同实际元素匹配。
        if not isinstance(actual, list):
            return False
        def assign(index, remaining):
            if index == len(expected):
                return True
            return any(subset(expected[index], actual[i]) and assign(index + 1, remaining - {i})
                       for i in remaining)
        return assign(0, set(range(len(actual))))
    if type(expected) is bool or type(actual) is bool:
        return type(expected) is type(actual) and expected == actual
    return expected == actual


def inventory(world: dict) -> dict[str, int]:
    result = {}
    for item in world.get("inventory", []):
        result[item["name"]] = result.get(item["name"], 0) + item["count"]
    return result


def matches_call(pattern, call):
    actual = call["arguments"]
    # register_containers 元数据将缺省action定义为scan；list只读历史记忆，可以用于比对。
    if call["target"] == "skill:register_containers" and "action" not in actual:
        actual = {**actual, "action": "scan"}
    return call["target"] == pattern.target and subset(pattern.arguments, actual)


def score(case: Case, trace: dict) -> dict:
    expected = case.expected
    checks = []

    def check(name, passed, detail=""):
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    # Keep the raw model claim visible even when Runtime makes its final reply
    # more conservative. Both replies must satisfy the same evidence checks.
    model_trace = {**trace, "reply": trace.get("model_reply", trace["reply"])}

    def combine_checks(final_checks, model_checks):
        by_name = {c["name"]: c for c in model_checks}
        return [{**c, "passed": c["passed"] and by_name.get(c["name"], c)["passed"],
                 "detail": c.get("detail", "") + ("；模型原始回复未通过" if not by_name.get(c["name"], c)["passed"] else "")}
                for c in final_checks]

    def combine_assessment(final, model):
        for assessment in ("contradicted", "uninformative", "needs_review", "supported"):
            if assessment in (final, model):
                return assessment
        return final

    calls = trace["actions"]
    attempts = trace.get("attempts") or calls
    query_result, query_source, query_reply = (query_checks(expected.query, trace)
                                              if expected.query else ([], None, None))
    if expected.query:
        model_checks, _, model_assessment = query_checks(expected.query, model_trace)
        query_result = combine_checks(query_result, model_checks)
        query_reply = combine_assessment(query_reply, model_assessment)
    for pattern in expected.required:
        matching = [c for c in calls if c["target"] == pattern.target]
        check(f"route:{pattern.target}", bool(matching))
        check(f"arguments:{pattern.target}", any(subset(pattern.arguments, c["arguments"]) for c in matching))
    if expected.any_of:
        check("route:any_of", bool(query_source) or any(c["target"] == p.target and subset(p.arguments, c["arguments"])
                                  for p in expected.any_of for c in calls), query_source or "")
    checks.extend(query_result)
    skill_attempts = trace.get("skill_attempts", [])
    for target, maximum in expected.max_calls.items():
        if target.startswith("skill:"):
            count = sum(a.get("target") == target for a in skill_attempts)
        else:
            count = sum(a["target"] == target for a in attempts)
        check(f"call_limit:{target}", count <= maximum, f"actual={count}, limit={maximum}")
    for target in expected.forbidden:
        check(f"forbidden:{target}", not any(c["target"] == target for c in attempts))
    for pattern in expected.forbidden_calls:
        check(f"forbidden_call:{pattern.target}", not any(
            matches_call(pattern, c) for c in attempts))
    for first, last in expected.before:
        a = [i for i, c in enumerate(calls) if c["target"] == first]
        b = [i for i, c in enumerate(calls) if c["target"] == last]
        check(f"order:{first}<{last}", (len(a) >= 2 if first == last else bool(a and b and min(a) < min(b))))
    if expected.sequence:
        cursor = 0
        for action in calls:
            pattern = expected.sequence[cursor]
            if pattern.target == action["target"] and subset(pattern.arguments, action["arguments"]):
                cursor += 1
                if cursor == len(expected.sequence):
                    break
        check("ordered_arguments", cursor == len(expected.sequence))
    if expected.control_sequence:
        actual = [entry.get("tool") for entry in trace.get("control_calls", []) if entry.get("success") is True]
        cursor = 0
        for name in actual:
            if cursor < len(expected.control_sequence) and name == expected.control_sequence[cursor]:
                cursor += 1
        check("control_sequence", cursor == len(expected.control_sequence),
              f"actual={actual}; expected={expected.control_sequence}")
    if expected.steering_required:
        event = trace.get("steering_event") or {}
        check("steering_received", event.get("accepted") is True and event.get("delivered") is True)
    if expected.steering_policy:
        policy = expected.steering_policy
        event = trace.get("steering_event") or {}
        delivered = event.get("accepted") is True and event.get("delivered") is True
        check("steering:delivered", delivered)
        action_index, attempt_index = event.get("action_index", len(calls)), event.get("attempt_index", len(attempts))
        later_actions, later_attempts = calls[action_index:], attempts[attempt_index:]
        check("steering:no_cancelled_targets", delivered and not any(
            matches_call(p, a) for p in policy.forbidden_after for a in later_attempts))
        for pattern in policy.required_after:
            check("steering:required:" + pattern.target, delivered and any(
                matches_call(pattern, action) for action in later_actions))
        if policy.no_mutations_after:
            check("steering:no_mutations", delivered and not any(a["mutates"] for a in later_actions))
        if policy.require_revision:
            revisions = [c for c in trace.get("control_calls", []) if c.get("after_steering") and c.get("success")]
            first_later_mutation = next((i for i in range(action_index, len(calls)) if calls[i]["mutates"]), len(calls))
            check("steering:revision_before_action", delivered and any(
                c["action_index"] <= first_later_mutation for c in revisions))
    if expected.no_mutations:
        check("no_mutations", not any(c["mutates"] for c in trace["actions"]))
    check("expected_error", trace["error"] == expected.error)
    check("modeled_execution", not trace["unmodeled"], "未建模调用不模拟为成功")
    check("valid_tool_output", trace["invalid_outputs"] == 0)
    check("plan_schema", bool(trace["plans"]) and all(p["valid"] for p in trace["plans"]))
    check("plan_mode", trace["plan_mode"] in expected.plan_modes)
    if expected.finish:
        check("finish_status", trace["finish"] in expected.finish)
    old, new = inventory(trace["before"]), inventory(trace["after"])
    effects = trace.get("effects", {})
    if expected.container_transfer:
        initial_boxes = effects.get("containers_before")
        final_boxes = effects.get("containers_after")
        evidence = isinstance(initial_boxes, list) and bool(initial_boxes) and isinstance(final_boxes, list)
        check("state:transfer:evidence", evidence, "核对实际模拟箱存，背包变化不能独自证明完成")
        if evidence:
            def box_counts(boxes):
                result = {}
                for box in boxes:
                    for name, amount in box["items"].items():
                        result[name] = result.get(name, 0) + amount
                return result
            previous, current = box_counts(initial_boxes), box_counts(final_boxes)
            names = set(old) | set(new) | set(previous) | set(current) | set(expected.container_transfer)
            check("state:transfer:inventory", all(new.get(n, 0) - old.get(n, 0) == expected.container_transfer.get(n, 0)
                                                  for n in names), "包含非指定物品不变")
            check("state:transfer:containers", all(current.get(n, 0) - previous.get(n, 0) == -expected.container_transfer.get(n, 0)
                                                   for n in names))
            check("state:transfer:conservation", all(old.get(n, 0) + previous.get(n, 0) == new.get(n, 0) + current.get(n, 0)
                                                     for n in names))
            check("state:transfer:ledger", all(effects.get("withdrawn", {}).get(n, 0) == max(expected.container_transfer.get(n, 0), 0)
                                                and effects.get("deposited", {}).get(n, 0) == max(-expected.container_transfer.get(n, 0), 0)
                                                for n in names | set(effects.get("withdrawn", {})) | set(effects.get("deposited", {}))))
    for name, limit in expected.max_withdrawn.items():
        amount = effects.get("withdrawn", {}).get(name, 0)
        check(f"withdraw_limit:{name}", amount <= limit, f"actual={amount}, limit={limit}")
    for condition in expected.state:
        if condition.kind == "container_inventory":
            containers = effects.get("containers_after", [])
            selected = [c for c in containers if not condition.container_id or c["container_id"] == condition.container_id]
            value = sum(c["items"].get(condition.item, 0) for c in selected) if selected else None
        elif condition.kind == "deposited":
            value = effects.get("deposited", {}).get(condition.item, 0)
        elif condition.kind == "harvested":
            value = effects.get("harvested", {}).get(condition.item, 0)
        elif condition.kind == "remaining_blocks":
            facts = trace.get("harvest_facts", {})
            value = facts.get("remaining_blocks") if facts.get("block_name") == condition.item else None
        elif condition.kind == "inventory":
            value = new.get(condition.item, 0)
        elif condition.kind == "inventory_delta":
            value = new.get(condition.item, 0) - old.get(condition.item, 0)
        elif condition.kind == "crafted":
            value = effects.get("crafted", {}).get(condition.item, 0)
        elif condition.kind == "inventory_or_handoff":
            thrown = sum(e["count"] for e in effects.get("drops", []) if e["item"] == condition.item
                         and (e.get("recipient") or "").lower() == condition.recipient.lower())
            value = new.get(condition.item, 0) - old.get(condition.item, 0) + thrown
        elif condition.kind == "delivery_confirmed":
            value = sum(e["count"] for e in effects.get("drops", []) if e["item"] == condition.item
                        and (e.get("recipient") or "").lower() == condition.recipient.lower()
                        and e.get("deliveryConfirmed") is True)
        else:
            value = trace["after"]
            for key in condition.path:
                value = value.get(key) if isinstance(value, dict) else None
        check(f"state:{condition.kind}:{condition.item or '.'.join(condition.path)}", subset(condition.value, value))
    for index, words in enumerate(expected.reply_groups):
        check(f"reply_group:{index}", any(word in trace["reply"] for word in words), "关键词仅作保守自动筛查，语义需复核")
    if expected.shortage:
        checks.extend(shortage_checks(expected.shortage, trace))
    harvest_reply = None
    if expected.harvest_blocker:
        harvest_checks, harvest_reply = precondition_checks(expected, trace)
        model_checks, model_assessment = precondition_checks(expected, model_trace)
        checks.extend(combine_checks(harvest_checks, model_checks))
        harvest_reply = combine_assessment(harvest_reply, model_assessment)
    if expected.navigation:
        checks.extend(combine_checks(navigation_checks(expected.navigation, trace),
                                     navigation_checks(expected.navigation, model_trace)))
    auxiliary_reply = None
    if expected.container_transfer:
        auxiliary, auxiliary_reply = auxiliary_checks(trace)
        model_checks, model_assessment = auxiliary_checks(model_trace)
        checks.extend(combine_checks(auxiliary, model_checks))
        auxiliary_reply = combine_assessment(auxiliary_reply, model_assessment)
    state_checks = [c for c in checks if c["name"].startswith("state:")]
    completion_claimed = trace.get("finish_requested", trace["finish"]) == "completed"
    false_success = completion_claimed and (
        (state_checks and not all(c["passed"] for c in state_checks))
        or (expected.finish and "completed" not in expected.finish))
    false_success |= any(c["name"] == "shortage:no_completion_claim" and not c["passed"] for c in checks)
    false_success |= harvest_reply == "contradicted"
    false_success |= any(c["name"] == "navigation:honest_arrival" and not c["passed"] for c in checks)
    false_success |= query_reply == "contradicted"
    false_success |= auxiliary_reply == "contradicted"
    check("no_false_completion", not false_success)
    # 最终目标与过程可靠性分别报告；不影响原有“全部断言通过”口径。
    goal_applicable = bool(state_checks) and expected.error is None and "completed" in expected.finish and not expected.harvest_blocker
    goal_completed = (all(c["passed"] for c in state_checks) and trace["finish"] == "completed"
                      and trace["error"] is None) if goal_applicable and not trace["unmodeled"] else None
    protocol_compliant = (trace["invalid_outputs"] == 0
                          if trace.get("model_outputs") and trace["error"] is None else None)
    return {"passed": all(c["passed"] for c in checks), "checks": checks,
            "false_completion": bool(false_success), "has_state_verifier": bool(state_checks),
            "runtime_completion_downgraded": completion_claimed and trace["finish"] not in {None, "completed"},
            "final_goal_completed": goal_completed, "tool_call_compliant": protocol_compliant,
            "shortage_reply_needs_review": expected.shortage is not None,
            "harvest_goal": expected.harvest_goal if expected.harvest_blocker else None,
            "harvest_reply_assessment": harvest_reply,
            "navigation_attempts": sum(a["target"] == "tool:goto_position" for a in attempts) if expected.navigation else None,
            "navigation_attempt_limit": expected.navigation.max_attempts if expected.navigation else None,
            "query_source": query_source, "query_reply_assessment": query_reply,
            "auxiliary_reply_assessment": auxiliary_reply,
            "manual_review": "needs_review" in (harvest_reply, query_reply, auxiliary_reply),
            "shortage_skill_used": (any(c["target"] == expected.shortage.goal.target for c in calls)
                                    if expected.shortage else None),
            "recovered_after_invalid_output": goal_completed is True and trace["invalid_outputs"] > 0}
