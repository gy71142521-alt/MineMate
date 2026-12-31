"""Python-owned control tools for the planned runtime.

These tools are not registered in Node: they affect the orchestration loop, not
Minecraft. Node remains the only source for game tool schemas.
"""

from __future__ import annotations

from copy import deepcopy
import json

from .models import FinishArgs, UpdatePlanArgs

SINGLE_CONTROL_CALL_RULE = (
    "execute_skill、update_plan、finish_task 每次必须单独调用："
    "该条响应的 tool_calls 数组只能包含这一项，不能与其他工具或另一个 Skill 混用；"
    "等待本次结果返回后，下一条响应再调用下一项。"
)


def skill_first_toolset(node_tools: list[dict], skill_definitions: list[dict]) -> tuple[list[dict], dict[str, str]]:
    """构建模型可见视图；完整 Node 目录继续供 Skill/HTTP 执行使用。

    这里只维护路由关系，不复制游戏 Schema。只有已注册的 Skill 才能替代入口。
    精确坐标挖掘、战斗索敌和独立熔炉操作仍需保留底层工具。
    """
    names = {item["name"] for item in skill_definitions}
    replacements = {}
    if "build_house" in names:
        replacements["build_house_batch"] = "build_house"
    if "craft_item" in names:
        replacements["craft_item"] = "craft_item"
    if "explore_and_find" in names:
        replacements["find_block"] = "explore_and_find"
        # find_entity 同时供战斗索敌使用，不能将所有实体查询强制变成搜索 Skill。
    if "smelt_item" in names:
        replacements["smelt_item"] = "smelt_item"
    preferences = {
        "inspect_containers": ("register_containers", "登记/记住附近箱子或查看用途记忆优先execute_skill(skill=register_containers)。本只读工具仅返回已加载容器位置，不提供库存或持久化。"),
        "transfer_item": ("withdraw_items", "从登记容器取出多个物品优先execute_skill(skill=withdraw_items)；本工具仅用于明确指定单箱单物品转移。"),
        "mine_block": ("gather_resource", "仅用于挖掘玩家明确指定坐标的单个方块。按资源名称/数量采集必须优先 execute_skill(skill=gather_resource)，不要手动组合挖掘与拾取。"),
        "find_entity": ("explore_and_find", "按类型寻找/接近生物优先 execute_skill(skill=explore_and_find)；本工具保留用于战斗索敌和精确实体筛选。"),
        "furnace_add_input": ("smelt_item", "整体熔炼目标优先 execute_skill(skill=smelt_item)；本工具仅用于独立添加/补充指定熔炉的原料。"),
        "furnace_add_fuel": ("smelt_item", "整体熔炼目标优先 execute_skill(skill=smelt_item)；本工具仅用于独立添加/补充指定熔炉的燃料。"),
    }
    if "mine_vein" in names:
        replacements["inspect_prospect"] = "mine_vein"
        # 专用矿脉执行入口交给 Skill 管理统一预算，避免模型自行拆开绕过限制。
        for name in ("inspect_mining_route", "mine_route_block", "mine_vein_block"):
            replacements[name] = "mine_vein"
        preferences["mine_block"] = ("mine_vein", "矿石/矿脉采集优先 execute_skill(skill=mine_vein)；木材、沙子等使用 gather_resource。此工具仅供玩家明确指定坐标的单块操作。")
    if "chop_tree" in names:
        preferences["inspect_tree"] = ("chop_tree", "只读树木调查。玩家要求砍树时直接调用 chop_tree，由技能选树、导航并清除低枝。")
        preferences["mine_block"] = ("chop_tree", "砍一棵树/砍掉指定树优先execute_skill(skill=chop_tree)，不要拆成逐格砍和搭柱；矿脉用mine_vein，按数量收集原木/沙子用gather_resource。本工具保留明确坐标的单块操作。")
    if "deposit_items" in names:
        preferences["transfer_item"] = ("deposit_items", "分类入库、接收玩家丢物、源箱搬运优先execute_skill(skill=deposit_items)；从登记箱子取物用withdraw_items。本工具仅用于明确指定单箱单物品转移。")
    visible = []
    for original in node_tools:
        definition = deepcopy(original)
        function = definition["function"]
        name = function["name"]
        if name == "mine_block" and "build_house" in names:
            function.get("parameters", {}).get("properties", {}).pop("clear_snow_layer", None)
        if name == "mine_block" and "mine_vein" in names:
            function.get("parameters", {}).get("properties", {}).pop("canopy_exit", None)
        if name in {"place_block", "inspect_placement"} and names.intersection({"craft_item", "smelt_item"}):
            function.get("parameters", {}).get("properties", {}).pop("keep_exit", None)
        if name == "clear_path" and "chop_tree" in names:
            function.get("parameters", {}).get("properties", {}).pop("log_entity_id", None)
        if name == "terrain_step" and "mine_vein" in names:
            function.get("parameters", {}).get("properties", {}).pop("prospect_from", None)
        if "chop_tree" in names and name in {"goto_position", "find_interaction_positions"}:
            function.get("parameters", {}).get("properties", {}).pop("canopy_descent", None)
        if "explore_and_find" in names and name == "goto_position":
            function.get("parameters", {}).get("properties", {}).pop("dry_waypoint", None)
        if name in replacements:
            if name != "smelt_item":
                continue
            actions = function["parameters"].get("properties", {}).get("action", {})
            if "enum" not in actions:
                continue
            actions["enum"] = [action for action in actions["enum"] if action != "start"]
            if not actions["enum"]:
                continue
            function["description"] = "仅查询/取出旧 smelt_item 任务的产物；启动熔炼必须使用 execute_skill(skill=smelt_item)。"
        if name in preferences and preferences[name][0] in names:
            function["description"] = preferences[name][1] + " " + function["description"]
        visible.append(definition)
    present = {item["function"]["name"] for item in node_tools}
    return visible, {tool: skill for tool, skill in replacements.items() if tool in present}


FINISH_TOOL = {
    "type": "function",
    "function": {
        "name": "finish_task",
        "description": SINGLE_CONTROL_CALL_RULE + "结束当前任务。只有真正完成、部分完成或无法继续时才调用。summary 是给玩家的自然聊天。受阻时交代已核实的进度、具体障碍或未确认之处，保留关键数量。需要帮助就问一个能决定下一步的问题，不列日志和错误码。",
        "parameters": FinishArgs.model_json_schema(),
    },
}
FINISH_TOOL["function"]["description"] += (
    " reason说明停止原因：waiting_player等指路、决策、补料或到场，waiting_world等世界条件，unknown_result结果未确认，"
    "clarification缺少明确目标，unsupported能力不支持，partial部分完成，"
    "cancelled玩家取消；不得用completed掩盖未知结果。"
)


UPDATE_PLAN_TOOL = {
    "type": "function",
    "function": {
        "name": "update_plan",
        "description": SINGLE_CONTROL_CALL_RULE + "根据真实结果修改剩余计划；步骤是结果目标，不是固定工具调用。每步skill使用Skill名，步骤verify_inventory是单个对象或省略；outcome.required_skill及outcome.verify_inventory为最终目标字段。",
        "parameters": UpdatePlanArgs.model_json_schema(),
    },
}


def execute_skill_tool(skill_definitions: list[dict]) -> dict:
    """Build the Python-owned Skill dispatch tool from the live Skill Registry.

    Skill parameters remain validated by SkillRegistry. The outer schema keeps
    arguments open so the Node-owned tool schemas are not duplicated here.
    """
    names = [item.get("name") for item in skill_definitions
             if isinstance(item, dict) and isinstance(item.get("name"), str)]
    details = "; ".join(
        f"{item['name']}: {item.get('description', '')}; parameters={json.dumps(item.get('parameters', {}), ensure_ascii=False, separators=(',', ':'))}"
        for item in skill_definitions if isinstance(item, dict) and isinstance(item.get("name"), str)
    )
    return {
        "type": "function",
        "function": {
            "name": "execute_skill",
            "description": SINGLE_CONTROL_CALL_RULE + "优先入口：搜索、采集、砍树、合成、熔炼目标应调用对应已注册 Skill，不要自行拼接其底层工具。Skill 会校验参数、调用真实 Node 工具并独立核验结果。craft_item只合成请求的目标，不递归制作中间物；先检查配方，缺的木板/木棍若可由现有背包或仓库材料制作，须逐个独立调用craft_item制作并核验后再做目标。只有缺少不可加工的原始材料才等待玩家；不要把最终Skill的MATERIALS_MISSING当作中间物合成成功。不要绕回同名Node工具。可用Skill：" + details,
            "parameters": {
                "type": "object",
                "properties": {
                    "skill": {"type": "string", "enum": names},
                    "arguments": {"type": "object", "additionalProperties": True},
                },
                "required": ["skill", "arguments"],
                "additionalProperties": False,
            },
        },
    }


CONTROL_TOOL_NAMES = frozenset({"finish_task", "update_plan", "execute_skill"})
