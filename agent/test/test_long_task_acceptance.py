"""Whole chains through real Runtime/Skill/TaskManager and shared Mock HTTP.

Model choices are scripted, not a model-quality evaluation or Minecraft test.
"""
import asyncio
import copy
import json
from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock

import httpx

from app.config import load_settings
from app.containers import ContainerStore
from app.execution.manager import TaskManager
from app.intent import MessageRequest
from app.llm_client import LLMError
from app.memory import DeterministicSummarizer, MemoryConfig, MemoryManager, SQLiteEventStore
from app.orchestration import AgentRuntime, PlanDecision
from app.tool_client import ToolClient
from skills import SkillManager
from skills.catalog import create_skill_registry
from fixtures.long_task_world import LongTaskWorld, TABLE, CHEST, FURNACE, key


PLAYER = "Steve"
AXE_GOAL = "采集这棵树的橡木原木，制作一把木斧并分类入库；材料或空间不足就停下等我。"
IRON_GOAL = "从登记仓库拿3个粗铁和1块煤，投入面前熔炉，等铁锭好了再取出并分类入库。"


def call(name, arguments, identity):
    return {"tool_calls": [{"id": identity, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def skill(name, arguments, identity):
    return call("execute_skill", {"skill": name, "arguments": arguments}, identity)


def finish(status="completed", reason=None):
    return call("finish_task", {"status": status, "summary": "本次任务已经核对。" if status == "completed" else "还没完成，等条件满足后继续。",
                                **({"reason": reason} if reason else {})}, "finish-" + status)


def axe_plan(*, deposit=True):
    return PlanDecision.model_validate({"mode": "plan", "goal": AXE_GOAL, "steps": [
        {"title": "采集原木", "skill": "gather_resource", "success_criteria": "背包3个橡木原木", "verify_inventory": {"item": "oak_log", "mode": "at_least", "count": 3}},
        {"title": "合成木板", "skill": "craft_item", "success_criteria": "新增12木板", "verify_inventory": {"item": "oak_planks", "mode": "increase", "count": 12}},
        {"title": "合成工作台供放置", "skill": "craft_item", "success_criteria": "新增工作台", "verify_inventory": {"item": "crafting_table", "mode": "increase", "count": 1}},
        {"title": "合成木棍", "skill": "craft_item", "success_criteria": "新增4木棍", "verify_inventory": {"item": "stick", "mode": "increase", "count": 4}},
        {"title": "合成木斧", "skill": "craft_item", "success_criteria": "新增木斧", "verify_inventory": {"item": "wooden_axe", "mode": "increase", "count": 1}},
        *([{"title": "分类存入木斧", "skill": "deposit_items", "success_criteria": "箱存增1且背包减1"}] if deposit else [])],
        "outcome": {"kind": "action", "required_skill": "deposit_items"} if deposit else {
            "kind": "inventory", "required_skill": "craft_item", "verify_inventory": [{"item": "wooden_axe", "count": 1, "mode": "increase"}]}})


def axe_calls(*, deposit=True):
    calls = [skill("gather_resource", {"resource": "oak_log", "count": 3}, "gather"),
        skill("craft_item", {"item_name": "oak_planks", "count": 12}, "planks"),
        skill("craft_item", {"item_name": "crafting_table", "count": 1}, "table"),
        call("place_block", {"block_name": "crafting_table", "position": TABLE,
                            "reference_position": {**TABLE, "y": 63}, "face": "up"}, "place-table"),
        skill("craft_item", {"item_name": "stick", "count": 4}, "sticks"),
        skill("craft_item", {"item_name": "wooden_axe", "count": 1}, "axe")]
    if deposit:
        calls.append(skill("deposit_items", {"mode": "inventory", "items": [{"item_name": "wooden_axe", "count": 1}]}, "store-axe"))
    return calls


def iron_plan(*, product_goal=False):
    return PlanDecision.model_validate({"mode": "plan", "goal": IRON_GOAL, "steps": [
        {"title": "从仓库取原料和煤", "skill": "withdraw_items", "success_criteria": "实际拿取3粗铁1煤"},
        {"title": "投放原料和燃料", "skill": "smelt_item", "success_criteria": "炉内和背包消耗核对，仅完成投料"},
        {"title": "取出已完成产物后分类入库", "skill": "deposit_items", "success_criteria": "背包铁锭转入同类仓库"}],
        "outcome": {"kind": "inventory", "required_skill": "smelt_item", "verify_inventory": [{"item": "iron_ingot", "mode": "increase", "count": 3}]} if product_goal else {
            "kind": "action", "required_skill": "deposit_items"}})


def iron_loading():
    return [skill("withdraw_items", {"items": [{"item_name": "raw_iron", "count": 3}, {"item_name": "coal", "count": 1}]}, "withdraw"),
            skill("smelt_item", {"item_name": "raw_iron", "count": 3, "fuel_name": "coal", "furnace_position": FURNACE}, "load")]


class LongTaskAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[2]
        cls.exported = json.loads(subprocess.check_output(["node", str(Path(__file__).parent / "fixtures" / "long_task_catalog.js")],
            cwd=cls.root / "minecraft-bot", encoding="utf-8"))

    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.node = LongTaskWorld(self.exported)
        self.settings = replace(load_settings({}), llm_api_key="unit-placeholder", llm_model="mock", tool_calling_enabled=True,
            task_timeout=15, task_max_steps=16, task_max_tool_calls=32, skill_max_tool_calls=192, memory_auto_compact=False)
        self.model = AsyncMock()
        self.open_services()
        await self.memory.startup()

    def open_services(self):
        self.store = ContainerStore(Path(self.directory.name) / "containers.sqlite3")
        self.memory = MemoryManager(SQLiteEventStore(Path(self.directory.name) / "memory.sqlite3"),
                                    MemoryConfig(auto_compact=False), DeterministicSummarizer())
        self.client = ToolClient(self.settings, httpx.MockTransport(self.node.handle))
        self.executor = TaskManager(self.client, poll_interval=0.001, heartbeat_interval=0.01)
        self.skills = SkillManager(create_skill_registry(self.store, container_world_id="acceptance"), self.executor)
        self.planner = AsyncMock()
        self.planner.decide.return_value = axe_plan()
        self.runtime = AgentRuntime(self.settings, self.model, self.client, memory=self.memory, planner=self.planner, skill_manager=self.skills)

    async def restart_python(self):
        await self.executor.close()
        await self.memory.close()
        self.store.close()
        self.open_services()
        await self.memory.startup()

    async def asyncTearDown(self):
        await self.executor.close()
        await self.memory.close()
        self.store.close()

    def register(self, item):
        self.store.observe("acceptance", "overworld", self.node.observation(), self.exported["categories"][item])

    async def run_calls(self, calls, *, message=AXE_GOAL, status="completed", reason=None):
        self.model.tool_completion.side_effect = [*calls, finish(status, reason)]
        return await self.runtime.run(MessageRequest(player=PLAYER, message=message))

    def count(self, tool, **matching):
        return len([args for name, args in self.node.calls if name == tool and all(args.get(k) == v for k, v in matching.items())])

    def assert_chain_state(self):
        self.assertEqual(self.node.stock.get("wooden_axe"), 1)
        self.assertEqual({name: count for name, count in self.node.inventory.items() if count}, {"oak_planks": 3, "stick": 2})
        self.assertEqual(self.node.placed[key(TABLE)], "crafting_table")
        self.assertEqual(len(self.node.resources), 0)
        self.assertEqual(self.count("mine_block"), 3)
        self.assertEqual(self.count("craft_item"), 4)
        self.assertEqual(self.count("place_block"), 1)
        self.assertEqual(len([entry for entry in self.node.mutations
            if entry["tool"] == "transfer_item" and entry["arguments"].get("direction") == "deposit"
            and entry["arguments"].get("item_name") == "wooden_axe"]), 1)
        self.assertFalse(self.node.leased)
        self.assertEqual(self.runtime.progress(PLAYER)["task"]["status"], "completed")

    async def test_empty_inventory_to_axe_in_warehouse_runs_real_skills_and_conserves_materials(self):
        self.register("wooden_axe")
        self.assertEqual(self.node.inventory, {})
        await self.run_calls(axe_calls())
        self.assert_chain_state()
        self.assertEqual(self.runtime.progress(PLAYER)["task"]["verified_skill_steps"], 6)
        self.assertTrue(all(record["status"] == "completed" for record in self.executor.records.values()))

    async def test_partial_gather_restart_then_whole_chain_does_not_restart_completed_work(self):
        self.register("wooden_axe")
        self.node.resources.pop((2, 66, 0))
        await self.run_calls(axe_calls()[:1], status="partial", reason="waiting_player")
        saved = await self.memory.latest_task_checkpoint(PLAYER)
        self.assertEqual(saved["lifecycle"]["resume_policy"], "continue")
        self.assertEqual(self.node.inventory.get("oak_log"), 2)
        self.node.resources[(2, 66, 0)] = "oak_log"
        await self.restart_python()
        with self.assertLogs("minemate.orchestration", level="INFO") as logs:
            await self.run_calls(axe_calls(), message="继续")
        self.assert_chain_state()
        self.assertEqual(self.runtime.progress(PLAYER)["task"]["task_id"], saved["task_id"])
        self.assertTrue(any("固定目标续做" in line for line in logs.output))
        self.planner.decide.assert_not_awaited()

    async def test_history_of_completed_crafts_does_not_verify_missing_final_product_after_restart(self):
        self.planner.decide.return_value = axe_plan(deposit=False)
        await self.run_calls(axe_calls(deposit=False), status="partial", reason="waiting_player")
        saved = await self.memory.latest_task_checkpoint(PLAYER)
        self.assertEqual(self.node.inventory.pop("wooden_axe"), 1)
        await self.restart_python()
        mutations = copy.deepcopy(self.node.mutations)
        await self.run_calls([], message="继续")
        self.assertEqual(self.runtime.progress(PLAYER)["task"]["task_id"], saved["task_id"])
        self.assertEqual(self.runtime.progress(PLAYER)["task"]["status"], "partial")
        self.assertEqual(self.node.mutations, mutations)
        self.assertEqual(self.count("craft_item"), 4)

    async def test_full_warehouse_after_crafting_resumes_only_storage_after_restart(self):
        self.register("wooden_axe")
        self.node.stock_limit = 0
        await self.run_calls(axe_calls(), status="partial", reason="waiting_player")
        saved = await self.memory.latest_task_checkpoint(PLAYER)
        self.assertEqual(self.node.inventory.get("wooden_axe"), 1)
        self.assertEqual(self.count("craft_item"), 4)
        self.node.stock_limit = 64
        await self.restart_python()
        await self.run_calls(axe_calls()[-1:], message="继续")
        self.assert_chain_state()
        self.assertEqual(self.runtime.progress(PLAYER)["task"]["task_id"], saved["task_id"])
        # A full box rejected the first attempt without any inventory effect.
        self.assertEqual(self.count("transfer_item", direction="deposit", item_name="wooden_axe"), 2)
        self.planner.decide.assert_not_awaited()

    async def test_crafting_tool_text_cannot_complete_missing_final_product(self):
        self.register("wooden_axe")
        self.planner.decide.return_value = axe_plan(deposit=False)
        original = self.node.handle
        def steal_only_axe(request):
            if request.url.path == "/api/tools/execute":
                payload = json.loads(request.content)
                if payload["tool"] == "craft_item" and payload["arguments"]["item_name"] == "wooden_axe":
                    self.node.steal_craft_once = True
            return original(request)
        self.client.transport = httpx.MockTransport(steal_only_axe)
        await self.run_calls(axe_calls(deposit=False))
        self.assertEqual(self.node.inventory.get("wooden_axe", 0), 0)
        self.assertEqual(self.runtime.progress(PLAYER)["task"]["status"], "partial")
        self.assertEqual(self.node.stock.get("wooden_axe", 0), 0)

    async def test_real_transfer_uncertain_after_delivery_cannot_restart_chain_after_python_restart(self):
        self.register("wooden_axe")
        self.node.uncertain_once = "transfer_item"
        await self.run_calls(axe_calls(), status="partial")
        self.assertEqual(self.node.stock["wooden_axe"], 1)
        saved = await self.memory.latest_task_checkpoint(PLAYER)
        self.assertEqual(saved["lifecycle"]["state"], "needs_inspection")
        mutations = copy.deepcopy(self.node.mutations)
        await self.restart_python()
        self.model.tool_completion.reset_mock(side_effect=True)
        with self.assertRaises(LLMError) as error:
            await self.runtime.run(MessageRequest(player=PLAYER, message="继续"))
        self.assertEqual(error.exception.code, "RESUME_INSPECTION_REQUIRED")
        self.assertEqual(self.node.mutations, mutations)
        self.model.tool_completion.assert_not_awaited()

    def prepare_iron(self, *, product_goal=False):
        self.node.resources = {}
        self.node.stock = {"raw_iron": 3, "coal": 1}
        self.node.placed[key(FURNACE)] = "furnace"
        self.register("iron_ingot")
        self.planner.decide.return_value = iron_plan(product_goal=product_goal)

    async def test_warehouse_to_furnace_wait_restart_take_and_store_product_conserves_all_items(self):
        self.prepare_iron()
        await self.run_calls(iron_loading(), message=IRON_GOAL, status="partial", reason="waiting_world")
        saved = await self.memory.latest_task_checkpoint(PLAYER)
        self.assertEqual(saved["lifecycle"]["state"], "waiting_world")
        self.assertEqual(self.node.furnace["input"], {"name": "raw_iron", "count": 3})
        self.assertEqual(self.node.furnace["fuel"], {"name": "coal", "count": 1})
        self.assertEqual(self.node.inventory.get("iron_ingot", 0), 0)
        self.assertFalse(self.node.leased)
        self.node.finish_smelting()  # Explicit world event; inspections never manufacture output.
        await self.restart_python()
        await self.run_calls([call("open_furnace", {"position": FURNACE}, "observe-product"),
            call("furnace_take_output", {"position": FURNACE, "item_name": "iron_ingot", "count": 3}, "take"),
            skill("deposit_items", {"mode": "inventory", "items": [{"item_name": "iron_ingot", "count": 3}]}, "store-iron")], message="继续")
        self.assertEqual(self.node.stock, {"raw_iron": 0, "coal": 0, "iron_ingot": 3})
        self.assertFalse(any(self.node.inventory.values()))
        self.assertIsNone(self.node.furnace["output"])
        self.assertEqual(self.count("furnace_add_input"), 1)
        self.assertEqual(self.count("furnace_add_fuel"), 1)
        self.assertEqual(self.count("furnace_take_output"), 1)
        self.assertEqual(self.runtime.progress(PLAYER)["task"]["task_id"], saved["task_id"])
        self.assertEqual(self.runtime.progress(PLAYER)["task"]["status"], "completed")
        self.planner.decide.assert_not_awaited()
        self.assertFalse(self.node.leased)

    async def test_furnace_loading_does_not_complete_product_inventory_goal(self):
        self.prepare_iron(product_goal=True)
        await self.run_calls(iron_loading(), message="拿3个粗铁和1块煤熔炼，目标是3个铁锭入包。")
        self.assertEqual(self.runtime.progress(PLAYER)["task"]["status"], "partial")
        self.assertEqual(self.node.inventory.get("iron_ingot", 0), 0)
        self.assertIsNone(self.node.furnace["output"])
        self.assertEqual(self.count("furnace_take_output"), 0)

    async def test_cancel_during_real_skill_dispatch_cleans_lease_and_never_resumes_old_authorization(self):
        self.register("wooden_axe")
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.node.handle
        async def hold_mining(request):
            if request.url.path == "/api/tools/execute" and json.loads(request.content)["tool"] == "mine_block":
                entered.set()
                await release.wait()
            return original(request)
        self.client.transport = httpx.MockTransport(hold_mining)
        self.model.tool_completion.side_effect = [axe_calls()[0]]
        task = asyncio.create_task(self.runtime.run(MessageRequest(player=PLAYER, message=AXE_GOAL)))
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.node.leased)
        self.assertEqual(self.count("mine_block"), 0)
        self.assertEqual(self.node.inventory, {})
        await self.restart_python()
        with self.assertRaises(LLMError):
            await self.runtime.run(MessageRequest(player=PLAYER, message="继续"))
        self.assertEqual(self.node.inventory, {})
