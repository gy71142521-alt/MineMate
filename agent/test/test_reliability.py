"""Runtime boundaries with the production registries and local, controlled transports."""
import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import httpx

import test_craft_item as craft
import test_runtime as example
from app.config import Settings
from app.execution.manager import TaskManager
from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import AdaptiveSummarizer, EventType, MemoryConfig, MemoryManager, SQLiteEventStore
from app.orchestration import AgentRuntime, PlanDecision, Planner
from app.orchestration.checks import Access
from app.tool_client import ToolClient
from skills import SkillManager, SkillRequest
from skills.catalog import create_skill_registry

PLAYER = "Steve"
REQUEST = MessageRequest(player=PLAYER, message="合成一个工作台")


def call(name, args=None, identity="one"):
    return {"tool_calls": [example.tool_call(name, args, identity)]}


def skill(item="crafting_table"):
    return call("execute_skill", {"skill": "craft_item", "arguments": {"item_name": item, "count": 1}})


def finish(text="做好了。"):
    return {"tool_calls": [example.finish_call(text)]}


def decision(item="crafting_table", mode="plan", **extra):
    args = {} if mode == "direct" else {
        "goal": "制作物品", "steps": [{"title": "制作", "skill": "craft_item", "success_criteria": "核对新增量"}]}
    return PlanDecision(mode=mode, **args, outcome={
        "kind": "inventory", "required_skill": "craft_item",
        "verify_inventory": [{"item": item, "count": 1, "mode": "increase"}], **extra})


class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        craft.CraftTests.setUpClass()
        cls.catalog = craft.CraftTests.catalog

    async def asyncSetUp(self):
        self.node = craft.CraftingNode(self.catalog)
        self.api = self.node.handle
        self.started, self.release = asyncio.Event(), asyncio.Event()

        async def dispatch(request):
            if request.url.path == "/api/tools/execute":
                payload = json.loads(request.content)
                if "leaseId" not in payload:
                    self.assertFalse(self.node.leased)
                    name, args = payload["tool"], payload["arguments"]
                    self.node.calls.append((name, args))
                    data = {"status": "completed"}
                    if name == "find_interaction_positions":
                        data.update(candidates=[], reason="NO_SAFE_STAND", pathVerified=False)
                    elif name == "place_block":
                        self.assertEqual(args["block_name"], "crafting_table")
                        self.assertEqual(self.node.inventory["crafting_table"], 1)
                        self.node.inventory.pop("crafting_table")
                        self.node.tables = [{"name": "crafting_table", "position": args["position"]}]
                        data.update(actualBlock="crafting_table")
                    elif name == "inspect_inventory":
                        data.update(items=self.node.world()["inventory"])
                    elif name == "inspect_block":
                        data.update(name="stone", visible=True, diggable=True)
                    elif name == "mine_block":
                        data.update(blockRemoved=True, pickupVerified=False, completionScope="block_removal")
                    else:
                        self.fail(f"unexpected direct tool {name}")
                    return httpx.Response(200, json={"success": True, "error": None,
                        "data": {"success": True, "tool": name, "data": data, "error": None}})
            return await self.api(request) if asyncio.iscoroutinefunction(self.api) else self.api(request)

        client = ToolClient(Settings("http://node", 1, "127.0.0.1", 8000), httpx.MockTransport(dispatch))
        self.runtime, self.llm, _ = example.RuntimeTests().runtime()
        self.runtime.client = client
        self.executor = TaskManager(client, poll_interval=.001)
        self.addAsyncCleanup(self.executor.close)
        self.runtime.skill_manager = SkillManager(create_skill_registry(), self.executor)
        self.runtime.planner.decide.return_value = decision()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "session.sqlite3"
        self.memory = await self.open_memory()
        self.runtime.memory = self.memory

    async def open_memory(self):
        memory = MemoryManager(SQLiteEventStore(self.path), MemoryConfig(auto_compact=False))
        await memory.startup()
        self.addAsyncCleanup(memory.close)
        return memory

    def tools(self):
        return [name for name, _ in self.node.calls]

    async def slow_recipe(self, request):
        response = self.node.handle(request)
        if request.url.path == "/api/tools/execute" and json.loads(request.content)["tool"] == "inspect_recipe":
            self.started.set()
            await asyncio.wait_for(self.release.wait(), 2)
        return response

    async def test_cancel_during_skill_never_crafts_or_holds_lease(self):
        self.api = self.slow_recipe
        self.llm.tool_completion.side_effect = [skill()]
        work = asyncio.create_task(self.runtime.run(REQUEST))
        await asyncio.wait_for(self.started.wait(), 2)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        self.release.set()
        await asyncio.sleep(.02)
        self.assertNotIn("craft_item", self.tools())
        self.assertFalse(self.node.leased)
        self.assertEqual(next(iter(self.executor.records.values()))["status"], "cancelled")
        session = self.memory._sessions["steve"]
        self.assertIn("INTERRUPTED", str(session.derive_messages("SYS")))
        self.assertEqual(session.events[-1].data["reason"], "cancelled")

    async def test_runtime_timeout_even_when_skill_has_later_deadline(self):
        self.api = self.slow_recipe
        self.runtime.settings = example.replace(self.runtime.settings, task_timeout=.35)
        self.llm.tool_completion.side_effect = [skill()]
        result = await self.runtime.run(REQUEST)
        self.assertTrue(self.started.is_set())
        self.assertIn("先停", result["reply"])
        self.assertFalse(self.node.leased)
        self.assertNotIn("craft_item", self.tools())

    async def test_cancel_while_acquiring_exact_lease(self):
        async def delayed(request):
            response = self.node.handle(request)
            if request.url.path == "/api/tools/lease" and json.loads(request.content)["action"] == "acquire":
                self.started.set()
                await self.release.wait()
            return response
        self.api = delayed
        self.llm.tool_completion.side_effect = [skill()]
        work = asyncio.create_task(self.runtime.run(REQUEST))
        await asyncio.wait_for(self.started.wait(), 2)
        work.cancel()
        self.release.set()
        with self.assertRaises(asyncio.CancelledError):
            await work
        self.assertFalse(self.node.leased)
        self.assertFalse(self.tools())

    async def test_stopped_or_restarted_node_cannot_acquire_new_lease_from_old_turn(self):
        for field in ("generation", "instance"):
            async def completion(*args, **kwargs):
                if self.llm.tool_completion.await_count == 1:
                    setattr(self.node, field, 1 if field == "generation" else "c" * 36)
                    return skill()
                return finish()
            self.llm.tool_completion.reset_mock()
            self.llm.tool_completion.side_effect = completion
            self.assertIn("没确认", (await self.runtime.run(REQUEST))["reply"])
            self.assertFalse(self.node.leased)
            self.assertFalse(self.tools())
            self.assertFalse(self.executor.records)

    async def test_after_64_skills_evicts_only_settled_history_rejects_stale_replay(self):
        manager = self.runtime.skill_manager
        self.node.inventory["oak_planks"] = 300
        for n in range(65):
            request = SkillRequest(player=PLAYER, skill="craft_item", request_id=f"job-{n}",
                                   arguments={"item_name": "crafting_table", "count": 1})
            row = await manager.submit(request)
            view = await manager.wait_view(row["execution_id"], PLAYER)
            self.assertTrue(view["success"])
        self.assertEqual([len(x) for x in (self.executor.records, self.executor._work, manager._names)], [64] * 3)
        self.assertEqual((await manager.submit(request))["execution_id"], row["execution_id"])
        with self.assertRaises(LLMError) as raised:
            await manager.submit(request.model_copy(update={"request_id": "job-0"}))
        self.assertEqual(raised.exception.code, "REQUEST_EXPIRED")
        self.assertEqual(self.tools().count("craft_item"), 65)

    async def test_no_action_and_read_only_cannot_back_fabricated_finish(self):
        for mode in ("direct", "plan"):
            self.runtime.planner.decide.return_value = PlanDecision(mode="direct") if mode == "direct" else decision()
            for prefix in ([], [call("inspect_inventory")], [{"content": "做好了。"}]):
                self.llm.tool_completion.side_effect = [*prefix, finish()]
                result = await self.runtime.run(REQUEST)
                self.assertIn("没确认", result["reply"])

    async def test_verified_intermediate_is_not_final_item_or_dimension(self):
        for plan in (decision("stone_pickaxe"), decision(dimension="the_nether")):
            self.runtime.planner.decide.return_value = plan
            self.llm.tool_completion.side_effect = [skill(), finish()]
            result = await self.runtime.run(REQUEST)
            self.assertIn("没确认", result["reply"])

    async def test_inventory_lost_after_skill_is_checked_again(self):
        async def completion(*args, **kwargs):
            if "craft_item" not in self.tools():
                return skill()
            self.node.inventory.clear()
            return finish()
        self.llm.tool_completion.side_effect = completion
        for plan in (decision(), PlanDecision(mode="direct")):
            self.runtime.planner.decide.return_value = plan
            self.node.inventory = {"oak_planks": 4}
            self.node.calls.clear()
            self.assertIn("没确认", (await self.runtime.run(REQUEST))["reply"])
            self.assertEqual(self.tools().count("craft_item"), 1)

    async def test_no_progress_reads_have_a_limit_and_never_insert_a_hint_in_batch(self):
        self.runtime.settings = example.replace(self.runtime.settings, task_max_steps=16, task_max_tool_calls=20)
        self.llm.tool_completion.return_value = {"tool_calls": [
            example.tool_call("inspect_inventory", {}, key) for key in ("a", "b")]}
        result = await self.runtime.run(REQUEST)
        self.assertIn("先停", result["reply"])
        self.assertEqual(self.tools().count("inspect_inventory"), 10)
        messages = self.llm.tool_completion.call_args.args[0]
        self.assertIn("没有取得进展", str(messages))
        self.assertNotIn("MISSING_TOOL_RESULT", str(messages))
        for index, message in enumerate(messages):
            if message.get("tool_calls"):
                self.assertEqual([m.get("tool_call_id") for m in messages[index+1:index+3]], ["a", "b"])

    async def test_checkpoint_tracks_verified_products_through_compaction(self):
        steps = [{"title": item, "skill": "craft_item", "success_criteria": "背包增量",
                  "verify_inventory": {"item": item, "mode": "increase", "count": 1}}
                 for item in ("crafting_table", "stone_pickaxe")]
        self.runtime.planner.decide.return_value = PlanDecision(mode="plan", goal="做石镐", steps=steps,
            outcome=decision("stone_pickaxe").outcome)
        self.llm.tool_completion.side_effect = [skill(), finish()]
        await self.runtime.run(MessageRequest(player=PLAYER, message="制作石镐"))
        other = await self.memory.begin_turn(PLAYER, "闲聊")
        await self.memory.end_turn(other, "completed")
        self.memory.config = MemoryConfig(auto_compact=True)
        self.memory.policy = example.replace(self.memory.policy, context_window=100, retain_turns=1, max_summary_chars=300)
        current = await self.memory.begin_turn(PLAYER, "上次做到了哪一步")
        history = await self.memory.build_context(current, "SYS", {}, [])
        self.assertTrue(current.session.shadowed_seqs())
        await self.memory.end_turn(current, "completed")
        self.assertIn("历史任务", str(history))
        await self.memory.close()
        stats = await (await self.open_memory()).stats(PLAYER)
        plan = stats["plan"]["plan"]
        self.assertEqual([step["status"] for step in plan["steps"]], ["done", "pending"])
        self.assertEqual(plan["recent_attempts"][0]["item"], "crafting_table")

    async def test_revision_cannot_erase_inventory_goal_or_assert_step_done(self):
        steps = [{"title": "重新检查", "success_criteria": "确认产物", "status": "done"}]
        self.llm.tool_completion.side_effect = [
            call("update_plan", {"steps": steps, "outcome": {"kind": "conversation"}}),
            call("update_plan", {"steps": steps}), finish()]
        result = await self.runtime.run(REQUEST)
        self.assertIn("没确认", result["reply"])
        plan = (await self.memory.stats(PLAYER))["plan"]["plan"]
        self.assertEqual(plan["outcome"]["kind"], "inventory")
        self.assertEqual(plan["steps"][0]["status"], "pending")

    async def test_two_missed_sight_lines_reject_terrain_and_navigation(self):
        access = Access()
        args = {"position": {"x": 8, "y": 64, "z": 0}}
        for _ in range(2):
            access.observe("mine_block", args, {"error": {"code": "NO_LINE_OF_SIGHT"}})
        self.assertTrue(access.reject("place_block", args))
        self.assertTrue(access.reject("goto_position", {"x": 6, "y": 64, "z": 0}))
        self.assertTrue(access.reject("terrain_step", {"direction": "east"}))
        self.assertIsNone(access.reject("goto_position", {"x": -4, "y": 64, "z": 0}))

    async def test_real_skill_composition_for_workbench_pick_and_furnace(self):
        # Controlled recipe/placement responses, real skill, verification, lease and protocol.
        recipes = {"oak_planks": ("oak_log", 1, 4), "crafting_table": ("oak_planks", 4, 1),
                   "stick": ("oak_planks", 2, 4), "stone_pickaxe": ("cobblestone", 3, 1),
                   "furnace": ("cobblestone", 8, 1)}
        def handle(request):
            payload = json.loads(request.content) if request.content else {}
            if payload.get("tool") == "resolve_resource":
                self.node.item = payload["arguments"]["query"]
                self.node.ingredient, self.node.required, self.node.batch = recipes[self.node.item]
                self.node.requires_table = self.node.item in ("furnace", "stone_pickaxe")
            response = self.node.handle(request)
            if self.node.item == "stone_pickaxe":
                if payload.get("tool") == "inspect_recipe":
                    content = response.json()
                    recipe = content["data"]["data"]["recipes"][0]
                    sticks = self.node.inventory.get("stick", 0)
                    recipe["ingredients"].append({"name": "stick", "count": 2, "available": sticks,
                                                  "missing": max(0, 2 - sticks)})
                    recipe["delta"].append({"name": "stick", "count": -2})
                    return httpx.Response(200, json=content)
                if payload.get("tool") == "craft_item":
                    self.node.inventory["stick"] -= 2
            return response

        self.api = handle
        for item in ("crafting_table", "stone_pickaxe", "furnace"):
            self.node.calls.clear()
            self.node.tables = []
            self.node.inventory = {"oak_log": 1, "cobblestone": 8, "oak_planks": 2}
            actions = [skill("oak_planks"), skill()]
            if item != "crafting_table":
                actions.append(call("place_block", {"block_name": "crafting_table", "face": "up",
                    "position": {"x": 2, "y": 64, "z": 0}, "reference_position": {"x": 2, "y": 63, "z": 0}}))
                if item == "stone_pickaxe":
                    actions.append(skill("stick"))
                actions.append(skill(item))
            self.runtime.planner.decide.return_value = decision(item)
            self.llm.tool_completion.side_effect = [*actions, finish()]
            with self.assertNoLogs("minemate.orchestration", level="WARNING"):
                result = await self.runtime.run(MessageRequest(player=PLAYER, message=f"制作一个{item}"))
            self.assertEqual(result["reply"], "做好了。")
            self.assertEqual(self.node.inventory[item], 1)
            self.assertEqual(self.tools().count("craft_item"), len(actions) - int(item != "crafting_table"))
            self.assertEqual(self.tools().count("place_block"), int(item != "crafting_table"))
            self.assertFalse(self.node.leased)

    async def test_removal_cannot_be_described_as_loot_by_a_direct_finish(self):
        pos = {"x": 3, "y": 64, "z": 0}
        for message in ("挖掉指定位置的石头", "采集一个圆石"):
            self.runtime.planner.decide.return_value = PlanDecision(mode="direct")
            self.llm.tool_completion.side_effect = [call("inspect_block", {"position": pos}),
                call("mine_block", {"position": pos, "block_name": "stone"}),
                {"content": "圆石拿到了。"}, finish("圆石拿到了。")]
            result = await self.runtime.run(MessageRequest(player=PLAYER, message=message))
            self.assertNotIn("拿到了", result["reply"])
            self.assertIn("没确认", result["reply"])
            end = self.memory._sessions["steve"].events[-1]
            self.assertEqual(end.data["reason"], "partial" if "采集" in message else "completed")
        self.assertEqual(self.tools().count("mine_block"), 2)

    async def test_no_stand_disallows_repeated_coordinate_changes_in_direct_and_plan(self):
        pos = {"x": 3, "y": 64, "z": 0}
        for mode in ("direct", "plan"):
            self.runtime.planner.decide.return_value = decision(mode=mode)
            self.llm.tool_completion.side_effect = [
                call("find_interaction_positions", {"position": pos}),
                call("goto_position", {**pos, "x": 4}), call("mine_block", {"position": pos, "block_name": "stone"}),
                finish()]
            result = await self.runtime.run(REQUEST)
            self.assertIn("没确认", result["reply"])
            self.assertIn("find_interaction_positions", self.tools())
            self.assertNotIn("goto_position", self.tools())
            self.assertNotIn("mine_block", self.tools())
            self.assertIn("TARGET_ABANDONED", str(self.llm.tool_completion.call_args.args[0]))

    async def test_steering_arrives_at_finish_accepted_consumed_answered(self):
        self.runtime.planner.decide.return_value = PlanDecision(mode="direct")
        receipts = []

        async def completion(messages, *args, **kwargs):
            if not receipts:
                receipts.append(await self.runtime.accept_steering(MessageRequest(player=PLAYER, message="先说你好")))
                return finish("旧回复")
            self.assertIn("[玩家插话] 先说你好", str(messages))
            return finish("你好")
        self.llm.tool_completion.side_effect = completion
        result = await self.runtime.run(MessageRequest(player=PLAYER, message="聊天"))
        self.assertEqual(result["reply"], "你好")
        self.assertTrue(receipts[0]["persisted"])
        stored = (await self.memory.stats(PLAYER))["steering"]
        self.assertEqual(stored[-1]["id"], receipts[0]["id"])
        self.assertEqual(stored[-1]["status"], "answered")
        self.assertFalse((await self.runtime.accept_steering(REQUEST))["accepted"])

    async def test_cancel_and_reload_preserves_plan_and_unanswered_steering_without_replay(self):
        self.api = self.slow_recipe
        self.llm.tool_completion.side_effect = [skill()]
        work = asyncio.create_task(self.runtime.run(REQUEST))
        await asyncio.wait_for(self.started.wait(), 2)
        ack = await self.runtime.accept_steering(MessageRequest(player=PLAYER, message="改为做石镐"))
        self.assertTrue(ack["persisted"])
        self.assertFalse((await self.runtime.accept_steering(MessageRequest(player="Alex", message="a")))["accepted"])
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        await self.memory.close()
        restarted = await self.open_memory()
        turn = await restarted.begin_turn(PLAYER, "上次任务怎样了")
        stats = await restarted.stats(PLAYER)
        self.assertEqual(stats["steering"][-1]["status"], "deferred")
        self.assertEqual(stats["plan"]["plan"]["goal"], "制作物品")
        history = turn.session.derive_messages("SYS")
        self.assertIn("改为做石镐", str(history))
        self.assertNotIn("craft_item", self.tools())

    async def test_v1_upgrade_and_partial_tool_log_keep_confirmed_sibling(self):
        turn = await self.memory.begin_turn(PLAYER, "测试")
        await self.memory.start_step(turn)
        await self.memory.record_assistant(turn, None, [example.tool_call("demo", identity=n) for n in ("a", "b")])
        await self.memory.record_tool_result(turn, "a", "demo", {"success": True, "data": {"status": "completed"}})
        await self.memory.close()
        db = sqlite3.connect(self.path)
        try:
            with db:
                db.execute("UPDATE memory_meta SET value='1' WHERE key='format_version'")
        finally:
            db.close()
        restarted = await self.open_memory()
        resumed = await restarted.begin_turn(PLAYER, "查状态")
        tools = [m for m in resumed.session.derive_messages("SYS") if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in tools], ["a", "b"])
        self.assertIn("completed", tools[0]["content"])
        self.assertIn("INTERRUPTED", tools[1]["content"])
        self.assertFalse(resumed.session.degraded)
        await restarted.close()

    async def test_compaction_cancellation_persists_balanced_events(self):
        first = await self.memory.begin_turn(PLAYER, "x" * 2000)
        await self.memory.end_turn(first, "completed")
        second = await self.memory.begin_turn(PLAYER, "y" * 2000)
        await self.memory.end_turn(second, "completed")
        self.memory.config = MemoryConfig(auto_compact=True)
        current = await self.memory.begin_turn(PLAYER, "继续")
        self.memory.policy = example.replace(self.memory.policy, context_window=100, retain_turns=1)
        self.memory.summarizer = AsyncMock()
        self.memory.summarizer.summarize.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.memory.build_context(current, "SYS", {}, [])
        await self.memory.end_turn(current, "cancelled")
        events = self.memory.store.load_events(current.session.id)
        self.assertEqual([e.type for e in events[-3:]], [EventType.COMPACTION_START, EventType.COMPACTION_END, EventType.TURN_END])
        self.assertFalse(current.session.degraded)

    async def test_summary_fallback_preserves_newest_failure(self):
        model = AsyncMock()
        model.summarize.side_effect = ValueError("mock")
        adaptive = AdaptiveSummarizer(model)
        text = await adaptive.summarize("a" * 5000 + "ITEM_UNREACHABLE", max_chars=500)
        self.assertIn("ITEM_UNREACHABLE", text)
        self.assertEqual((adaptive.attempts, adaptive.fallbacks), (1, 1))

    async def test_orphan_and_repeated_results_filtered(self):
        result = {"role": "tool", "tool_call_id": "one", "content": "{}"}
        messages = [result, {"role": "assistant", **call("demo")}, result, result,
                    {"role": "user", "content": "插话"}, result]
        with self.assertLogs("minemate.orchestration", level="WARNING"):
            AgentRuntime._ensure_tool_protocol(messages)
        self.assertEqual([m["role"] for m in messages], ["assistant", "tool", "user"])

    async def test_guard_distinguishes_blacklisted_drop_and_alternative(self):
        access = Access()
        args = {"item_name": "stone", "entity_id": 8}
        access.observe("collect_item", args, {"success": False, "error": {"code": "ITEM_UNREACHABLE"}})
        self.assertTrue(access.reject("collect_item", args))
        self.assertTrue(access.reject("collect_item", {"item_name": "stone"}))
        self.assertIsNone(access.reject("collect_item", {**args, "entity_id": 9}))
        for x in (1, 2):
            access.observe("goto_position", {"x": x, "y": 63, "z": -1}, {"error": {"code": "NAVIGATION_FAILED"}})
        self.assertTrue(access.reject("goto_position", {"x": 3, "y": 63, "z": -1}))
        self.assertIsNone(access.reject("goto_position", {"x": 10, "y": 63, "z": -1}))

    async def test_switching_to_direct_tools_cannot_retarget_failed_skill_drop(self):
        access = Access()
        error = {"code": "ITEM_UNREACHABLE", "details": {"entityId": 9}}
        access.observe_skill("route", {"success": False, "error": error, "data": {"steps": [
            {"tool": "collect_item", "arguments": {"item_name": "stone"},
             "result": {"success": False, "error": error}}]}})
        self.assertIn("route", access.abandoned_skills)
        self.assertTrue(access.reject("collect_item", {"entity_id": 9, "item_name": "stone"}))
        self.assertIsNone(access.reject("collect_item", {"entity_id": 10, "item_name": "stone"}))

    async def test_invalid_inventory_plan_and_unknown_skill_are_rejected(self):
        model = AsyncMock()
        model.plan.side_effect = [{"mode": "direct", "outcome": {"kind": "inventory"}},
                                  {"mode": "direct", "outcome": {"required_skill": "absent"}}]
        self.assertEqual((await Planner(model).decide([], [])).reason, "planner_fallback")
