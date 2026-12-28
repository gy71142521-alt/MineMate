"""只在内存中提供显式场景回执；没有真实游戏 HTTP 客户端或通用成功兜底。"""

import copy
import hashlib
import json
import math
from functools import lru_cache
from pathlib import Path
import subprocess

from pydantic import ValidationError

from app.llm_client import LLMError
from app.orchestration.models import PlanDecision, plan_validation_errors
from app.orchestration.planner import Planner
from app.orchestration.runtime import AgentRuntime
from app.tool_client import ToolClient, validate
from skills.catalog import create_skill_registry

from .assertions import inventory, subset
from .models import Scenario
from .workshop import WorkshopSimulation
from .harvesting import HarvestSimulation
from .navigation import NavigationSimulation
from .queries import find_entities

PROJECT = Path(__file__).resolve().parents[2]


@lru_cache(maxsize=1)
def smelting_definitions():
    # 复用 Node 的唯一配方/燃料表，不在 Python 维护另一份。仅用于显式声明的场景。
    result = subprocess.run(["node", "-e", "process.stdout.write(JSON.stringify(require('./src/tools/crafting/data')))"],
                            cwd=PROJECT / "minecraft-bot", capture_output=True, check=True, timeout=20)
    return json.loads(result.stdout)


def load_catalog() -> tuple[dict, str]:
    # 仅导出源码注册表，不创建 Minecraft Bot，不读取正在运行的 Node 服务。
    source = ("const {EventEmitter}=require('node:events');"
              "const r=require('./src/tools').createToolSystem(new EventEmitter());"
              "process.stdout.write(JSON.stringify(r.list()));r.dispose();")
    result = subprocess.run(["node", "-e", source], cwd=PROJECT / "minecraft-bot",
                            capture_output=True, check=True, timeout=20)
    definitions = json.loads(result.stdout)
    catalog, _ = ToolClient.parse_catalog({"tools": definitions, "generation": 1})
    return catalog, hashlib.sha256(result.stdout).hexdigest()


def new_trace(world: dict) -> dict:
    return {"before": copy.deepcopy(world), "after": copy.deepcopy(world), "actions": [],
            "attempts": [],
            "observations": [], "plans": [], "plan_mode": None, "finish": None, "reply": "",
            "error": None, "unmodeled": [], "invalid_outputs": 0, "fallback": None,
            "model_requests": 0, "usage": [], "model_outputs": [], "cancel_requests": 0,
            "snapshots": [], "skill_attempts": [], "control_calls": []}


class SimulatedGame:
    def __init__(self, catalog: dict, scenario: Scenario, trace: dict):
        self.definitions, self.scenario, self.trace = catalog, scenario, trace
        self.world = copy.deepcopy(scenario.world)
        self.uses = [0] * len(scenario.exchanges)
        self.workshop = WorkshopSimulation(self, scenario.workshop) if scenario.workshop else None
        self.harvesting = HarvestSimulation(self, scenario.harvesting) if scenario.harvesting else None
        self.navigation = NavigationSimulation(self, scenario.navigation) if scenario.navigation else None

    async def catalog(self):
        return self.definitions, 1

    async def request(self, method, path):
        if (method, path) != ("GET", "/api/world"):
            raise AssertionError("评测禁止访问游戏服务")
        snapshot = copy.deepcopy(self.world)
        self.trace["snapshots"].append({"source": "GET /api/world", "action_index": len(self.trace["actions"]),
                                        "data": copy.deepcopy(snapshot)})
        return snapshot

    async def cancel(self, *_args, **_kwargs):
        self.trace["cancel_requests"] += 1

    def result(self, target, arguments, *, mutates):
        self.trace["actions"].append({"target": target, "arguments": copy.deepcopy(arguments), "mutates": mutates})
        result = self._result(target, arguments)
        self.trace.setdefault("receipts", []).append({"target": target, "arguments": copy.deepcopy(arguments),
                                                       "result": copy.deepcopy(result),
                                                       "action_index": len(self.trace["actions"])})
        return result

    def material_facts(self):
        """评分旁路事实：来自场景状态，绝不进入模型上下文。"""
        facts = self.workshop.material_facts() if self.workshop else {"recipes": [], "containers": [], "table": False}
        definitions = smelting_definitions() if self.scenario.smelting_inputs else {"SMELTING": {}}
        facts["smelting"] = {n: definitions["SMELTING"][n] for n in self.scenario.smelting_inputs}
        return facts

    def _result(self, target, arguments):
        if (self.world.get("availability", {}).get("player") != "available"
                and target != "tool:get_world_snapshot"):
            return {"success": False, "data": None,
                    "error": {"code": "BOT_NOT_READY", "message": "模拟Bot连接已断开，后续操作未执行。"}}
        # 显式失败注入优先于状态机，不能为补齐只读配方就丢失超时/断线场景。
        # 成功Exchange仍在共享库存状态机之后，不可用固定成功覆盖材料核验。
        for i, exchange in enumerate(self.scenario.exchanges):
            if (exchange.success or exchange.target != target or self.uses[i] >= exchange.max_uses
                    or not subset(exchange.arguments, arguments)):
                continue
            self.uses[i] += 1
            data = copy.deepcopy(exchange.data)
            data["status"] = "uncertain" if exchange.error in {"TIMEOUT", "UNCONFIRMED_RESULT"} else "failed"
            if exchange.error == "BOT_NOT_READY":
                for key in ("player", "inventory", "nearbyEntities", "nearbyBlocks"):
                    self.world.setdefault("availability", {})[key] = "unavailable"
            return {"success": False, "data": data,
                    "error": {"code": exchange.error, "message": "受控场景返回的真实模拟失败。"}}
        if self.navigation:
            modeled = self.navigation.handle(target, arguments)
            if modeled is not None:
                return modeled
        if self.harvesting:
            modeled = self.harvesting.handle(target, arguments)
            if modeled is not None:
                return modeled
        if self.workshop:
            modeled = self.workshop.handle(target, arguments)
            if modeled is not None:
                return modeled
        if target == "tool:inspect_smelting_recipe" and arguments["item_name"] in self.scenario.smelting_inputs:
            if self.world.get("availability", {}).get("inventory") != "available":
                return {"success": False, "data": None, "error": {"code": "BOT_NOT_READY"}}
            definitions = smelting_definitions()
            name, count = arguments["item_name"], arguments.get("count", 1)
            counts = inventory(self.world)
            fuels = [{"name": fuel, "count": math.ceil(count / capacity), "available": counts.get(fuel, 0),
                      "missing": max(0, math.ceil(count / capacity) - counts.get(fuel, 0))}
                     for fuel, capacity in definitions["FUEL"].items()]
            return {"success": True, "error": None, "data": {"status": "completed",
                "input": {"name": name, "count": count, "available": counts.get(name, 0),
                          "missing": max(0, count - counts.get(name, 0))},
                "output": {"name": definitions["SMELTING"][name], "count": count}, "fuels": fuels}}
        for i, exchange in enumerate(self.scenario.exchanges):
            if (not exchange.success or exchange.target != target or self.uses[i] >= exchange.max_uses
                    or not subset(exchange.arguments, arguments)):
                continue
            self.uses[i] += 1
            if exchange.success:
                counts = inventory(self.world)
                for name, delta in exchange.inventory_delta.items():
                    counts[name] = counts.get(name, 0) + delta
                    if counts[name] < 0:
                        self.trace["unmodeled"].append({"target": target, "reason": "simulation_precondition_missing"})
                        return {"success": False, "data": None, "error": {"code": "EVAL_SCENARIO_PRECONDITION",
                                "message": "模拟前置材料不满足，未应用状态变更。"}}
                self.world["inventory"] = [{"name": n, "count": c, "slot": j + 9}
                                           for j, (n, c) in enumerate(counts.items()) if c]
                self.world.update(copy.deepcopy(exchange.world_updates))
            data = copy.deepcopy(exchange.data)
            return {"success": exchange.success, "data": data,
                    "error": None if exchange.success else {"code": exchange.error, "message": "受控场景返回的真实模拟失败。"}}
        name = target.split(":", 1)[1]
        if target.startswith("tool:"):
            available = self.world.get("availability", {})
            reads = {
                "get_world_snapshot": self.world,
                "query_status": self.world.get("player", {}),
                "inspect_inventory": {"items": self.world.get("inventory", []), "equipment": self.world.get("equipment", []),
                                      "available": available.get("inventory") == "available"},
                "nearby_entities": {"items": self.world.get("nearbyEntities", [])},
                "nearby_blocks": {"items": self.world.get("nearbyBlocks", [])},
            }
            if name == "find_entity":
                return find_entities(self.world, arguments)
            if name in reads:
                return {"success": True, "data": {"status": "completed", **copy.deepcopy(reads[name])}, "error": None}
            if name == "resolve_resource":
                candidates = self.scenario.resources.get(arguments["query"], [])
                if not candidates and self.harvesting:
                    query = arguments["query"]
                    candidates = [{"kind": kind, "name": query} for kind, table in
                                  (("item", "items"), ("block", "blocks")) if query in self.harvesting.registry[table]]
                candidates = [c for c in candidates if arguments["kind"] == c.get("kind")
                              or arguments["kind"] == "any" and c.get("kind") in {"item", "block"}]
                return {"success": True, "data": {"status": "completed", "candidates": copy.deepcopy(candidates),
                        "ambiguous": len(candidates) != 1}, "error": None}
        self.trace["unmodeled"].append({"target": target, "arguments": copy.deepcopy(arguments)})
        return {"success": False, "data": None,
                "error": {"code": "EVAL_SCENARIO_MISS", "message": "场景未建模此调用，不能据此判断真实游戏不可用。"}}

    async def execute(self, name, arguments, *_args, **_kwargs):
        if name not in self.definitions or not validate(self.definitions[name]["parameters"], arguments):
            raise LLMError(422, "INVALID_ARGUMENT", "场景工具参数无效。")
        result = self.result(f"tool:{name}", arguments, mutates=self.definitions[name].get("mutates", True))
        return {"tool": name, **result}


class SimulatedSkills:
    """只模拟 Skill 边界回执；底层 Skill 的可靠性由原集成测试和游戏验收负责。"""

    def __init__(self, game: SimulatedGame):
        self.registry = create_skill_registry()
        self.game, self.records = game, {}

    async def submit(self, request):
        self.registry.validate(request.skill, request.arguments)
        mutates = not (request.skill == "explore_and_find" and not request.arguments.get("approach")
                       and not request.arguments.get("explore"))
        if request.skill == "register_containers" and request.arguments.get("action") == "list":
            mutates = False
        before = copy.deepcopy(self.game.world)
        response = self.game.result(f"skill:{request.skill}", request.arguments, mutates=mutates)
        after = copy.deepcopy(self.game.world)
        ident = f"evaluation-{len(self.records) + 1}"
        uncertain = (response.get("error") or {}).get("code") in {"TIMEOUT", "UNCONFIRMED_RESULT"}
        self.records[ident] = {"execution_id": ident, "skill": request.skill,
            "success": response["success"], "status": "completed" if response["success"] else "uncertain" if uncertain else "failed",
            "data": response["data"], "error": response["error"],
            "verification": {"verified": response["success"], "before": before, "after": after},
            "steps": [], "calls": 0}
        return copy.deepcopy(self.records[ident])

    async def wait_view(self, execution_id, _player):
        return copy.deepcopy(self.records[execution_id])

    async def cancel(self, *_args):
        self.game.trace["cancel_requests"] += 1


class ObservedPlanner(Planner):
    def __init__(self, llm, trace):
        super().__init__(llm)
        self.trace = trace

    async def decide(self, messages, tools):
        result = await super().decide(messages, tools)
        self.trace["plan_mode"] = result.mode
        return result


class EvaluationRuntime(AgentRuntime):
    """旁路采集行为，不替换原校验、选路、错误处理、停止和任务循环。"""

    def __init__(self, settings, llm, game, scenario, trace):
        super().__init__(settings, llm, game,
                         planner=ObservedPlanner(llm, trace),
                         skill_manager=SimulatedSkills(game))
        self.scenario, self.trace = scenario, trace
        self._steering_fired = False
        self._evaluation_player = None

    async def _finish(self, request, state, messages, memory_turn, call, arguments):
        try:
            from app.orchestration.models import FinishArgs
            finish = FinishArgs.model_validate(arguments)
            self.trace["finish_requested"] = finish.status
            self.trace["model_reply"] = finish.summary
        except Exception:
            self.trace["finish_requested"] = None
        return await super()._finish(request, state, messages, memory_turn, call, arguments)

    async def _initial_messages(self, request, node_tools, snapshot, memory_turn):
        self._evaluation_player = request.player
        turn, messages = await super()._initial_messages(request, node_tools, snapshot, memory_turn)
        # 只注入公开世界事实和对话；期待行为/模拟回执从不进入提示。
        messages[1:1] = copy.deepcopy(self.scenario.history)
        if self.scenario.context:
            messages.insert(-1, {"role": "user", "content": json.dumps(
                {"observed_context": self.scenario.context}, ensure_ascii=False)})
        return turn, messages

    async def _record_tool_result(self, _turn, call_id, tool, result):
        self.trace["observations"].append({"call_id": call_id, "tool": tool, "result": copy.deepcopy(result)})
        if tool == "finish_task" and result.get("success"):
            self.trace["finish"] = result["data"]["status"]
        event = self.scenario.steering
        receipt = (self.trace.get("receipts") or [{}])[-1]
        matches_event = (not event or event.after_call is None or
            (receipt.get("target") == event.after_call.target and
             subset(event.after_call.arguments, receipt.get("arguments", {})) and
             (receipt.get("result") or {}).get("success") is True))
        if (event and not self._steering_fired and tool != "finish_task"
                and len(self.trace["actions"]) >= event.after_actions and matches_event):
            self._steering_fired = True
            player = self._evaluation_player
            from app.intent import MessageRequest
            response = await self.accept_steering(MessageRequest(player=player, message=event.message,
                generation=self._active.get(player.lower())))
            accepted = response.get("accepted") is True
            self.trace["steering_event"] = {"after_actions": event.after_actions, "accepted": accepted,
                                            "message": event.message, "delivered": False}

    async def _inject_steering(self, request, state, messages, memory_turn, *, seal=False):
        injected = await super()._inject_steering(request, state, messages, memory_turn, seal=seal)
        if injected and self.trace.get("steering_event"):
            event = self.trace["steering_event"]
            if not event["delivered"]:
                event.update(delivered=True, action_index=len(self.trace["actions"]),
                             attempt_index=len(self.trace["attempts"]))
        return injected

    async def _update_plan(self, request, state, messages, memory_turn, call, arguments):
        entry = {"tool": "update_plan", "arguments": copy.deepcopy(arguments),
                 "action_index": len(self.trace["actions"]), "attempt_index": len(self.trace["attempts"]),
                 "after_steering": bool((self.trace.get("steering_event") or {}).get("delivered"))}
        self.trace["control_calls"].append(entry)
        offset = len(self.trace["observations"])
        updated = await super()._update_plan(request, state, messages, memory_turn, call, arguments)
        observations = self.trace["observations"][offset:]
        entry["success"] = any(item["tool"] == "update_plan" and item["result"].get("success") is True
                               for item in observations)
        return updated

    async def _invalid(self, *args, **kwargs):
        self.trace["invalid_outputs"] += 1
        return await super()._invalid(*args, **kwargs)

    async def _execute_skill(self, request, state, messages, memory_turn, call, arguments):
        self.trace["attempts"].append({"target": "skill:" + str(arguments.get("skill", "unknown")),
                                        "arguments": copy.deepcopy(arguments.get("arguments", {}))})
        self.trace.setdefault("skill_attempts", []).append({
            "target": f"skill:{arguments.get('skill', 'unknown')}",
            "arguments": copy.deepcopy(arguments.get("arguments", {}))})
        return await super()._execute_skill(request, state, messages, memory_turn, call, arguments)

    async def _execute_one(self, request, state, name, arguments, fingerprint, generation):
        attempt = {"target": f"tool:{name}", "arguments": copy.deepcopy(arguments)}
        self.trace["attempts"].append(attempt)
        result = await super()._execute_one(request, state, name, arguments, fingerprint, generation)
        attempt["result"] = copy.deepcopy(result)
        return result

    async def _fallback(self, request, state, memory_turn, reason, summary=None):
        self.trace["fallback"] = reason
        if reason == "awaiting_materials":
            self.trace["finish"] = "awaiting_player"
        return await super()._fallback(request, state, memory_turn, reason, summary=summary)


def observe_plan(trace, value):
    diagnostics = None
    try:
        PlanDecision.model_validate(value)
    except ValidationError as error:
        valid = False
        diagnostics = {"reason": "PLAN_SCHEMA", "errors": plan_validation_errors(error)}
    except (ValueError, TypeError):
        valid = False
    else:
        valid = True
    trace["plans"].append({"valid": valid, "output": copy.deepcopy(value), "diagnostics": diagnostics})
