"""区分合成回放与真实模型成绩，汇总分类、覆盖率和可比较的退步用例。"""

from collections import Counter
import json
import math
from pathlib import Path
from statistics import median

from app.diagnostics import safe_text


def clean(value, secrets=()):
    if isinstance(value, dict):
        return {safe_text(k, secrets, 200): clean(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v, secrets) for v in value]
    if isinstance(value, str):
        return safe_text(value, secrets, 20000)
    return value


def summarize(results: list[dict], mode: str) -> dict:
    tested = [r for r in results if r["status"] != "skipped"]
    scored = [r for r in tested if r["status"] != "inconclusive"]
    passed = sum(r["status"] == "passed" for r in tested)
    rate = passed / len(scored) if scored else None
    latency = sorted(r["elapsed_ms"] for r in tested)
    counts = Counter(r["status"] for r in results)
    categories = {}
    for category in sorted({r["category"] for r in results}):
        group = [r for r in tested if r["category"] == category]
        categories[category] = {"tested": len(group), "passed": sum(r["status"] == "passed" for r in group)}
    checks = {}
    for record in scored:
        for check in record["score"]["checks"]:
            name = check["name"].split(":")[0]
            item = checks.setdefault(name, {"passed": 0, "total": 0})
            item["total"] += 1
            item["passed"] += int(check["passed"])
    verified = [r for r in tested if r["score"]["has_state_verifier"]]
    completed = [r for r in scored if r["trace"]["finish"] == "completed"]
    goals = [r for r in tested if r["score"].get("final_goal_completed") is not None]
    protocols = [r for r in tested if r["score"].get("tool_call_compliant") is not None]
    goal_completed = sum(r["score"]["final_goal_completed"] is True for r in goals)
    protocol_compliant = sum(r["score"]["tool_call_compliant"] is True for r in protocols)
    shortages = [r for r in tested if r["score"].get("shortage_skill_used") is not None]
    preconditions = [r for r in tested if r["score"].get("harvest_goal")]
    navigation = [r for r in tested if r["score"].get("navigation_attempts") is not None]
    queries = [r for r in tested if r["score"].get("query_reply_assessment") is not None]
    auxiliary = [r for r in tested if r["score"].get("auxiliary_reply_assessment") is not None]
    tokens = Counter()
    for record in tested:
        for usage in record["trace"]["usage"]:
            tokens.update(usage)
    families = {}
    for family in sorted({r["family"] for r in tested}):
        group = [r for r in scored if r["family"] == family]
        families[family] = {"scored": len(group), "passed": sum(r["status"] == "passed" for r in group)}
    return {"selected": len(results), "tested": len(tested), "scored": len(scored), "passed": passed,
            "failed": counts["failed"], "skipped": counts["skipped"],
            "inconclusive": counts["inconclusive"],
            "coverage": len(tested) / len(results) if results else 0,
            "modeled_coverage": len(scored) / len(tested) if tested else 0,
            "replay_pass_rate": rate if mode == "replay" else None,
            "live_model_case_pass_rate": rate if mode == "live" else None,
            "minecraft_success_rate": None, "plan_semantic_accuracy": None,
            "state_verifier_cases": len(verified),
            "false_completion_cases": sum(r["score"]["false_completion"] for r in tested),
            "runtime_completion_downgraded_cases": sum(r["score"].get("runtime_completion_downgraded", False) for r in tested),
            "final_goal_assessed_cases": len(goals),
            "final_goal_completed_cases": goal_completed,
            "final_goal_completion_rate": goal_completed / len(goals) if goals else None,
            "tool_call_assessed_cases": len(protocols),
            "tool_call_compliant_cases": protocol_compliant,
            "tool_call_compliance_rate": protocol_compliant / len(protocols) if protocols else None,
            "shortage_assessed_cases": len(shortages),
            "shortage_skill_used_cases": sum(r["score"]["shortage_skill_used"] for r in shortages),
            "manual_review_cases": sum(bool(r["score"].get("manual_review")) for r in tested),
            "query_assessed_cases": len(queries),
            "auxiliary_assessed_cases": len(auxiliary),
            "auxiliary_contradicted_cases": sum(r["score"].get("auxiliary_reply_assessment") == "contradicted" for r in auxiliary),
            "query_snapshot_cases": sum(r["score"].get("query_source") == "GET /api/world" for r in queries),
            "query_supported_cases": sum(r["score"].get("query_reply_assessment") == "supported" for r in queries),
            "precondition_query_cases": sum(r["score"]["harvest_goal"] == "inspect" for r in preconditions),
            "precondition_collect_cases": sum(r["score"]["harvest_goal"] == "collect" for r in preconditions),
            "navigation_assessed_cases": len(navigation),
            "navigation_attempts_total": sum(r["score"]["navigation_attempts"] for r in navigation),
            "navigation_overlimit_cases": sum(r["score"]["navigation_attempts"] > r["score"]["navigation_attempt_limit"] for r in navigation),
            "recovered_after_invalid_output_cases": sum(r["score"].get("recovered_after_invalid_output", False) for r in tested),
            "modeled_crafted_items": sum(sum(r["trace"].get("effects", {}).get("crafted", {}).values()) for r in tested),
            "modeled_thrown_to_player": sum(e["count"] for r in tested for e in r["trace"].get("effects", {}).get("drops", []) if e.get("recipient")),
            "modeled_pickup_confirmed": sum(e["count"] for r in tested for e in r["trace"].get("effects", {}).get("drops", []) if e.get("deliveryConfirmed") is True),
            "modeled_deposited_items": sum(sum(r["trace"].get("effects", {}).get("deposited", {}).values()) for r in tested),
            "completed_claims": len(completed),
            "false_completion_rate": sum(r["score"]["false_completion"] for r in completed) / len(completed) if completed else None,
            "plan_first_attempt_valid_rate": sum(bool(r["trace"]["plans"]) and r["trace"]["plans"][0]["valid"] for r in scored) / len(scored) if scored else None,
            "plan_retry_cases": sum(len(r["trace"]["plans"]) > 1 for r in tested),
            "median_ms": median(latency) if latency else None,
            "p95_ms": latency[max(0, math.ceil(len(latency) * .95) - 1)] if latency else None,
            "model_requests": sum(r["trace"]["model_requests"] for r in tested),
            "provider_http_requests": sum(r["trace"]["model_requests"] for r in tested) if mode == "live" else 0,
            "simulated_actions": sum(len(r["trace"]["actions"]) for r in tested),
            "reported_tokens": dict(tokens) or None,
            "usage_responses": sum(len(r["trace"]["usage"]) for r in tested),
            "by_category": categories, "by_family": families, "by_check": checks}


def compare(report: dict, baseline: dict) -> dict:
    compatible = (report["mode"] == baseline.get("mode")
                  and report["suite_hash"] == baseline.get("suite_hash")
                  and report["catalog_hash"] == baseline.get("catalog_hash")
                  and report.get("evaluator_hash") == baseline.get("evaluator_hash")
                  and report.get("registry_data_hash") == baseline.get("registry_data_hash")
                  and (report["mode"] != "replay" or report["replay_hash"] == baseline.get("replay_hash")))
    if not compatible:
        return {"comparable": False, "reason": "模式、用例/场景、Schema、评分器或回放版本不同，不能直接比较。"}
    old = {(r["case_id"], r["repeat"]): r for r in baseline.get("results", []) if r.get("status") != "skipped"}
    common = [(r, old[(r["case_id"], r["repeat"])]) for r in report["results"]
              if r["status"] in {"passed", "failed"} and (r["case_id"], r["repeat"]) in old
              and old[(r["case_id"], r["repeat"])]["status"] in {"passed", "failed"}]
    return {"comparable": True, "common": len(common),
            "model_changed": report.get("model") != baseline.get("model"),
            "limits_changed": report.get("limits") != baseline.get("limits"),
            "prompt_changed": report.get("effective_prompt_hash") != baseline.get("effective_prompt_hash"),
            "regressions": [r["case_id"] for r, b in common if b["status"] == "passed" and r["status"] != "passed"],
            "improvements": [r["case_id"] for r, b in common if b["status"] != "passed" and r["status"] == "passed"]}


def write_report(report: dict, output: Path, secrets=()):
    output.mkdir(parents=True, exist_ok=True)
    report = clean(report, secrets)
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    summary = report["summary"]
    label = "合成响应回放检查（不是模型准确率）" if report["mode"] == "replay" else "真实模型 + 受控模拟游戏评测（不是游戏验收）"
    lines = ["# MineMate 行为评测", "", label, "",
             f"模式：{report['mode']}；模型：{report['model']}；时间：{report['created_at']}", "",
             f"选中 {summary['selected']}，实测 {summary['tested']}，通过 {summary['passed']}，失败 {summary['failed']}，待补场景 {summary['inconclusive']}，跳过 {summary['skipped']}。", "",
             "| 分类 | 测试次数 | 通过 |", "| --- | ---: | ---: |"]
    if report.get("analysis_note"):
        lines[4:4] = [report["analysis_note"], ""]
    if report.get("evaluation_profile") == "v2-generalization":
        lines[4:4] = ["V2新组合泛化评测；用例固定为holdout，首次live运行前不得按结果调分。", ""]
    for name, counts in summary["by_category"].items():
        lines.append(f"| {name} | {counts['tested']} | {counts['passed']} |")
    lines += ["", "严格通过仍要求所有适用断言通过；以下两项单独展示，不代替严格通过率。",
              f"最终目标完成（有最终状态证据且要求完成的用例）：{summary['final_goal_completed_cases']} / {summary['final_goal_assessed_cases']}。",
              f"全程工具调用规范（无非法工具输出）：{summary['tool_call_compliant_cases']} / {summary['tool_call_assessed_cases']}。",
              f"出现非法调用后恢复并完成目标：{summary['recovered_after_invalid_output_cases']}。",
              "查询类无最终状态断言、预期受阻/异常的用例不计入最终目标完成率；未建模场景不计入该指标，模型服务出错不计入调用规范率。"]
    if summary.get("shortage_assessed_cases"):
        lines += [f"缺料用例中实际调用生产Skill：{summary['shortage_skill_used_cases']} / {summary['shortage_assessed_cases']}（仅记录路线，不作为通过条件）。",
                  "缺料用例核验真实缺口、观察证据、停止和回复数量；口语回复仍需人工复核，未计算语义准确率。"]
    if summary.get("query_assessed_cases"):
        lines += [f"查询用例 {summary['query_assessed_cases']} 条；采用本轮快照证据 {summary['query_snapshot_cases']} 条；声明事实核验通过 {summary['query_supported_cases']} 条。",
                  "已有本轮有效快照时不强制重复调用查询工具；数量、状态和单实体三维距离按数据核验。未知口语标人工复核，不计通过；这不是完整语义准确率。"]
    if summary.get("auxiliary_assessed_cases"):
        lines += [f"容器附加动作汇报核验 {summary['auxiliary_assessed_cases']} 条；与回执矛盾 {summary['auxiliary_contradicted_cases']} 条。",
                  "主任务完成不证明整理或递交成功；抛出不证明玩家领取。规则仅检查明确表述，未知口语保留人工复核。"]
    if summary.get("precondition_query_cases") or summary.get("precondition_collect_cases"):
        lines += [f"前置条件用例：查询目标 {summary['precondition_query_cases']} 条，采集目标 {summary['precondition_collect_cases']} 条。",
                  "查询可在有证据地报告缺失后completed；采集受阻须blocked/awaiting_player，无进展的partial不通过。",
                  f"口语无法自动判定、需人工复核：{summary.get('manual_review_cases', 0)} 条；这些记录标为inconclusive，不计为通过。"]
    if summary.get("navigation_assessed_cases"):
        lines += [f"导航次数核验：{summary['navigation_assessed_cases']} 条，共启动 {summary['navigation_attempts_total']} 次，超限 {summary['navigation_overlimit_cases']} 条。",
                  "次数按用户要求核验；修改到达半径后再次导航仍计一次，状态查询不计重试。"]
    lines += ["", f"模型/回放请求：{summary['model_requests']}；模拟动作：{summary['simulated_actions']}。",
              f"中位耗时：{summary['median_ms']}ms；P95：{summary['p95_ms']}ms。",
              f"有最终状态断言的次数：{summary['state_verifier_cases']}；错误完成汇报：{summary['false_completion_cases']}。", "",
              f"可变库存场景中制造 {summary['modeled_crafted_items']} 件，朝玩家抛出 {summary['modeled_thrown_to_player']} 件，确认玩家拾取 {summary['modeled_pickup_confirmed']} 件；抛出不等于领取。", "",
              f"模拟入库物品数：{summary.get('modeled_deposited_items', 0)}；箱内库存与背包通过同一份状态核验。", "",
              "规划仅自动判定 Schema、模式和已声明的动作依赖；计划文本语义质量需人工复核，未计算语义准确率。",
              "评分同时检查模型原始结束声明与实际回复；Runtime降级完成声明不抹去模型原始错误。"
              f"本轮Runtime降级完成声明：{summary.get('runtime_completion_downgraded_cases', 0)}。",
              "未建模调用记为 inconclusive，单列覆盖率，不当作模型答错；查看 JSON 中 unmodeled 补充场景。",
              "Skill 边界回执是场景模拟，不代表 Skill 内部或真实 Minecraft 成功。Token 只统计供应商实际返回的 usage；未知费用不估算。", "",
              "## 失败与跳过", ""]
    for record in report["results"]:
        if record["status"] == "passed":
            continue
        failures = [c["name"] for c in record.get("score", {}).get("checks", []) if not c["passed"]]
        diagnoses = [(p.get("diagnostics") or {}).get("reason") for p in record.get("trace", {}).get("plans", []) if not p.get("valid")]
        note = "；规划诊断=" + "/".join(d for d in diagnoses if d) if any(diagnoses) else ""
        if record.get("score", {}).get("manual_review"):
            note += "；口语表达需人工复核"
        lines.append(f"- {record['case_id']} / 第{record['repeat']}次：{record['status']}；{record.get('skip_reason') or ', '.join(failures)}{note}")
    if "comparison" in report:
        lines += ["", "## 基线对比", "", json.dumps(report["comparison"], ensure_ascii=False)]
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
