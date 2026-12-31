import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock

from app.config import load_settings
from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import DeterministicSummarizer, InMemoryEventStore, MemoryConfig, MemoryManager
from app.orchestration import AgentRuntime, PlanDecision, PlanStep
from app.orchestration.runtime import RuntimeState
from app.tool_loop import ToolCall
from skills.catalog import create_skill_registry
from skills.runtime import SkillSubmissionRejected


def empty_schema():
    return {"type": "object", "properties": {}, "required": [], "additionalProperties": False}


def demo_definition():
    return {"name": "demo", "description": "demo", "parameters": empty_schema()}


def tool_call(name, arguments=None, identity="call1"):
    return {"id": identity, "type": "function", "function": {
        "name": name,
        "arguments": json.dumps({} if arguments is None else arguments),
    }}


def finish_call(summary="搞定了。", identity="finish1", status="completed"):
    return tool_call("finish_task", {"status": status, "summary": summary}, identity)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def test_prospect_return_note_requires_actual_entrance_and_plan_completion(self):
        from app.orchestration.runtime import prospect_return_note
        entrance = {"x": 2, "y": 100, "z": 7}
        actual = {"returned": True, "feet": entrance}
        check = {"criterion": "mining_scope_verified", "passed": True, "observed": actual}
        data = {"strategy": "prospect", "returned": True, "last_entrance": entrance}
        result = {"success": True, "data": {"skill": "mine_vein", "status": "completed", "data": data,
                  "verification": {"verified": True, "checks": [check]}}}
        plan = PlanDecision(mode="plan", goal="采矿", steps=[
            PlanStep(title="采煤", success_criteria="煤够了", status="done"),
            PlanStep(title="采铁", success_criteria="铁够了")])
        self.assertIn("继续其余目标", prospect_return_note(result, plan))
        plan.steps[1].status = "done"
        self.assertIn("原计划步骤均已完成", prospect_return_note(result, plan))
        for obj, key, bad in ((data, "strategy", "region"), (data, "returned", False),
                              (check, "passed", False), (actual, "feet", {**entrance, "y": 101}),
                              (result, "success", False), (result["data"], "status", "uncertain")):
            previous = obj[key]
            obj[key] = bad
            self.assertIsNone(prospect_return_note(result, plan))
            obj[key] = previous

    def test_house_verification_consumes_intermediate_planks_and_batch_errors_are_not_success(self):
        from app.orchestration.checks import Evidence
        evidence = Evidence()
        self.assertIsNotNone(evidence.check("盖个小房子", {}))
        for skill in ("craft_item", "build_house"):
            evidence.observe("execute_skill", {"success": True, "data": {
                "skill": skill, "status": "completed", "verification": {"verified": True},
                "data": {"item_name": "oak_planks", "requested_increase": 12} if skill == "craft_item" else {},
            }}, True)
        self.assertIsNone(evidence.check("盖个小房子", {}))
        evidence.observe("excavate_region_batch", {"success": True, "data": {
            "phase": "enter", "entryReached": False, "status": "completed", "error": {"code": "NO_SUPPORT"}
        }}, True)
        self.assertIsNotNone(evidence.check("返回地面", {}))

    def test_skill_observation_preserves_verification_and_failures_without_duplicate_snapshots(self):
        from app.orchestration.runtime import skill_observation
        step = {"tool": "mine_block", "status": "failed", "before": {"player": {}}, "after": {},
                "result": {"error": {"code": "OUT_OF_RANGE"}}}
        original = {"data": {"verification": {"verified": False}, "steps": [step], "calls": 1}}
        observation = skill_observation(original)
        self.assertEqual(observation["data"]["steps"], [
            {"tool": "mine_block", "status": "failed", "error": {"code": "OUT_OF_RANGE"}}])
        self.assertEqual(observation["data"]["verification"], {"verified": False})
        self.assertIn("before", original["data"]["steps"][0])
        verification = original["data"]["verification"]
        verification["verified"] = True
        verification["before"] = {"availability": {"inventory": "available"},
                                  "inventory": [{"name": "oak_planks", "count": 3}]}
        verification["after"] = {"availability": {"inventory": "available"},
                                 "inventory": [{"name": "oak_slab", "count": 6}]}
        self.assertEqual(skill_observation(original)["data"]["inventory_after"], {"oak_slab": 6, "oak_planks": 0})

    def runtime(self, planner_mode="direct", **overrides):
        task_config = {
            "task_timeout": 5, "task_max_steps": 6, "task_max_tool_calls": 8,
            "task_max_consecutive_errors": 3, "task_max_same_error": 2,
            "task_max_replans": 3, "task_max_text_only": 2,
        }
        task_config.update(overrides)
        settings = replace(
            load_settings({}), llm_api_key="unit-secret", llm_model="mock",
            tool_calling_enabled=True, **task_config,
        )
        llm = AsyncMock()
        client = AsyncMock()
        client.catalog.return_value = ({"demo": demo_definition()}, 1)
        client.request.return_value = {"player": {"health": 20}}
        client.execute.return_value = {"success": True, "tool": "demo",
                                       "data": {"status": "completed"}, "error": None}
        planner = AsyncMock()
        if planner_mode == "plan":
            planner.decide.return_value = PlanDecision(mode="plan", goal="完成演示", steps=[
                PlanStep(title="第一步", success_criteria="真实结果完成"),
                PlanStep(title="第二步", success_criteria="任务结束"),
            ])
        else:
            planner.decide.return_value = PlanDecision(mode="direct", reason="简单")
        return AgentRuntime(settings, llm, client, memory=None, planner=planner), llm, client

    async def test_direct_task_executes_tools_and_finishes_explicitly(self):
        runtime, llm, client = self.runtime()
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("demo")]},
            {"tool_calls": [finish_call("都弄好了。")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertEqual(result["reply"], "都弄好了。")
        self.assertEqual(client.execute.await_count, 1)
        self.assertEqual(client.cancel.await_count, 0)

    async def test_incomplete_explicit_coordinates_are_blocked_before_node_request(self):
        runtime, _, client = self.runtime()
        from app.orchestration.runtime import RuntimeState
        for message in ("去坐标100 64", "前往X100、Y64", "走到100 64那里", "前往坐标"):
            state = RuntimeState()
            result = await runtime._execute_one(MessageRequest(player="Steve", message=message), state,
                "goto_position", {"x": 100, "y": 64, "z": 64}, "same-fingerprint", 1)
            self.assertEqual(result["error"]["code"], "INCOMPLETE_COORDINATES", message)
            self.assertEqual(state.tool_calls, 1)
        self.assertEqual(client.execute.await_count, 0)

    async def test_bot_not_ready_blocks_all_later_mutating_node_tools(self):
        runtime, _, client = self.runtime()
        from app.orchestration.runtime import RuntimeState
        state = RuntimeState(mutating_tools={"demo", "place_block"})
        client.execute.return_value = {"success": False, "tool": "demo", "data": None,
                                       "error": {"code": "BOT_NOT_READY", "message": "断线"}}
        first = await runtime._execute_one(MessageRequest(player="Steve", message="放一个方块"), state,
                                           "demo", {}, "first", 1)
        await runtime._observe(state, first, "demo", "first")
        second = await runtime._execute_one(MessageRequest(player="Steve", message="放一个方块"), state,
                                            "place_block", {}, "second", 1)
        self.assertEqual(second["error"]["code"], "BOT_NOT_READY")
        self.assertEqual(client.execute.await_count, 1)

    async def test_uncertain_skill_result_blocks_same_skill_retry_in_turn(self):
        runtime, llm, client, skills = self.skill_runtime()
        skills.submit.side_effect = None
        skills.submit.return_value = {"execution_id": "uncertain-1", "skill": "craft_item", "status": "uncertain",
            "success": False, "data": {}, "verification": {"verified": False},
            "error": {"code": "UNCONFIRMED_RESULT", "message": "未确认"}, "steps": [], "calls": 1}
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("execute_skill", {"skill": "craft_item", "arguments": {"item_name": "iron_leggings", "count": 1}}, identity="skill1")]},
            {"tool_calls": [tool_call("execute_skill", {"skill": "craft_item", "arguments": {"item_name": "iron_leggings", "count": 1, "table_position": {"x": 3, "y": 64, "z": 0}}}, identity="skill2")]},
            {"tool_calls": [finish_call("合成未确认成功，我先停下检查，不重复执行。", status="blocked")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="做一条铁裤子"))
        self.assertEqual(result["reply"], "合成未确认成功，我先停下检查，不重复执行。")
        self.assertEqual(skills.submit.await_count, 1)
        second_result = next(m for m in llm.tool_completion.call_args_list[2].args[0]
                             if m.get("role") == "tool" and "UNCERTAIN_SKILL_RETRY_BLOCKED" in m.get("content", ""))
        self.assertIsNotNone(second_result)

    async def test_complete_coordinates_and_entity_navigation_are_not_blocked(self):
        from app.orchestration.coordinate_guard import incomplete_coordinate_navigation
        for message in ("去坐标100 64 200", "前往X100、Y64、Z200", "走到100,64,200", "带我去新箱子旁边"):
            self.assertFalse(incomplete_coordinate_navigation(message), message)

    async def test_failed_auxiliary_action_reminder_follows_complete_tool_batch(self):
        runtime, llm, client = self.runtime()
        client.catalog.return_value = ({n: {**demo_definition(), "name": n} for n in ("sort_container", "demo")}, 1)
        client.execute.side_effect = [
            {"success": False, "tool": "sort_container", "data": None, "error": {"code": "WINDOW_CHANGED"}},
            {"success": True, "tool": "demo", "data": {"status": "completed"}, "error": None}]
        seen = []
        async def answer(messages, *_args, **_kwargs):
            seen.append(json.loads(json.dumps(messages)))
            if len(seen) == 1:
                return {"tool_calls": [tool_call("sort_container", identity="sort"), tool_call("demo", identity="other")]}
            return {"tool_calls": [finish_call("入库已完成，整理未确认。") ]}
        llm.tool_completion.side_effect = answer
        result = await runtime.run(MessageRequest(player="Steve", message="存好物品"))
        self.assertEqual(result["reply"], "入库已完成，整理未确认。")
        messages = seen[1]
        note = next(i for i, m in enumerate(messages) if "[编排器结果核验]" in (m.get("content") or ""))
        results = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        self.assertEqual(len(results), 2)
        self.assertGreater(note, max(results))
        self.assertIn("不能声称", messages[note]["content"])

    def test_auxiliary_notes_distinguish_throw_from_receipt(self):
        thrown = {"success": True, "data": {"status": "completed", "dropped": 3, "deliveryConfirmed": False}}
        self.assertIn("不证明玩家已拾取", AgentRuntime._outcome_note("drop_item", thrown))
        self.assertIn("未确认抛出", AgentRuntime._outcome_note("drop_item", {"success": False, "data": None}))
        self.assertIsNone(AgentRuntime._outcome_note("sort_container", {"success": True, "data": {"status": "completed", "verified": True}}))

    async def test_inventory_goal_does_not_imply_delivery_of_crafted_tools(self):
        from app.orchestration.models import Goal
        runtime, _, client = self.runtime()
        args = {"item_name": "stone_axe", "count": 1}
        for message, item, extra, allowed in (
            ("帮我做一把石斧", "stone_axe", {"recipient": "Steve"}, False),
            ("帮我做一把石斧，缺材料就自己去采", "stone_axe", {}, False),
            ("帮我做一把石斧", "stone_axe", {"if_full_for": "coal"}, True),
            ("帮我做一把石斧递给我", "stone_axe", {"recipient": "Steve"}, True),
            ("做一把石斧，把石斧丢掉", "stone_axe", {}, True),
            ("帮我做一把石斧", "oak_planks", {}, True),
        ):
            state = RuntimeState(mutating_tools={"drop_item"})
            state.evidence.goal = Goal(kind="inventory", required_skill="craft_item",
                                       verify_inventory=[{"item": item, "count": 1, "mode": "increase"}])
            client.execute.reset_mock()
            result = await runtime._execute_one(MessageRequest(player="Steve", message=message), state,
                "drop_item", {**args, **extra}, "drop", 1)
            self.assertEqual(client.execute.await_count, int(allowed))
            if not allowed:
                self.assertEqual(result["error"]["code"], "KEEP_CRAFTED_ITEM")

    async def test_explicit_drop_uses_real_tool_even_for_last_diamond(self):
        runtime, llm, client = self.runtime()
        schema = {"type": "object", "properties": {
            "item_name": {"type": "string"},
            "count": {"type": "integer", "minimum": 1, "maximum": 16}},
            "required": ["item_name", "count"], "additionalProperties": False}
        client.catalog.return_value = ({"drop_item": {
            "name": "drop_item", "description": "任意物品", "parameters": schema}}, 1)
        client.execute.return_value = {"success": True, "tool": "drop_item",
                                       "data": {"status": "completed", "dropped": 1}, "error": None}
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("drop_item", {"item_name": "diamond", "count": 1})]},
            {"tool_calls": [finish_call("丢出来了。")]}]
        result = await runtime.run(MessageRequest(player="Steve", message="丢出最后一个钻石"))
        self.assertEqual(result["reply"], "丢出来了。")
        self.assertEqual(client.execute.call_args.args[:2], ("drop_item", {"item_name": "diamond", "count": 1}))

    async def test_runtime_routes_registered_skill_and_returns_skill_evidence(self):
        class Registry:
            def list(self):
                return [{
                    "name": "craft_item", "description": "按真实配方合成物品。",
                    "parameters": {"type": "object", "properties": {"item_name": {"type": "string"},
                                                                            "count": {"type": "integer"}},
                                   "required": ["item_name", "count"]},
                }]

        class Skills:
            def __init__(self):
                self.registry = Registry()
                self.request = None

            async def submit(self, request):
                self.request = request
                return {"execution_id": "skill-1", "skill": request.skill, "status": "completed",
                        "success": True, "data": {"actualIncrease": 1}, "verification": {"verified": True},
                        "error": None, "steps": [{"tool": "craft_item", "status": "completed"}], "calls": 1}

            def view(self, execution_id, player):
                return {"execution_id": execution_id, "skill": "craft_item", "status": "completed",
                        "success": True, "data": {"actualIncrease": 1}, "verification": {"verified": True},
                        "error": None, "steps": [{"tool": "craft_item", "status": "completed"}], "calls": 1}

            async def cancel(self, execution_id, player):
                return self.view(execution_id, player)

            async def wait_view(self, execution_id, player):
                return self.view(execution_id, player)

        runtime, llm, client = self.runtime()
        skills = Skills()
        runtime.skill_manager = skills
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("execute_skill", {"skill": "craft_item",
                                                           "arguments": {"item_name": "crafting_table", "count": 1}})]},
            {"tool_calls": [finish_call("工作台做好了。")]},
        ]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await runtime.run(MessageRequest(player="Steve", message="做一个工作台"))
        selected = [line for line in logs.output if "[Skills] 模型选择" in line]
        self.assertEqual(len(selected), 1)
        self.assertIn("skill=craft_item", selected[0])
        self.assertIn('arguments={"count": 1, "item_name": "crafting_table"}', selected[0])
        self.assertIn("player=Steve call_id=call1", selected[0])
        self.assertEqual(result["reply"], "工作台做好了。")
        self.assertEqual(skills.request.skill, "craft_item")
        self.assertEqual(skills.request.arguments, {"item_name": "crafting_table", "count": 1})
        self.assertEqual(skills.request.goal, "做一个工作台")
        client.execute.assert_not_awaited()
        tool_messages = [m for m in llm.tool_completion.call_args_list[1].args[0] if m.get("role") == "tool"]
        self.assertTrue(tool_messages)
        self.assertIn("verified", tool_messages[-1]["content"])

    async def test_skill_selection_log_redacts_bounds_and_preserves_rejected_arguments(self):
        runtime, _, _ = self.runtime()
        runtime.skill_manager = AsyncMock()
        runtime.skill_manager.submit.side_effect = LLMError(422, "INVALID_SKILL_ARGUMENT", "参数无效。")
        arguments = {"skill": "gather_resource", "arguments": {
            "resource": "木头\nunit-secret", "z_extra": "x" * 2000}}
        call = ToolCall.model_validate(tool_call("execute_skill", arguments))
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            await runtime._execute_skill(MessageRequest(player="Steve", message="采集木头"),
                                         RuntimeState(), [], None, call, arguments)
        selected = [line for line in logs.output if "[Skills] 模型选择" in line]
        self.assertEqual(len(selected), 1)
        self.assertNotIn("unit-secret", selected[0])
        self.assertIn("[已隐藏]", selected[0])
        self.assertIn("木头", selected[0])
        self.assertNotIn("\n", selected[0])
        self.assertIn("…(+", selected[0])
        self.assertLess(len(selected[0]), 1500)
        self.assertEqual(arguments["arguments"]["resource"], "木头\nunit-secret")

    def skill_runtime(self, planner_mode="direct"):
        runtime, llm, client = self.runtime(planner_mode)
        skills = AsyncMock()
        skills.registry = create_skill_registry()

        async def submit(request):
            skills.registry.validate(request.skill, request.arguments)
            return {"execution_id": "route-skill-1", "skill": request.skill, "status": "completed",
                    "success": True, "data": {}, "verification": {"verified": True},
                    "error": None, "steps": [], "calls": 1}

        skills.submit.side_effect = submit
        runtime.skill_manager = skills
        definitions = {name: {**demo_definition(), "name": name}
                       for name in ("craft_item", "find_block", "mine_block", "place_block", "follow_player",
                                    "inspect_mining_route", "mine_route_block", "mine_vein_block")}
        client.catalog.return_value = (definitions, 1)
        return runtime, llm, client, skills

    async def test_arrival_once_in_new_area_only_resets_stalled_observations(self):
        from app.orchestration.models import Goal

        runtime, _, client = self.runtime()
        goal = Goal(kind="inventory", verify_inventory=[{"item": "coal", "count": 2, "mode": "at_least"}])

        def world(x, dimension="overworld"):
            return {"availability": {"player": "available"}, "player": {
                "dimension": dimension, "position": {"x": x, "y": 80, "z": -5}}}

        for status, final, expected in [
            ("arrived", world(22), True), ("arrived", world(0), False), ("running", world(22), False),
            ("arrived", world(22, "nether"), False), ("arrived", {}, False),
            ("failed", world(22), False), ("arrived", world(float("nan")), False),
        ]:
            client.request.reset_mock()
            client.request.return_value = final
            state = RuntimeState(tool_calls=10, llm_steps=6)
            state.evidence.goal = goal
            state.evidence.initial = world(-4)
            state.evidence.idle = 10
            result = {"success": True, "data": {"status": "completed", "movement": {"status": status}}}
            self.assertEqual(await runtime._new_search_area(state, result), expected)
            self.assertEqual(state.evidence.idle, 0 if expected else 10)
            self.assertEqual((state.tool_calls, state.llm_steps), (10, 6))
            self.assertIsNotNone(state.evidence.check("采集煤", final))
            state.evidence.idle = 10
            self.assertFalse(await runtime._new_search_area(state, result))
            self.assertEqual(client.request.await_count, int(status == "arrived"))

    async def test_house_requires_planned_harvest_before_placing_even_with_stock(self):
        from app.orchestration.models import Goal

        runtime, _, _, skills = self.skill_runtime()
        state = RuntimeState(goal_text="先自己采集木材，做成木板后盖小屋")
        state.evidence.goal = Goal(kind="action", required_skill="build_house")
        state.plan = PlanDecision(mode="plan", goal=state.goal_text, outcome=state.evidence.goal, steps=[
            PlanStep(title="采材", success_criteria="原木入包", skill="chop_tree"),
            PlanStep(title="做木板", success_criteria="木板够用", skill="craft_item"),
            PlanStep(title="盖小屋", success_criteria="核验小屋", skill="build_house")])
        state.evidence.actions.add("craft_item")
        state.evidence.observe("execute_skill", {"success": True, "data": {"skill": "gather_resource",
            "verification": {"verified": True}, "status": "completed", "data": {"collected": 0}}}, True)
        args = {"skill": "build_house", "arguments": {"size": 3, "block_name": "spruce_planks"}}
        messages = []
        for n in range(2):
            call = ToolCall.model_validate(tool_call("execute_skill", args, identity=f"house-{n}"))
            await runtime._execute_skill(MessageRequest(player="Steve", message=state.goal_text),
                                         state, messages, None, call, args)
            if n == 0:
                skills.submit.assert_not_awaited()
                self.assertIn("HARVEST_REQUIRED", str(messages))
                self.assertEqual(state.operation_ledger[-1]["status"], "rejected")
                state.evidence.observe("execute_skill", {"success": True, "data": {"skill": "chop_tree",
                    "status": "completed", "verification": {"verified": True}}}, True)
        skills.submit.assert_awaited_once()
        self.assertEqual(state.tool_calls, 2)
        self.assertIsNone(state.evidence.check(state.goal_text, {}))

    def test_house_reuses_stock_when_harvesting_is_conditional_or_excluded(self):
        from app.orchestration.checks import Evidence
        from app.orchestration.models import Goal

        evidence = Evidence(goal=Goal(kind="action", required_skill="build_house"),
                            actions={"build_house"}, verified_skills={"build_house"})
        build = PlanStep(title="建房", success_criteria="小屋建成", skill="build_house")
        collect = PlanStep(title="采材", success_criteria="木材入包", skill="chop_tree")
        plan = PlanDecision(mode="plan", goal="建房", steps=[collect, build])
        for text in ("用现有木材盖房，不够再去采集", "缺料就自己采集木头建房", "盖房不用自己再去采集"):
            self.assertFalse(evidence.missing_building_harvest(text, plan))
            self.assertIsNone(evidence.check(text, {}))
        self.assertTrue(evidence.missing_building_harvest("自己采集木材盖房", plan))
        self.assertIsNotNone(evidence.check("自己采集木材盖房", {}))
        evidence.historical_actions.add("chop_tree")
        self.assertFalse(evidence.missing_building_harvest("自己采集木材盖房", plan))
        evidence.historical_actions.clear()
        after = PlanDecision(mode="plan", goal="建房再采集", steps=[
            PlanStep(title="建房", success_criteria="小屋建成", skill="build_house"),
            PlanStep(title="采材", success_criteria="木材入包", skill="chop_tree")])
        self.assertFalse(evidence.missing_building_harvest("先盖房再采集木材", after))

    async def test_verified_final_crafts_skip_duplicates_after_real_quantity_recheck(self):
        from app.orchestration.models import Goal

        def world(n):
            return {"player": {"dimension": "overworld"}, "availability": {"inventory": "available"},
                    "inventory": [{"name": "stone_axe", "count": n}]}

        runtime, _, client, skills = self.skill_runtime()
        state = RuntimeState(goal_text="做两把石斧")
        state.evidence.initial = world(1)
        state.evidence.goal = Goal(kind="inventory", required_skill="craft_item",
                                   verify_inventory=[{"item": "stone_axe", "count": 2, "mode": "increase"}])
        state.plan = PlanDecision(mode="plan", goal=state.goal_text, outcome=state.evidence.goal, steps=[
            PlanStep(title="准备木棍", success_criteria="木棍够用", skill="craft_item"),
            PlanStep(title="做两把石斧", success_criteria="新增两把", skill="craft_item")])
        args = {"skill": "craft_item", "arguments": {"item_name": "stone_axe", "count": 1}}
        messages = []
        skills.submit.side_effect = [
            {"execution_id": f"craft-{n}", "skill": "craft_item", "status": "completed", "success": True,
             "data": {"item_name": "stone_axe"}, "error": None, "calls": 1, "steps": [],
             "verification": {"verified": True, "before": world(n), "after": world(n + 1)}}
            for n in [1, 2]]
        for index in range(3):
            client.request.return_value = world(index + 1)
            call = ToolCall.model_validate(tool_call("execute_skill", args, identity=f"call-{index}"))
            await runtime._execute_skill(MessageRequest(player="Steve", message=state.goal_text),
                                         state, messages, None, call, args)
            self.assertEqual(skills.submit.await_count, min(index + 1, 2))
            self.assertEqual("所有成品均已制作" in str(messages), index >= 1)
        self.assertIn("CRAFT_TARGET_MET", str(messages))
        self.assertEqual(state.operation_ledger[-1]["status"], "rejected")
        self.assertEqual(state.tool_calls, 3)
        self.assertIsNone(state.evidence.check(state.goal_text, world(3)))
        self.assertIsNotNone(state.evidence.check(state.goal_text, world(2)))
        client.request.return_value = {**world(3), "truncated": {"inventory": True}}
        refused = await runtime._check_repeat_craft(state.evidence, args["arguments"])
        self.assertEqual(refused["error"]["code"], "CRAFT_RECHECK_UNAVAILABLE")
        state.evidence.verified_crafts.add("stick")
        self.assertIsNone(await runtime._check_repeat_craft(state.evidence, {"item_name": "stick"}))
        client.request.return_value = world(2)
        self.assertIsNone(await runtime._check_repeat_craft(state.evidence, args["arguments"]))

    async def test_skill_internal_calls_preserve_evidence_without_charging_round(self):
        runtime, llm, client, skills = self.skill_runtime()
        runtime.settings = replace(runtime.settings, task_max_tool_calls=4, skill_max_tool_calls=128)
        skills.submit.side_effect = None
        skills.submit.return_value = {"execution_id": "many-calls", "skill": "craft_item",
            "status": "completed", "success": True, "error": None, "data": {},
            "verification": {"verified": True}, "steps": [{"tool": "inspect_recipe"}], "calls": 100}
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("execute_skill", {"skill": "craft_item", "arguments": {
                "item_name": "crafting_table", "count": 1}}, identity="skill1")]},
            {"tool_calls": [tool_call("execute_skill", {"skill": "craft_item", "arguments": {
                "item_name": "stick", "count": 4}}, identity="skill2")]},
            {"tool_calls": [tool_call("place_block")]},
            {"tool_calls": [finish_call("合成与放置完成。")]}]
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            result = await runtime.run(MessageRequest(player="Steve", message="合成并放置"))
        self.assertEqual(result["reply"], "合成与放置完成。")
        self.assertEqual(skills.submit.await_count, 2)
        for submitted in skills.submit.call_args_list:
            self.assertEqual(submitted.args[0].max_tool_calls, 128)
        client.execute.assert_awaited_once()
        observations = [json.loads(m["content"]) for m in llm.tool_completion.call_args.args[0]
                        if m.get("role") == "tool"]
        self.assertEqual([o["data"]["calls"] for o in observations if o["tool"] == "execute_skill"], [100, 100])
        self.assertIn("inspect_recipe", json.dumps(observations))
        self.assertTrue(any("internal_calls=100 internal_limit=128 round_calls=2 round_limit=4" in l
                            for l in logs.output))

    async def test_skill_gets_full_internal_budget_with_one_round_slot_left(self):
        runtime, _, _, skills = self.skill_runtime()
        runtime.settings = replace(runtime.settings, task_max_tool_calls=2, skill_max_tool_calls=64)
        state = RuntimeState(tool_calls=1)
        arguments = {"skill": "craft_item", "arguments": {"item_name": "stick", "count": 4}}
        call = ToolCall.model_validate(tool_call("execute_skill", arguments))
        await runtime._execute_skill(MessageRequest(player="Steve", message="合成木棍"),
                                     state, [], None, call, arguments)
        self.assertEqual(skills.submit.call_args.args[0].max_tool_calls, 64)
        self.assertEqual(state.tool_calls, 2)

    async def test_skill_failed_attempts_count_once_and_cannot_exceed_round_limit(self):
        for failure in (SkillSubmissionRejected(422, "INVALID_SKILL_ARGUMENT", "参数无效。"), RuntimeError("mock")):
            with self.subTest(failure=type(failure).__name__):
                runtime, _, _, skills = self.skill_runtime()
                runtime.settings = replace(runtime.settings, task_max_tool_calls=2)
                skills.submit.side_effect = failure
                state, messages = RuntimeState(), []
                arguments = {"skill": "craft_item", "arguments": {"item_name": "stick", "count": 4}}
                for i in range(3):
                    call = ToolCall.model_validate(tool_call("execute_skill", arguments, identity=f"skill{i}"))
                    await runtime._execute_skill(MessageRequest(player="Steve", message="合成木棍"),
                                                 state, messages, None, call, arguments)
                self.assertEqual(state.tool_calls, 2)
                if isinstance(failure, SkillSubmissionRejected):
                    self.assertEqual(skills.submit.await_count, 2)
                    self.assertFalse(state.effects_unsettled)
                else:
                    # A submitted operation with an unexpected error is not a
                    # safe retry. The refused retry still consumes one slot.
                    self.assertEqual(skills.submit.await_count, 1)
                    self.assertTrue(state.effects_unsettled)
                    self.assertTrue(state.uncertain)
                self.assertEqual(json.loads(messages[-1]["content"])["error"]["code"], "CALL_LIMIT")

    async def test_skill_internal_failure_keeps_real_call_count_and_error(self):
        runtime, _, _, skills = self.skill_runtime()
        skills.submit.side_effect = None
        skills.submit.return_value = {"execution_id": "limited", "skill": "craft_item",
            "status": "failed", "success": False, "data": {}, "calls": 64, "steps": [],
            "verification": None, "error": {"code": "CALL_LIMIT", "message": "内部调用预算已用尽。"}}
        state, messages = RuntimeState(), []
        arguments = {"skill": "craft_item", "arguments": {"item_name": "stick", "count": 4}}
        call = ToolCall.model_validate(tool_call("execute_skill", arguments))
        await runtime._execute_skill(MessageRequest(player="Steve", message="合成木棍"),
                                     state, messages, None, call, arguments)
        observed = json.loads(messages[-1]["content"])
        self.assertFalse(observed["success"])
        self.assertEqual(observed["error"]["code"], "CALL_LIMIT")
        self.assertEqual(observed["data"]["calls"], 64)
        self.assertEqual(state.tool_calls, 1)

    async def test_skill_first_catalog_and_dispatch_in_direct_and_plan_modes(self):
        examples = [
            ("craft_item", {"item_name": "iron_chestplate", "count": 1}),
            ("gather_resource", {"resource": "oak_log", "count": 4}),
            ("explore_and_find", {"target_kind": "block", "target": "crafting_table"}),
            ("smelt_item", {"item_name": "raw_iron", "count": 3}),
            ("mine_vein", {"resource": "raw_iron", "count": 3}),
            ("chop_tree", {"root_position": {"x": 3, "y": 64, "z": 0}}),
        ]
        for mode in ("direct", "plan"):
            for name, arguments in examples:
                with self.subTest(mode=mode, skill=name):
                    runtime, llm, client, skills = self.skill_runtime(mode)
                    llm.tool_completion.side_effect = [
                        {"tool_calls": [tool_call("execute_skill", {"skill": name, "arguments": arguments})]},
                        {"tool_calls": [finish_call()]},
                    ]
                    await runtime.run(MessageRequest(player="Steve", message="执行目标"))
                    selected = skills.submit.call_args.args[0]
                    self.assertEqual((selected.skill, selected.arguments), (name, arguments))
                    client.execute.assert_not_awaited()
                    visible = llm.tool_completion.call_args_list[0].args[1]
                    names = [tool["function"]["name"] for tool in visible]
                    self.assertEqual(names[0], "execute_skill")
                    self.assertNotIn("craft_item", names)
                    self.assertNotIn("find_block", names)
                    self.assertIn("mine_block", names)  # 精确坐标挖掘仍可调用。
                    for helper in ("inspect_mining_route", "mine_route_block", "mine_vein_block"):
                        self.assertNotIn(helper, names)
                    description = visible[0]["function"]["description"]
                    for field in ('"seed_position"', '"vein_radius"', '"max_route_steps"'):
                        self.assertIn(field, description)  # 第五个 Skill 的 Schema 不能被截断。
                    self.assertEqual(runtime.planner.decide.call_args.args[1], visible[:-2])

    async def test_old_memory_raw_craft_is_rejected_then_model_can_select_skill(self):
        runtime, llm, client, skills = self.skill_runtime()
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("craft_item")]},
            {"tool_calls": [tool_call("execute_skill", {"skill": "craft_item",
                                                        "arguments": {"item_name": "iron_chestplate"}})]},
            {"tool_calls": [finish_call()]},
        ]
        await runtime.run(MessageRequest(player="Steve", message="制作一个铁胸甲"))
        client.execute.assert_not_awaited()
        skills.submit.assert_awaited_once()
        history = llm.tool_completion.call_args_list[1].args[0]
        self.assertTrue(any("SKILL_REQUIRED" in m.get("content", "")
                            for m in history if m.get("role") == "tool"))

    async def test_mining_plan_does_not_fall_back_to_manual_shaft_from_old_history(self):
        from app.orchestration.models import Goal

        for explicit in (False, True):
            runtime, llm, client, _ = self.skill_runtime()
            catalog, _ = client.catalog.return_value
            catalog["terrain_step"] = {**demo_definition(), "name": "terrain_step"}
            goal = Goal(kind="inventory", required_skill="craft_item",
                        verify_inventory=[{"item": "stone_pickaxe", "mode": "increase", "count": 1}])
            runtime.planner.decide.return_value = PlanDecision(mode="plan", goal="采石做石镐", outcome=goal, steps=[
                PlanStep(title="采石", success_criteria="圆石入包", skill="mine_vein"),
                PlanStep(title="做石镐", success_criteria="石镐入包", skill="craft_item")])
            llm.tool_completion.side_effect = [
                {"tool_calls": [tool_call("terrain_step")]},
                {"tool_calls": [finish_call("还没做成。", status="blocked")]}]
            message = "逐格开路后再采石制作石镐" if explicit else "自己采石制作石镐"
            await runtime.run(MessageRequest(player="Steve", message=message))
            self.assertEqual(client.execute.await_count, int(explicit))
            history = llm.tool_completion.call_args_list[1].args[0]
            self.assertEqual(any("SKILL_REQUIRED" in m.get("content", "") for m in history
                                 if m.get("role") == "tool"), not explicit)

    async def test_workbench_placement_can_precede_crafting_skill(self):
        runtime, llm, client, skills = self.skill_runtime()
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("place_block")]},
            {"tool_calls": [tool_call("execute_skill", {"skill": "craft_item", "arguments": {
                "item_name": "iron_chestplate", "table_position": {"x": 1, "y": 64, "z": 0}}})]},
            {"tool_calls": [finish_call()]},
        ]
        await runtime.run(MessageRequest(player="Steve", message="制作一个铁胸甲"))
        self.assertEqual(client.execute.call_args.args[0], "place_block")
        self.assertEqual(client.execute.await_count, 1)
        skills.submit.assert_awaited_once()

    async def test_skill_failure_does_not_unlock_raw_craft(self):
        runtime, llm, client, skills = self.skill_runtime()
        skills.submit.side_effect = LLMError(409, "MATERIALS_MISSING", "材料不足。")
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("execute_skill", {"skill": "craft_item", "arguments": {
                "item_name": "iron_chestplate"}})]},
            {"tool_calls": [tool_call("craft_item")]},
            {"tool_calls": [finish_call(status="blocked")]},
        ]
        await runtime.run(MessageRequest(player="Steve", message="制作铁胸甲"))
        client.execute.assert_not_awaited()
        history = llm.tool_completion.call_args.args[0]
        for code in ("MATERIALS_MISSING", "SKILL_REQUIRED"):
            self.assertTrue(any(code in m.get("content", "") for m in history if m.get("role") == "tool"))

    async def test_smelt_start_requires_skill_but_status_take_still_execute(self):
        runtime, _, client = self.runtime()
        for action in ("start", "status", "take"):
            with self.subTest(action=action):
                client.execute.reset_mock()
                state = RuntimeState(preferred_skills={"smelt_item": "smelt_item"})
                result = await runtime._execute_one(MessageRequest(player="Steve", message="熔炼"),
                                                    state, "smelt_item", {"action": action}, action, 1)
                if action == "start":
                    self.assertEqual(result["error"]["code"], "SKILL_REQUIRED")
                    client.execute.assert_not_awaited()
                else:
                    client.execute.assert_awaited_once()

    async def test_no_skill_manager_preserves_raw_crafting(self):
        runtime, llm, client, _ = self.skill_runtime()
        runtime.skill_manager = None
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("craft_item")]},
            {"tool_calls": [finish_call()]},
        ]
        await runtime.run(MessageRequest(player="Steve", message="制作铁胸甲"))
        client.execute.assert_awaited_once()

    async def test_runtime_uses_planner_by_default(self):
        settings = replace(load_settings({}), llm_api_key="unit-secret", llm_model="mock",
                           tool_calling_enabled=True, task_timeout=5)
        llm = AsyncMock()
        client = AsyncMock()
        client.catalog.return_value = ({"demo": demo_definition()}, 1)
        client.request.return_value = {"player": {"health": 20}}
        llm.plan.return_value = {"mode": "plan", "goal": "完成演示", "steps": [
            {"title": "第一步", "success_criteria": "完成"},
            {"title": "第二步", "success_criteria": "结束"},
        ]}
        llm.tool_completion.return_value = {"tool_calls": [finish_call("完成。")]}
        runtime = AgentRuntime(settings, llm, client, memory=None)
        result = await runtime.run(MessageRequest(player="Steve", message="复杂任务"))
        self.assertEqual(result["reply"], "完成。")
        llm.plan.assert_awaited_once()
        messages = llm.tool_completion.call_args.args[0]
        self.assertTrue(any("[内部计划" in str(message.get("content", "")) for message in messages))

    async def test_plan_context_is_visible_before_acting(self):
        runtime, llm, client = self.runtime("plan")
        llm.tool_completion.return_value = {"tool_calls": [finish_call("完成。")]}
        await runtime.run(MessageRequest(player="Steve", message="复杂任务"))
        messages = llm.tool_completion.call_args.args[0]
        self.assertTrue(any("[内部计划" in str(message.get("content", "")) for message in messages))
        self.assertEqual(client.execute.await_count, 0)

    async def test_tool_error_is_fed_back_instead_of_ending(self):
        runtime, llm, client = self.runtime()
        client.execute.return_value = {"success": False, "tool": "demo", "data": None,
                                       "error": {"code": "NO_LINE_OF_SIGHT", "message": "看不见"}}
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("demo")]},
            {"tool_calls": [finish_call("被挡住了，先到这里。", status="partial")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertIn("挡住", result["reply"])
        self.assertEqual(client.execute.await_count, 1)
        second_messages = llm.tool_completion.call_args.args[0]
        self.assertTrue(any(message.get("role") == "tool" and "NO_LINE_OF_SIGHT" in message.get("content", "")
                            for message in second_messages))

    async def test_pending_is_observation_not_terminal(self):
        runtime, llm, client = self.runtime()
        client.execute.return_value = {"success": True, "tool": "demo",
                                       "data": {"status": "pending"}, "error": None}
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("demo")]},
            {"tool_calls": [finish_call("还在继续，先到这儿。", status="partial")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertIn("先到这儿", result["reply"])
        self.assertEqual(client.execute.await_count, 1)
        self.assertEqual(client.cancel.await_count, 1)

    async def test_timeout_returns_bounded_reply(self):
        runtime, llm, _ = self.runtime(task_timeout=0.01)

        async def slow(*_args, **_kwargs):
            await __import__("asyncio").sleep(0.1)
            return {"tool_calls": [finish_call("太晚了。")]}

        llm.tool_completion.side_effect = slow
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertIn("先停", result["reply"])

    async def test_error_can_trigger_update_plan_then_finish(self):
        runtime, llm, client = self.runtime()
        client.execute.return_value = {"success": False, "tool": "demo", "data": None,
                                       "error": {"code": "OUT_OF_RANGE", "message": "太远"}}
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("demo")]},
            {"tool_calls": [tool_call("update_plan", {
                "reason": "需要先靠近",
                "steps": [{"title": "先靠近目标", "success_criteria": "进入交互距离"}],
            }, identity="plan2")]},
            {"tool_calls": [finish_call("先到这儿。", status="partial")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertIn("先到这儿", result["reply"])
        self.assertEqual(client.execute.await_count, 1)

    async def test_invalid_update_plan_returns_nested_schema_feedback(self):
        runtime, llm, _client = self.runtime(planner_mode="plan")
        invalid = {"goal": "新目标", "steps": [{"title": "步骤", "success_criteria": "完成",
                   "required_skill": "craft_item", "verify_inventory": []}]}
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("update_plan", invalid)]},
            {"tool_calls": [finish_call("无法继续。", status="blocked")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="执行复杂任务"))
        self.assertEqual(result["reply"], "无法继续。")
        observation = next(m for m in llm.tool_completion.call_args_list[1].args[0]
                           if m.get("role") == "tool" and m.get("tool_call_id") == "call1")
        payload = json.loads(observation["content"])
        self.assertEqual(payload["error"]["code"], "INVALID_ARGUMENT")
        self.assertIn("steps.0.verify_inventory", json.dumps(payload["error"]["details"]))
        self.assertIn("steps.0.required_skill", json.dumps(payload["error"]["details"]))

    async def test_update_plan_cannot_change_final_goal_without_steering(self):
        runtime, llm, _client, _skills = self.skill_runtime(planner_mode="plan")
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("update_plan", {
                "outcome": {"kind": "inventory", "verify_inventory": [
                    {"item": "crafting_table", "count": 1, "mode": "increase"}]},
                "steps": [{"title": "做工作台", "success_criteria": "背包新增工作台", "skill": "craft_item"}],
            })]},
            {"tool_calls": [finish_call("目标条件没有变化。", status="partial")]},
        ]
        await runtime.run(MessageRequest(player="Steve", message="执行复杂任务"))
        observation = next(m for m in llm.tool_completion.call_args_list[1].args[0]
                           if m.get("role") == "tool" and m.get("tool_call_id") == "call1")
        payload = json.loads(observation["content"])
        self.assertEqual(payload["error"]["code"], "INVALID_ARGUMENT")
        self.assertIn("没有玩家改目标的插话", payload["error"]["message"])

    async def test_ambiguous_target_cannot_register_containers(self):
        runtime, llm, client = self.runtime()
        runtime.skill_manager = AsyncMock()
        runtime.skill_manager.registry = create_skill_registry()
        client.catalog.return_value = ({"demo": demo_definition()}, 1)
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("execute_skill", {"skill": "register_containers",
                                                         "arguments": {"action": "scan"}})]},
            {"tool_calls": [finish_call("你想整理什么呢？", status="blocked")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="帮我把东西整理一下"))
        self.assertEqual(runtime.skill_manager.submit.await_count, 0)
        self.assertEqual(result["reply"], "你想整理什么呢？")
        note = next(m for m in llm.tool_completion.call_args_list[1].args[0]
                    if m.get("role") == "tool" and "CLARIFICATION_REQUIRED" in m.get("content", ""))
        self.assertIsNotNone(note)

    async def test_explicit_container_registration_remains_available(self):
        from app.orchestration.runtime import AgentRuntime
        for message in ("帮我登记一下附近的箱子", "扫描一下周围的箱子", "盘点所有容器", "查看箱子分类"):
            self.assertTrue(AgentRuntime._explicit_container_registration(message), message)
        for message in ("查看已登记箱子", "帮我把东西整理一下", "把那个放过去"):
            self.assertFalse(AgentRuntime._explicit_container_registration(message), message)

    async def test_malformed_tool_call_is_fed_back_not_crashing(self):
        runtime, llm, client = self.runtime()
        llm.tool_completion.side_effect = [
            {"tool_calls": [{"id": "bad", "type": "function",
                             "function": {"name": "demo", "arguments": "{not json"}}]},
            {"tool_calls": [finish_call("修好了。")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertEqual(result["reply"], "修好了。")
        self.assertEqual(client.execute.await_count, 0)

    async def test_replan_allows_retry_of_previous_failed_action(self):
        runtime, llm, client = self.runtime()
        client.execute.side_effect = [
            {"success": False, "tool": "demo", "data": None,
             "error": {"code": "NO_LINE_OF_SIGHT", "message": "看不见"}},
            {"success": True, "tool": "demo", "data": {"status": "completed"}, "error": None},
        ]
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("demo")]},
            {"tool_calls": [tool_call("update_plan", {
                "reason": "先换站位",
                "steps": [{"title": "重新尝试", "success_criteria": "完成"}],
            }, identity="plan2")]},
            {"tool_calls": [tool_call("demo", identity="demo2")]},
            {"tool_calls": [finish_call("这次成功了。")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertEqual(result["reply"], "这次成功了。")
        self.assertEqual(client.execute.await_count, 2)

    async def test_finish_prefers_last_natural_reply_for_completed_tasks(self):
        runtime, llm, _ = self.runtime()
        llm.tool_completion.side_effect = [
            {"content": "喏，木斧。"},
            {"tool_calls": [finish_call("把木斧拿给玩家看，背包里还有 3 块木板。")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="我看看"))
        self.assertEqual(result["reply"], "喏，木斧。")

    async def test_intermediate_text_is_not_used_as_finish_reply(self):
        runtime, llm, _ = self.runtime()
        llm.tool_completion.side_effect = [
            {"content": "我先看看。"},
            {"tool_calls": [tool_call("demo")]},
            {"tool_calls": [finish_call("木头挖好了。")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertEqual(result["reply"], "木头挖好了。")

    async def test_invalid_finish_is_fed_back_and_can_be_corrected(self):
        runtime, llm, client = self.runtime()
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("finish_task", {"status": "completed"}, identity="bad-finish")]},
            {"tool_calls": [finish_call("修好后完成。")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertEqual(result["reply"], "修好后完成。")
        self.assertEqual(client.execute.await_count, 0)

    async def test_mixed_control_batches_reject_every_call_and_explain_skill_rule(self):
        skill_args = {"skill": "craft_item", "arguments": {"item_name": "iron_leggings", "count": 1}}
        for first in ("update_plan", "inspect_recipe", "execute_skill"):
            with self.subTest(first=first):
                runtime, llm, client, skills = self.skill_runtime()
                definitions, generation = client.catalog.return_value
                definitions["inspect_recipe"] = {**demo_definition(), "name": "inspect_recipe"}
                corrected = tool_call("execute_skill", skill_args, identity="corrected")
                mixed = [tool_call(first, skill_args if first == "execute_skill" else {}, identity="bad1"),
                         tool_call("execute_skill", skill_args, identity="bad2")]
                step = 0

                async def respond(messages, _tools, **_kwargs):
                    nonlocal step
                    step += 1
                    if step == 1:
                        return {"tool_calls": mixed}
                    if step == 2:
                        client.execute.assert_not_awaited()
                        skills.submit.assert_not_awaited()
                        feedback = messages[-1]["content"]
                        self.assertIn("execute_skill", feedback)
                        self.assertIn("tool_calls", feedback)
                        self.assertIn("本批次未执行任何调用", feedback)
                        return {"tool_calls": [corrected]}
                    return {"tool_calls": [finish_call()]}

                llm.tool_completion.side_effect = respond
                result = await runtime.run(MessageRequest(player="Steve", message="制作铁护腿"))
                self.assertEqual(result["reply"], "搞定了。")
                skills.submit.assert_awaited_once()
                client.execute.assert_not_awaited()

    async def test_finish_mixed_with_game_call_does_not_execute_game_call(self):
        runtime, llm, client = self.runtime()
        llm.tool_completion.side_effect = [
            {"tool_calls": [finish_call(), tool_call("demo", identity="mixed-game")]},
            {"tool_calls": [finish_call(identity="separate-finish")]}]
        await runtime.run(MessageRequest(player="Steve", message="结束"))
        client.execute.assert_not_awaited()

    def test_single_control_rule_is_in_system_and_each_control_description(self):
        from app.orchestration.prompts import orchestrator_system
        from app.orchestration.tools import FINISH_TOOL, UPDATE_PLAN_TOOL, SINGLE_CONTROL_CALL_RULE, execute_skill_tool
        self.assertIn(SINGLE_CONTROL_CALL_RULE, orchestrator_system())
        for tool in (FINISH_TOOL, UPDATE_PLAN_TOOL, execute_skill_tool(create_skill_registry().list())):
            self.assertTrue(tool["function"]["description"].startswith(SINGLE_CONTROL_CALL_RULE))

    async def test_guardrail_finishes_without_infinite_loop(self):
        runtime, llm, client = self.runtime(task_max_steps=2, task_max_tool_calls=1,
                                            task_max_same_error=1, task_max_consecutive_errors=1)
        client.execute.return_value = {"success": False, "tool": "demo", "data": None,
                                       "error": {"code": "NO_LINE_OF_SIGHT", "message": "看不见"}}
        llm.tool_completion.return_value = {"tool_calls": [tool_call("demo")]}
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertIn("先停", result["reply"])
        self.assertLessEqual(client.execute.await_count, 1)

    async def test_finish_closes_memory_turn(self):
        runtime, llm, _ = self.runtime()
        memory = MemoryManager(InMemoryEventStore(), MemoryConfig(), DeterministicSummarizer())
        await memory.startup()
        self.addAsyncCleanup(memory.close)
        runtime.memory = memory
        llm.tool_completion.return_value = {"tool_calls": [finish_call("记住这次。")]}
        await runtime.run(MessageRequest(player="Steve", message="执行"))
        stats = await memory.stats("Steve")
        self.assertEqual(stats["turns"], 1)
        self.assertFalse(stats["degraded"])

    async def test_steering_is_injected_at_the_next_step_boundary(self):
        runtime, _, _ = self.runtime()

        class SteerLLM:
            def __init__(self):
                self.calls = 0
                self.seen = []

            async def tool_completion(self, messages, tools, final=False):
                self.calls += 1
                self.seen.append(messages)
                if self.calls == 1:
                    self.runtime.steer("Steve", "换个目标，去做木镐")
                    return {"tool_calls": [tool_call("demo")]}
                if self.calls == 2:
                    return {"tool_calls": [tool_call("demo", identity="new-goal")]}
                return {"tool_calls": [finish_call("换成木镐了。")]}

        fake = SteerLLM()
        fake.runtime = runtime
        runtime.llm = fake
        result = await runtime.run(MessageRequest(player="Steve", message="去做石镐"))
        self.assertEqual(result["reply"], "换成木镐了。")
        # Only the fresh decision may execute; the old response is discarded.
        self.assertEqual(runtime.client.execute.await_count, 1)
        self.assertTrue(any("[玩家插话]" in str(message.get("content", "")) for message in fake.seen[1]))

    async def test_steering_before_finish_defers_finish_until_seen(self):
        runtime, _, _ = self.runtime()

        class SteerLLM:
            def __init__(self):
                self.calls = 0
                self.seen = []

            async def tool_completion(self, messages, tools, final=False):
                self.calls += 1
                self.seen.append(messages)
                if self.calls == 1:
                    self.runtime.steer("Steve", "先停一下")
                    return {"tool_calls": [finish_call("旧任务完成。")]}
                return {"tool_calls": [finish_call("好，先停了。", status="partial")]}

        fake = SteerLLM()
        fake.runtime = runtime
        runtime.llm = fake
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertEqual(result["reply"], "好，先停了。")
        self.assertTrue(any("[玩家插话]" in str(message.get("content", "")) for message in fake.seen[1]))

    async def test_same_tool_failing_across_batches_is_bounded(self):
        runtime, llm, client = self.runtime(task_max_same_error=5, task_max_steps=10)
        client.execute.return_value = {"success": False, "tool": "demo", "data": None,
                                       "error": {"code": "ITEM_ENTITY_MISSING", "message": "missing"}}
        llm.tool_completion.return_value = {"tool_calls": [tool_call("demo")]}
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertIn("先停", result["reply"])
        self.assertLessEqual(client.execute.await_count, 5)

    async def test_error_nudge_does_not_split_a_multi_tool_batch(self):
        runtime, llm, client = self.runtime()
        client.execute.return_value = {"success": False, "tool": "demo", "data": None,
                                       "error": {"code": "OUT_OF_RANGE", "message": "太远"}}
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("demo", identity=f"e{i}") for i in range(4)]},
            {"tool_calls": [finish_call("先停一下。", status="partial")]},
        ]
        await runtime.run(MessageRequest(player="Steve", message="执行"))
        seen = llm.tool_completion.call_args_list[-1].args[0]
        start = next(i for i, message in enumerate(seen)
                     if message.get("role") == "assistant" and len(message.get("tool_calls", [])) == 4)
        self.assertEqual([message.get("role") for message in seen[start + 1:start + 5]], ["tool"] * 4)
        self.assertEqual(seen[start + 5].get("role"), "user")

    async def test_missing_tool_result_is_repaired_before_provider_call(self):
        messages = [
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "demo", "arguments": "{}"}},
                {"id": "b", "type": "function", "function": {"name": "demo", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "a", "content": "{}"},
        ]
        RuntimeState  # keep import used by test module
        AgentRuntime._ensure_tool_protocol(messages)
        self.assertEqual([m.get("tool_call_id") for m in messages if m.get("role") == "tool"], ["a", "b"])

    async def test_steering_is_rejected_without_active_turn(self):
        runtime, _, _ = self.runtime()
        self.assertFalse(runtime.steer("Steve", "停下"))

    async def test_repeated_navigation_failures_stop_the_loop(self):
        settings = replace(load_settings({}), llm_api_key="unit-secret", llm_model="mock",
                           tool_calling_enabled=True, task_timeout=5)
        llm = AsyncMock()
        client = AsyncMock()
        client.catalog.return_value = ({"goto_position": {
            "name": "goto_position", "description": "goto",
            "parameters": {"type": "object", "properties": {"x": {"type": "integer", "minimum": 0, "maximum": 99}},
                           "required": ["x"], "additionalProperties": False},
        }}, 1)
        client.request.return_value = {"player": {"health": 20}}
        client.execute.return_value = {"success": False, "tool": "goto_position", "data": None,
                                       "error": {"code": "NAVIGATION_FAILED", "message": "no path"}}
        planner = AsyncMock()
        planner.decide.return_value = PlanDecision(mode="direct", reason="simple")
        llm.tool_completion.side_effect = [
            {"tool_calls": [tool_call("goto_position", {"x": i}, identity=f"nav{i}")]}
            for i in range(8)
        ]
        runtime = AgentRuntime(settings, llm, client, memory=None, planner=planner)
        result = await runtime.run(MessageRequest(player="Steve", message="执行"))
        self.assertIn("先停", result["reply"])
        self.assertEqual(client.execute.await_count, 5)
        self.assertIn("路没走通", result["reply"])
        self.assertIn("入口吗？", result["reply"])
        self.assertNotIn("no path", result["reply"])
        self.assertEqual(llm.tool_completion.await_count, 5)
        self.assertTrue(any("已有多次失败" in (m.get("content") or "")
                            for m in llm.tool_completion.await_args_list[3].args[0] if m["role"] == "user"))

    async def test_text_only_falls_back_to_reply(self):
        runtime, llm, _ = self.runtime(task_max_text_only=1)
        llm.tool_completion.return_value = {"content": "我在呢。"}
        result = await runtime.run(MessageRequest(player="Steve", message="你好"))
        self.assertEqual(result["reply"], "我在呢。")
