"""Turn-local advice from survival receipts. Never dispatch actions or certify a goal."""
from __future__ import annotations

from dataclasses import dataclass

from ..execution.manager import ExecutionError
from .checkpoints import _counts
from .checks import point
from .work_recovery import settled_steps


@dataclass(frozen=True)
class Obstacle:
    cause: str
    check: str
    question: str
    progress: str = ""

    def hint(self, *, inspect: bool, stalled: bool) -> str:
        if inspect:
            advice = "现场或动作结果仍需核对。只读检查，不继续挖放、换目标或重发。无法核实就用 unknown_result 结束。"
        elif stalled:
            advice = "已有多次失败。核对实际进度，没有新依据就直接 finish_task 求助，不能换参数重复同一路线。"
        else:
            advice = self.check
        return (f"[受阻提示] {self.progress}{self.cause}{advice}"
                f"需要帮助时可问「{self.question}」按实际目标措辞，保留原限制。")

    def reply(self, *, inspect: bool) -> str:
        pause = "我先停下核实" if inspect else "我先停一下"
        return f"{self.progress}{self.cause}{pause}，{self.question}"

    def assist(self, summary: str, *, inspect: bool) -> str:
        """Keep the model's specific report. Fill an empty stop or a missing help request."""
        if vague_stop(summary):
            return self.reply(inspect=inspect)
        if "？" in summary or "?" in summary:
            return summary
        report = summary.rstrip(" ，,。！!") + "。"
        return report + self.question if len(report + self.question) <= 200 else summary


def vague_stop(summary: str) -> bool:
    # This is only a wording fallback. It must never govern actions or resumption.
    return summary.strip(" 。！!…") in {"失败了", "失败", "做不到", "没完成", "无法继续", "我先停一下",
                                       "先停一下", "先停下", "还没确认完成", "卡住了", "需要帮助"}


def inspection_request(blocked_skills: dict[str, str]) -> str:
    """A missing acknowledgement is not a failed action or evidence of a partial yield."""
    skill = next(iter(blocked_skills)) if len(blocked_skills) == 1 else None
    if skill == "craft_item":
        return "合成还没确认完成，成品和用料得再核对。我先停一下，不重复合成。"
    subject, question = {
        "mine_vein": ("采矿", "能帮我核对一下我这边的落脚点和退路吗？"),
        "chop_tree": ("砍树", "能帮我看看原树和落脚处吗？"),
        "gather_resource": ("采集", "能帮我看看地上还有掉落物吗？"),
        "build_house": ("建房", "能帮我看看原址上已经放了哪些方块吗？"),
    }.get(skill, ("刚才的操作", "能帮我核对一下现场吗？"))
    return f"{subject}还没确认完成，我先停一下，不会重复操作。{question}"


def _stock(details: dict) -> str:
    """Use the independent in-lease snapshots, never collected/current_count or the plan."""
    item, total = details.get("item_name"), details.get("requested_total")
    if (not isinstance(item, str) or not item or details.get("count_mode") != "total"
            or type(total) is not int or not 1 <= total <= 256):
        return ""
    try:
        observation = details["recovery_observation"]
        dimension = details["dimension"]
        if not isinstance(dimension, str) or not dimension:
            return ""
        _counts(observation["before"], dimension)
        count = _counts(observation["after"], dimension).get(item, 0)
    except (ExecutionError, KeyError, AttributeError, TypeError, ValueError):
        return ""
    if count == 0:
        return f"上次检查背包时还差 {total} 个。"
    gap = f"还差 {total - count} 个" if count < total else "数量够了"
    return f"上次看包里有 {count} 个，{gap}。"


def _field_progress(steps: list, details: dict) -> str:
    """Count distinct confirmed locations, not candidate lists, attempts or pending moves."""
    waypoints = {point(p) for p in details.get("waypoints") or []}
    visited, removed = set(), set()
    for step in steps:
        result = step["result"]
        data, args = result.get("data") or {}, step.get("arguments") or {}
        if (step["status"] != "completed" or result.get("success") is not True
                or result.get("error") or data.get("status") != "completed"):
            continue
        pos = point(args)
        if pos is None:
            continue
        if (step["tool"] == "goto_position" and pos in waypoints and args.get("arrival_range") == 0
                and (data.get("movement") or {}).get("status") == "arrived"):
            visited.add(pos)
        if (step["tool"] == "mine_block" and data.get("blockRemoved") is True
                and point(data) == pos and args.get("block_name") in (details.get("sources") or [])):
            removed.add(pos)
    if len(removed) >= 2:
        return f"挖了 {len(removed)} 处，"
    if len(visited) >= 2:
        return f"换了 {len(visited)} 个地方，"
    return ""


def _building_progress(steps: list, details: dict) -> str:
    """Only a completed batch at this site supports a historical placement count."""
    placed, required = details.get("placed"), details.get("required")
    if type(placed) is not int or type(required) is not int or not 0 < placed <= required <= 64:
        return ""
    for step in reversed(steps):
        if step.get("tool") != "build_house_batch" or step["status"] != "completed":
            continue
        args, receipt = step.get("arguments") or {}, step["result"]
        batch = receipt.get("data") or {}
        if (receipt.get("success") is True and not receipt.get("error") and batch.get("status") == "completed"
                and type(batch.get("placed")) is int and batch["placed"] == placed and batch.get("required") == required
                and point(args.get("center")) is not None
                and args.get("block_name") and args.get("size") in (3, 5)
                and all(args.get(key) == details.get(key) for key in ("center", "block_name", "size"))):
            return f"上次确认放到了第 {placed} 块，一共要 {required} 块。"
        break
    return ""


def obstacle_for(name: str, result: dict, *, detour: bool = False) -> Obstacle | None:
    """Only translate known failures. Free-form errors and coordinates stay out of chat."""
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    error = result.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    skill = data.get("skill") if name == "execute_skill" else None
    if data.get("status") in {"pending", "uncertain", "cancelled", "completed"}:
        return None
    details, steps = data.get("data") or {}, data.get("steps") or []
    if skill:
        if (data.get("status") != "failed" or result.get("success") is not False or not isinstance(details, dict)
                or not isinstance(steps, list) or len(steps) > 192 or not all(isinstance(s, dict) for s in steps)
                or not settled_steps(steps)):
            return None
        # A Skill can surface a failed poll as STEP_FAILED. Only the original
        # movement's matched terminal receipt distinguishes it from a read error.
        if (code == "STEP_FAILED" and steps and steps[-1].get("tool") == "get_movement_task"
                and steps[-1]["status"] == "failed"):
            code = "NAVIGATION_FAILED"
    if name == "get_movement_task" and (data.get("movement") or {}).get("status") == "failed":
        code = "NAVIGATION_FAILED"
    stock = _stock(details) if skill in {"gather_resource", "mine_vein"} else ""
    if skill == "mine_vein" and details.get("strategy") == "prospect" and (
            code == "PROSPECT_RETURN_UNCONFIRMED" or
            (details.get("last_entrance") and details.get("returned") is False and details.get("mined"))):
        return Obstacle("还没确认回到矿道入口。",
                        "只读核对当前位置与原入口，别把数量达标当作已返回，不另挖通道。",
                        "你能帮我看看原路怎么回去吗？", stock)
    if code == "TARGET_UNREACHABLE_OR_LOST":
        return Obstacle("接近时没能再次确认目标。", "复查原坐标或原实体编号，不能假定目标消失或替换成另一个。",
                        "你还能看到它在哪儿吗？")
    if code in {"NAVIGATION_FAILED", "TARGET_OCCUPIED"}:
        return Obstacle("目标落脚点被占了。" if code == "TARGET_OCCUPIED" else "去目标那边的路没走通。",
                        "只读检查目标和周围的支撑、净空，允许靠近时找不同方向的站位。别改到达范围冒充到达。",
                        "你能指个好走的入口吗？", stock)
    if code in {"NO_LINE_OF_SIGHT", "PROTECTED_BLOCK"}:
        return Obstacle("站在这里看不到要操作的方块。" if code == "NO_LINE_OF_SIGHT" else "这里有不能自动挖的方块。",
                        "只读检查视线和周围可站的位置，不破坏遮挡物或绕开保护。",
                        "你能指个方便接近它的位置吗？", stock)
    if code in {"TOOL_MISSING", "WRONG_TOOL"}:
        return Obstacle("这次没能用上合适的采集工具。",
                        "查来源的工具要求、背包和耐久。明确授权自备时才按真实配方补齐，否则先问。",
                        "你那边有能采它的工具吗？", stock)
    if code in {"ITEM_UNREACHABLE", "ITEM_STILL_ON_GROUND", "DROP_UNREACHABLE",
                "PICKUP_NOT_CONFIRMED", "LOG_PICKUP_NOT_CONFIRMED", "ITEM_ENTITY_MISSING"}:
        return Obstacle("掉落物还没确认捡进包。",
                        "先核对背包，再看实际掉落实体与站位，不对旧编号反复拾取，也不补挖已挖位置。",
                        "你能帮我看看掉落物还在不在吗？", stock)
    if skill == "chop_tree" and code in {"TREE_NOT_FOUND", "TREE_NO_SAFE_APPROACH"}:
        return Obstacle("这片没找到能安全接近的直树干。",
                        "未指定、未绑定树时才考虑林缘的单干树。分叉或粗树不能当直干，已开砍就核对原树。",
                        "你知道哪边有好接近的直树干吗？", _field_progress(steps, details))
    if skill == "chop_tree" and code in {"JUMP_WINDOW_MISSED", "TREE_CLIMB_LIMIT", "TREE_DESCENT_UNCONFIRMED",
                                        "TREE_SCAFFOLD_CHANGED", "TREE_CHANGED", "TREE_RECOVERY_UNCONFIRMED", "GOAL_NOT_VERIFIED"}:
        cause = "往上搭的时候没跳到位。" if code == "JUMP_WINDOW_MISSED" else "还没确认这棵树砍完收好了。"
        if any(isinstance(c, dict) and c.get("criterion") == "returned_to_ground" and c.get("passed") is False
               for c in (data.get("verification") or {}).get("checks") or []):
            cause = "还没确认安全回到树根处。"
        return Obstacle(cause,
                        "先核对原树、脚下和垫块。不换树，不在空中继续跳搭，不自行拆柱。",
                        "能帮我看看树根和落脚处吗？")
    if code in {"EXPLORATION_LIMIT", "NO_SAFE_WAYPOINT", "TERRAIN_MOVE_FAILED", "TREE_ROUTE_LIMIT"}:
        cause = {"NO_SAFE_WAYPOINT": "没找到安全的下一处落脚点。", "TERRAIN_MOVE_FAILED": "这一步没走稳。"}
        return Obstacle(cause.get(code, "这趟没法再往外探了。"),
                        "别重跑原路线。只在允许探索且未锁定现场时，核实沿岸或山脚的平缓路线和退路。",
                        "你能指个安全的下矿入口吗？" if skill == "mine_vein" else "你能指条好走的路吗？",
                        stock + _field_progress(steps, details))
    if skill == "mine_vein" and code in {"ORE_SEED_NOT_FOUND", "VEIN_INSUFFICIENT", "REGION_DISCOVERY_INCOMPLETE",
                                        "PROSPECT_CHANGED", "REGION_CHANGED", "REGION_BUDGET_INSUFFICIENT"}:
        return Obstacle("这处矿脉还没确认能按要求采完。",
                        "区分范围截断、现场变化和数量不足。固定矿脉不能扩挖或另选，只读复查原范围。",
                        "你能帮我确认一下要采的矿脉范围吗？", stock)
    if skill == "gather_resource" and code in {"CALL_LIMIT", "RESOURCE_NOT_FOUND", "RESOURCE_INSUFFICIENT",
                                                "TARGET_UNREACHABLE_OR_CHANGED"}:
        advice = ("本次已确认还有绕行余量。目标不变时，可用原参数续做一次，沿用总数并避开已排除的站位。"
                  if detour else "按实际来源和掉落核对缺口。没掉落和够不着要分开。别重刷原地或把缺口当新的总数。")
        cause = "这趟采集到上限了。" if code == "CALL_LIMIT" else "这片没能采够目标物品。"
        return Obstacle(cause, advice, "你知道哪里还能找到这种资源吗？", stock + _field_progress(steps, details))
    if skill == "craft_item" and code in {"WORKBENCH_UNREACHABLE_OR_CHANGED", "WORKBENCH_NOT_FOUND"}:
        cause = "还没找到工作台。" if code == "WORKBENCH_NOT_FOUND" else "还没确认能用上原来的工作台。"
        return Obstacle(cause,
                        "查原台和交互站位。已放过就不要重复造台，指定位置不能换。确定缺台才按配方和授权备料。",
                        "你知道从哪边能靠近工作台吗？")
    if skill == "build_house":
        if code == "NO_HOUSE_SITE":
            return Obstacle("这片没找到北边能留出口的合适平地。",
                            "动工前才考虑别处平地。先问再改指定尺寸，不挖平山坡。",
                            "你能指块方便留出口的平地吗？")
        if code == "ITEMS_INSUFFICIENT":
            return Obstacle("盖小屋的材料不够。", "先核对原址和同种材料的缺口。按原授权补料，别重做已放的部分。",
                            "你能补一些同种的方块吗？", _building_progress(steps, details))
        if code in {"SITE_CHANGED", "BUILD_UNCONFIRMED", "CLEAR_UNCONFIRMED", "NOT_AT_SITE", "CALL_LIMIT"}:
            cause = {"SITE_CHANGED": "场地或已建的部分有变化。", "NOT_AT_SITE": "没能站稳在小屋中心。"}
            return Obstacle(cause.get(code, "小屋现场还没核对完。"),
                            "复查原址、已放的部分和出口，不重建、另起一栋或拆除。",
                            "能帮我看看原址现在是什么样吗？", _building_progress(steps, details))
    if skill == "explore_and_find" and code == "TARGET_NOT_FOUND":
        return Obstacle("这次查过的地方没找到目标。", "先看覆盖范围。原地查询不要移动，不推断整个世界都没有。",
                        "你能给我一个更具体的方向吗？")
    return None
