"""Survival receipt projection and player handoff, without model or game traffic."""
import asyncio
import copy
import unittest

from app.intent import MessageRequest
from app.orchestration import PlanDecision
from app.orchestration.models import Goal
from app.orchestration.prompts import PLANNER_PROMPT, orchestrator_system
from app.orchestration.runtime import AgentRuntime, RuntimeState
from app.orchestration.survival_feedback import obstacle_for
from app.persona import humanize_reply
from test_deposit_progress import world
import test_task_resume
import test_runtime


def failure(skill, code, steps=None, **details):
    return {"success": False, "tool": "execute_skill", "error": {"code": code, "message": "sensitive diagnostic"},
            "data": {"skill": skill, "status": "failed", "execution_id": "run",
                     "steps": steps or [], "data": details}}


def step(tool, identity, args, status="completed", **fields):
    return {"tool": tool, "request_id": identity, "arguments": args, "status": status,
            "result": {"success": True, "data": {"status": status, **fields}, "error": None}}


def mining_failure():
    return failure("mine_vein", "TERRAIN_MOVE_FAILED", strategy="prospect",
                   last_entrance={"x": 7, "y": 72, "z": 8}, returned=False,
                   mined=[{"name": "iron_ore"}], dimension="overworld", item_name="raw_iron",
                   count_mode="total", requested_total=2, current_count=99,
                   recovery_observation={"before": world(raw_iron=1), "after": world(raw_iron=2)})


class ReceiptTests(unittest.TestCase):
    def test_guidance_reaches_both_model_prompts_and_survives_humanization(self):
        self.assertIn("给核验和回程留余量", PLANNER_PROMPT)
        self.assertIn("不凑重试次数", orchestrator_system())
        message = humanize_reply("做好了 1 把木斧，放包里了。路没走通，你能指个入口吗？")
        self.assertIn("路没走通", message)
        self.assertTrue(message.endswith("入口吗？"))

    def test_no_quantity_from_stale_summary_or_invalid_snapshots(self):
        for change in ("dimension", "alive", "truncated", "unavailable", "missing", "wrong_mode"):
            with self.subTest(change=change):
                raw = mining_failure()
                details = raw["data"]["data"]
                after = details["recovery_observation"]["after"]
                if change == "dimension":
                    after["player"]["dimension"] = "the_nether"
                elif change == "alive":
                    after["player"]["alive"] = False
                elif change == "truncated":
                    after["truncated"] = {"inventory": True}
                elif change == "unavailable":
                    after["availability"]["inventory"] = "unavailable"
                elif change == "missing":
                    del details["recovery_observation"]["before"]
                else:
                    details["count_mode"] = "increase"
                obstacle = obstacle_for("execute_skill", raw)
                self.assertEqual(obstacle.progress, "")
                self.assertNotIn("99", obstacle.reply(inspect=True))

    def test_no_credit_for_duplicate_locations_unremoved_blocks_or_unvisited_waypoints(self):
        points = [{"x": x, "y": 75, "z": 12} for x in range(5)]
        visits = [step("goto_position", str(i), dict(p, arrival_range=0), movement={"status": "arrived"})
                  for i, p in enumerate((points[0], points[1], points[1]))]
        raw = failure("mine_vein", "EXPLORATION_LIMIT", visits, waypoints=points)
        obstacle = obstacle_for("execute_skill", raw)
        self.assertIn("2 个地方", obstacle.progress)
        self.assertNotIn("5 个地方", obstacle.progress)
        digs = [step("mine_block", str(i), {"position": p, "block_name": "short_grass"},
                     blockRemoved=i != 3, position=p) for i, p in enumerate((points[0], points[1], points[1], points[2]))]
        raw = failure("gather_resource", "CALL_LIMIT", digs, sources=["short_grass"], attempt_count=45,
                      item_name="wheat_seeds", dimension="overworld", count_mode="total", requested_total=2,
                      recovery_observation={"before": world(wheat_seeds=1), "after": world(wheat_seeds=1)})
        obstacle = obstacle_for("execute_skill", raw)
        self.assertIn("挖了 2 处", obstacle.progress)
        self.assertIn("还差 1 个", obstacle.progress)
        self.assertNotIn("续做一次", obstacle.check)
        self.assertNotIn("捡到", obstacle.progress)
        digs.append(step("goto_position", "moving", points[3], "pending", movement={"taskId": 1}))
        self.assertIsNone(obstacle_for("execute_skill", raw))

    def test_house_only_trusts_acknowledged_batch_on_the_original_site(self):
        params = {"block_name": "oak_planks", "size": 5, "center": {"x": 3, "y": 71, "z": 9}}
        batch = step("build_house_batch", "batch", dict(params, placed=0), placed=8, required=55)
        raw = failure("build_house", "SITE_CHANGED", [batch], **params, placed=8, required=55)
        obstacle = obstacle_for("execute_skill", raw)
        self.assertIn("第 8 块", obstacle.progress)
        self.assertIn("原址", obstacle.question)
        batch["arguments"]["center"] = {"x": 1, "y": 71, "z": 9}
        self.assertFalse(obstacle_for("execute_skill", raw).progress)
        raw["data"]["steps"] = []
        self.assertFalse(obstacle_for("execute_skill", raw).progress)

    def test_known_obstacles_get_specific_help_without_raw_messages(self):
        for skill, code, topic in (("chop_tree", "TREE_NOT_FOUND", "直树干"),
                                   ("chop_tree", "JUMP_WINDOW_MISSED", "树根"),
                                   ("craft_item", "WORKBENCH_UNREACHABLE_OR_CHANGED", "工作台"),
                                   ("mine_vein", "NO_SAFE_WAYPOINT", "下矿入口"),
                                   ("build_house", "NO_HOUSE_SITE", "平地"),
                                   ("gather_resource", "ITEM_STILL_ON_GROUND", "掉落物")):
            with self.subTest(code=code):
                obstacle = obstacle_for("execute_skill", failure(skill, code))
                reply = obstacle.assist("卡住了。", inspect=False)
                self.assertIn(topic, reply)
                self.assertNotIn("sensitive", reply)
                self.assertNotIn(code, reply)
                self.assertEqual(reply.count("？"), 1)
                specific = "还有一步没法核实，你能帮忙看一下吗？"
                self.assertEqual(obstacle.assist(specific, inspect=False), specific)
        self.assertIsNone(obstacle_for("execute_skill", failure("chop_tree", "UNKNOWN_CODE")))


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    runtime = test_runtime.RuntimeTests.runtime

    async def test_real_batch_order_and_preservation_across_read(self):
        runtime, llm, client = self.runtime()
        client.catalog.return_value = ({name: {**test_runtime.demo_definition(), "name": name,
                                               "mutates": name == "goto_position"}
                                        for name in ("goto_position", "inspect_inventory")}, 1)
        client.execute.side_effect = [
            {"success": False, "error": {"code": "NAVIGATION_FAILED"}, "data": None},
            {"success": True, "error": None, "data": {"status": "completed", "items": []}},
        ]
        llm.tool_completion.side_effect = [
            {"tool_calls": [test_runtime.tool_call("goto_position", identity="go"),
                            test_runtime.tool_call("inspect_inventory", identity="read")]},
            {"tool_calls": [test_runtime.finish_call("无法继续。", status="blocked")]},
        ]
        result = await runtime.run(MessageRequest(player="Steve", message="去门口"))
        history = llm.tool_completion.await_args_list[1].args[0]
        index = next(i for i, m in enumerate(history) if m.get("tool_call_id") == "go")
        self.assertEqual(history[index + 1]["tool_call_id"], "read")
        self.assertIn("[受阻提示]", history[index + 2]["content"])
        self.assertIn("入口吗？", result["reply"])
        self.assertEqual(client.execute.await_count, 2)
        self.assertEqual(llm.tool_completion.await_count, 2)

    async def test_repeated_failures_ask_once_and_keep_player_cancellation_authoritative(self):
        runtime, llm, client = self.runtime()
        request = MessageRequest(player="Steve", message="去村庄入口")
        nav = {"success": False, "error": {"code": "NAVIGATION_FAILED"}, "data": None}
        state = RuntimeState(goal_text=request.message, player=request.player)
        state.evidence.goal = Goal(kind="action")
        for i in range(5):
            await runtime._observe(state, nav, "goto_position", str(i))
        result = await runtime._fallback(request, state, None, "navigation_limit")
        self.assertEqual(state.lifecycle.state, "waiting_player")
        self.assertEqual(state.task_status, "waiting_player")
        self.assertEqual(result["reply"].count("？"), 1)
        llm.tool_completion.assert_not_awaited()
        client.execute.assert_not_awaited()

        runtime, llm, client = self.runtime()
        client.execute.return_value = nav
        llm.tool_completion.side_effect = [
            {"tool_calls": [test_runtime.tool_call("demo")]},
            {"tool_calls": [test_runtime.tool_call("finish_task", {
                "status": "blocked", "reason": "cancelled", "summary": "我停下了。"}, identity="stop")]}]
        reply = await runtime.run(request)
        self.assertEqual(reply["reply"], "我停下了。")
        self.assertEqual(runtime.progress("Steve")["task"]["lifecycle"]["state"], "cancelled")

    async def test_guard_does_not_add_attempt_and_recovery_or_steering_forgets_old_obstacle(self):
        runtime, _, _ = self.runtime()
        state = RuntimeState()
        nav = {"success": False, "error": {"code": "NAVIGATION_FAILED"}, "data": None}
        await runtime._observe(state, nav, "goto_position", "go")
        await runtime._observe(state, runtime._failure("goto_position", "TARGET_ABANDONED", "skip"), "goto_position", "go")
        self.assertEqual(state.navigation_failures, 1)
        self.assertIn("入口", state.obstacle.question)
        await runtime._observe(state, {"success": True, "data": {"status": "completed"}}, "goto_position", "another")
        self.assertIsNone(state.obstacle)
        await runtime._observe(state, nav, "goto_position", "go")
        runtime._inbox_locks["steve"] = asyncio.Lock()
        runtime._steering["steve"] = [(None, "改为做木板")]
        await runtime._inject_steering(MessageRequest(player="Steve", message="走过去"), state, [], None)
        self.assertIsNone(state.obstacle)
        self.assertFalse(state.obstacle_hint_pending)

    async def test_read_only_negative_query_pending_and_nested_unknown_do_not_invite_retry(self):
        runtime, _, _ = self.runtime()
        state = RuntimeState()
        state.evidence.goal = Goal(kind="query")
        missing = failure("explore_and_find", "TARGET_NOT_FOUND", found=False, approach_requested=False)
        state.evidence.observe("execute_skill", missing, True)
        await runtime._observe(state, missing, "execute_skill", "query")
        self.assertIsNone(state.obstacle)
        pending = {"success": True, "data": {"status": "pending", "movement": {"taskId": 123}}}
        await runtime._observe(state, pending, "goto_position", "go")
        self.assertIsNone(state.obstacle)
        raw = mining_failure()
        raw["data"]["steps"].append(step("terrain_step", "step", {}, "uncertain"))
        await runtime._observe(state, raw, "execute_skill", "old")
        self.assertTrue(state.needs_inspection)
        self.assertIsNone(state.obstacle)
        messages = []
        runtime._append_hints(state, messages)
        self.assertIn("只读核对", messages[0]["content"])
        self.assertNotIn("绕行", str(messages))
        reply = await runtime._fallback(MessageRequest(player="Steve", message="采矿"), state, None, "error_limit")
        self.assertIn("核对", reply["reply"])
        self.assertIn("退路", reply["reply"])
        self.assertNotIn("数量够了", reply["reply"])
        self.assertEqual(state.lifecycle.resume_policy, "inspect")


class PersistedFailureTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_task_resume.TaskResumeTests.asyncSetUp
    make_runtime = test_task_resume.TaskResumeTests.make_runtime

    async def test_prospect_stock_does_not_unlock_unconfirmed_return_or_trigger_more_actions(self):
        self.world = world(raw_iron=1)
        self.planner.decide.return_value = PlanDecision(mode="direct", outcome={
            "kind": "inventory", "required_skill": "mine_vein",
            "verify_inventory": [{"item": "raw_iron", "count": 2, "mode": "at_least"}]})
        raw = mining_failure()
        self.skills.submit.side_effect = None
        self.skills.submit.return_value = {**copy.deepcopy(raw["data"]), "error": raw["error"], "success": False}
        self.llm.tool_completion.side_effect = [
            test_task_resume.response("execute_skill", {"skill": "mine_vein", "arguments": {
                "resource": "raw_iron", "count": 2, "strategy": "prospect"}}, "mine"),
            test_task_resume.response("finish_task", {"status": "partial", "summary": "先停一下。"}, "stop")]
        result = await self.runtime.run(MessageRequest(player="Steve", message="自己找矿，凑齐2个粗铁"))
        self.assertIn("包里有 2 个", result["reply"])
        self.assertIn("还没确认回到矿道入口", result["reply"])
        self.assertIn("原路", result["reply"])
        self.assertNotIn("99", result["reply"])
        self.assertEqual(self.runtime.progress("Steve")["task"]["lifecycle"]["state"], "needs_inspection")
        history = self.llm.tool_completion.await_args_list[1].args[0]
        hint = next(m["content"] for m in history if m["role"] == "user" and m["content"].startswith("[受阻提示]"))
        self.assertIn("只读检查", hint)
        self.assertNotIn("续做一次", hint)
        self.skills.submit.assert_awaited_once()
        self.client.execute.assert_not_awaited()
