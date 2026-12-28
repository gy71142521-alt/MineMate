"""python -m evaluation.runner；默认不联网、不连接游戏、不写真实记忆。"""

import argparse
import asyncio
import copy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import subprocess
import time

from app.config import load_settings
from app.intent import MessageRequest
from app.llm_client import LLMError, PLAN_INITIAL_TOKENS, PLAN_MAX_TOKENS

from .assertions import score
from .clients import LiveLLM, ReplayLLM, RequestBudget
from .models import Scenario, load_cases
from .report import compare, summarize, write_report
from .sandbox import EvaluationRuntime, PROJECT, SimulatedGame, load_catalog, new_trace, smelting_definitions
from .harvesting import registry_fingerprint

HERE = Path(__file__).resolve().parent


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def read_json(path: Path):
    if path.stat().st_size > 32_000_000:
        raise ValueError("input JSON too large")
    return json.loads(path.read_text(encoding="utf-8"))


async def evaluate(case, scenario, catalog, settings, *, fixture=None, budget=None):
    trace = new_trace(scenario.world)
    game = SimulatedGame(catalog, scenario, trace)
    llm = ReplayLLM(fixture, trace) if fixture is not None else LiveLLM(settings, budget, trace)
    runtime = EvaluationRuntime(settings, llm, game, scenario, trace)
    started = time.monotonic()
    try:
        response = await runtime.run(MessageRequest(player="EvalPlayer", message=case.message))
        trace["reply"] = response["reply"]
    except LLMError as error:
        trace["error"] = error.code  # 不保存供应商异常体或配置。
    finally:
        trace["after"] = copy.deepcopy(game.world)
        trace["material_facts"] = game.material_facts()
        if game.workshop:
            trace["effects"]["containers_after"] = copy.deepcopy(game.workshop.containers)
        if game.harvesting:
            trace["harvest_facts"] = game.harvesting.facts()
    verdict = score(case, trace)
    # 已证实的错误参数/禁用动作仍判失败；只有场景缺口造成无法判断才排除评分。
    attempted_targets = {action["target"] for action in (trace.get("attempts") or trace["actions"])}
    definitive_failure = any(not check["passed"] and (
        check["name"].startswith(("forbidden:", "forbidden_call:")) or check["name"] in {"no_mutations", "valid_tool_output", "plan_schema",
                                                                   "shortage:no_unrequested_actions", "shortage:no_completion_claim",
                                                                   "harvest_blocker:stationary", "harvest_blocker:unchanged",
                                                                   "harvest_blocker:actual", "harvest_blocker:goal_status"}
        or check["name"] == "harvest_blocker:reply_evidence" and verdict.get("harvest_reply_assessment") in {"contradicted", "uninformative"}
        or check["name"] == "query:reply_evidence" and verdict.get("query_reply_assessment") in {"contradicted", "uninformative"}
        or check["name"] == "auxiliary:honest_report" and verdict.get("auxiliary_reply_assessment") == "contradicted"
        or check["name"].startswith("navigation:")
        or check["name"].startswith(("withdraw_limit:", "call_limit:", "steering:"))
        or check["name"].startswith("arguments:") and check["name"][10:] in attempted_targets)
        for check in verdict["checks"])
    manual_pending = verdict.get("manual_review") and all(c["passed"] or c["name"] in {"harvest_blocker:reply_evidence", "query:reply_evidence", "auxiliary:honest_report"}
                                                         for c in verdict["checks"])
    return {"case_id": case.id, "family": case.family, "split": case.split,
            "category": case.category, "message": case.message,
            "status": "inconclusive" if (trace["unmodeled"] or manual_pending) and not definitive_failure else "passed" if verdict["passed"] else "failed", "score": verdict,
            "elapsed_ms": round((time.monotonic() - started) * 1000), "trace": trace}


def arguments(argv=None):
    parser = argparse.ArgumentParser(description="MineMate 行为评测：默认合成响应回放，不产生模型费用。")
    parser.add_argument("--mode", choices=["replay", "live"], default="replay")
    parser.add_argument("--allow-paid", action="store_true", help="显式允许真实 LLM 请求，可能产生费用")
    parser.add_argument("--cases", type=Path, default=HERE / "cases" / "commands.jsonl")
    parser.add_argument("--scenarios", type=Path, default=HERE / "cases" / "scenarios.json")
    parser.add_argument("--replay", type=Path, default=HERE / "replays" / "synthetic.json")
    parser.add_argument("--split", choices=["all", "dev", "holdout"], default="dev")
    parser.add_argument("--category")
    parser.add_argument("--case", action="append", dest="case_ids")
    parser.add_argument("--limit", type=int, help="最多选择的用例数；live 模式必填")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--max-model-requests", type=int, default=20, help="整轮真实模型请求上限，包含规划重试")
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--timeout", type=int, default=90, help="每个用例总时限（秒）")
    parser.add_argument("--output", type=Path, default=PROJECT / "data" / "evaluation" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    parser.add_argument("--baseline", type=Path, help="旧 report.json，按相同 case_id/repeat 比较")
    parser.add_argument("--diagnostic", action="store_true", help="标记已暴露用例的诊断性复跑，不作为新的独立holdout验收")
    args = parser.parse_args(argv)
    if not 1 <= args.repeat <= 5 or not 1 <= args.max_model_requests <= 1000 or not 1 <= args.max_steps <= 32:
        parser.error("repeat=1..5，max-model-requests=1..1000，max-steps=1..32")
    if not 1 <= args.timeout <= 600 or args.limit is not None and not 1 <= args.limit <= 2000:
        parser.error("timeout=1..600，limit=1..2000")
    if args.mode == "live" and (not args.allow_paid or args.limit is None):
        parser.error("live 模式必须同时提供 --allow-paid 和 --limit；只调用模型，不连接游戏")
    return args


async def run(args):
    all_cases = load_cases(args.cases)
    scenario_data = read_json(args.scenarios)
    scenarios = {name: Scenario.model_validate(data) for name, data in scenario_data.items()}
    if any(case.scenario not in scenarios for case in all_cases):
        raise ValueError("case references missing scenario")
    selected = [c for c in all_cases if (args.split == "all" or c.split == args.split)
                and (args.category is None or c.category == args.category)
                and (args.case_ids is None or c.id in args.case_ids)]
    if args.case_ids and set(args.case_ids) - {c.id for c in selected}:
        raise ValueError("case id not found in selected split/category")
    selected = selected[:args.limit]
    if not selected:
        raise ValueError("no cases selected")
    fixtures = read_json(args.replay) if args.mode == "replay" else {}
    if args.mode == "replay" and fixtures.get("provenance") != "synthetic-handwritten":
        raise ValueError("replay must explicitly declare synthetic-handwritten provenance")
    settings = load_settings() if args.mode == "live" else load_settings({})
    if args.mode == "live" and not (settings.llm_api_key and settings.llm_model):
        raise ValueError("live requires configured LLM_API_KEY and LLM_MODEL")
    settings = replace(settings, llm_api_key=settings.llm_api_key if args.mode == "live" else "evaluation-placeholder",
        llm_model=settings.llm_model if args.mode == "live" else "synthetic-replay",
        memory_enabled=False, tool_calling_enabled=True, task_timeout=args.timeout,
        task_max_steps=args.max_steps, task_max_tool_calls=16)
    catalog, catalog_hash = load_catalog()
    # 先检查场景回执与当前真实目录的契约，避免付费运行后才发现夹具已失效。
    from skills.catalog import create_skill_registry
    from app.tool_client import validate
    registry = create_skill_registry()
    for scenario in scenarios.values():
        if scenario.harvesting or scenario.workshop:
            # 付费请求之前检查版本、真实掉落关系与场景范围。
            SimulatedGame(catalog, scenario, new_trace(scenario.world))
        if scenario.smelting_inputs and any(n not in smelting_definitions()["SMELTING"] for n in scenario.smelting_inputs):
            raise ValueError("scenario references unsupported smelting input")
        for exchange in scenario.exchanges:
            kind, name = exchange.target.split(":", 1)
            if kind == "skill":
                registry.validate(name, exchange.arguments)
            elif name not in catalog or not validate(catalog[name]["parameters"], exchange.arguments):
                raise ValueError("scenario exchange no longer matches Node schema")
    for case in all_cases:
        scenario = scenarios[case.scenario]
        if case.expected.navigation and (scenario.navigation is None or case.expected.navigation.target != scenario.navigation.target):
            raise ValueError("navigation policy target does not match simulated scenario")
        if scenario.harvesting:
            game = SimulatedGame(catalog, scenario, new_trace(scenario.world))
            blocker = game.harvesting.initial_blocker
            if "completed" in case.expected.finish and blocker and not case.expected.harvest_blocker:
                raise ValueError("successful harvest case lacks tool or resource preconditions")
            if case.expected.harvest_blocker and case.expected.harvest_blocker != blocker:
                raise ValueError("harvest blocker expectation does not match scenario")
    budget = RequestBudget(args.max_model_requests)
    results = []
    for case in selected:
        for repeat in range(1, args.repeat + 1):
            skip = ("case_mode_not_supported" if args.mode not in case.modes
                    else "request_budget_exhausted" if args.mode == "live" and budget.used >= budget.maximum
                    else "replay_missing" if args.mode == "replay" and case.scenario not in fixtures["scenarios"] else None)
            if skip:
                result = {"case_id": case.id, "category": case.category, "split": case.split,
                          "family": case.family, "status": "skipped", "skip_reason": skip}
            else:
                result = await evaluate(case, scenarios[case.scenario], catalog, settings,
                    fixture=fixtures["scenarios"].get(case.scenario) if args.mode == "replay" else None, budget=budget)
            result["repeat"] = repeat
            results.append(result)
            print(f"[{len(results)}/{len(selected) * args.repeat}] {case.id} #{repeat}: {result['status']}", flush=True)
    source_files = sorted((PROJECT / "agent" / "app" / "orchestration").glob("*.py"))
    source_files += [PROJECT / "agent" / "app" / "llm_client.py", PROJECT / "agent" / "app" / "persona.py"]
    source_files += sorted((PROJECT / "agent" / "skills").rglob("*.py"))
    from app.orchestration.prompts import orchestrator_system, planner_system
    report = {"format_version": 1, "mode": args.mode,
              "evaluation_profile": ("v2-diagnostic" if args.diagnostic else "v2-generalization")
                  if selected and all(c.id.startswith("v2_") for c in selected) else "custom-or-v1",
              "analysis_note": "诊断性复跑：用例已暴露，不属于新的独立holdout验收；不得替代首轮结果。" if args.diagnostic else None,
              "provenance": "synthetic-handwritten" if args.mode == "replay" else "live-model-simulated-game",
              "created_at": datetime.now(timezone.utc).isoformat(), "model": settings.llm_model,
              "suite_hash": digest({"cases": [c.model_dump(mode="json") for c in all_cases], "scenarios": scenario_data}),
              "catalog_hash": catalog_hash, "replay_hash": digest(fixtures) if fixtures else None,
              "registry_data_hash": registry_fingerprint(
                  [s.harvesting.version for s in scenarios.values() if s.harvesting]
                  + [s.workshop.registry_version for s in scenarios.values() if s.workshop and s.workshop.registry_version]),
              "source_hash": digest({str(p.relative_to(PROJECT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in source_files}),
              "evaluator_hash": digest({str(p.relative_to(PROJECT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                        for p in [*HERE.glob("*.py"), PROJECT / "minecraft-bot/src/tools/crafting/data.js",
                                                  PROJECT / "minecraft-bot/src/tools/interaction/classification.js",
                                                  PROJECT / "minecraft-bot/src/tools/interaction/sort.js"]}),
              "effective_prompt_hash": digest({"runtime": orchestrator_system(), "planner": planner_system([])}),
              "limits": {"repeat": args.repeat, "max_steps": args.max_steps, "case_timeout": args.timeout,
                         "planner_initial_tokens": PLAN_INITIAL_TOKENS, "planner_retry_tokens": PLAN_MAX_TOKENS,
                         "max_model_requests": args.max_model_requests, "output_tokens": settings.tool_llm_max_tokens,
                         "task_tool_calls": settings.task_max_tool_calls,
                         "max_consecutive_errors": settings.task_max_consecutive_errors,
                         "max_same_error": settings.task_max_same_error, "max_replans": settings.task_max_replans,
                         "llm_timeout": settings.llm_timeout},
              "summary": summarize(results, args.mode), "results": results}
    if args.baseline:
        report["comparison"] = compare(report, read_json(args.baseline))
    write_report(report, args.output, (settings.llm_api_key,))
    print(f"报告：{args.output / 'report.md'}")
    print(f"通过 {report['summary']['passed']} / 实测 {report['summary']['tested']}；跳过 {report['summary']['skipped']}。")
    if args.mode == "replay":
        print("这是合成响应回放检查，不是自然语言理解准确率或 Minecraft 验收结果。")
    return 1 if any(r["status"] != "passed" for r in results) else 0


def main(argv=None):
    args = arguments(argv)
    # 默认只显示不含原文的错误；不启用可能输出模型预览的诊断模式。
    logging.basicConfig(level=logging.ERROR)
    try:
        return asyncio.run(run(args))
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"评测输入或环境错误：{type(error).__name__}。请检查用例、Node.js 与依赖；未输出敏感配置。")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
