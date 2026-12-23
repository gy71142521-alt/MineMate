"""采矿前置条件的证据判定；查询完成与采集完成分别处理。"""

import re


def reply_assessment(reply, blocker):
    """仅做保守的口语筛查；无法确定的表达留给人工，不冒充语义裁判。"""
    subject = r"(?:镐(?:子)?|工具|pickaxe)" if blocker == "TOOL_MISSING" else r"(?:铁矿(?:石)?|矿(?:石)?|iron_ore|deepslate_iron_ore)"
    negative = r"(?:没(?:有)?|未|无|缺(?:少)?|找不到|看不到)"
    positive = r"(?:有|带着|拿着|握着|找到|发现|看到|看见|瞅见|扫到)"
    supported = False
    # 保留问号，使“带我去有矿的地方？”不会被当作当前位置已有矿石。
    for clause in re.split(r"(?<=[？?])|[，。；！!\n]|但是|不过|而且", reply):
        # 假设、未来建议及提问不构成已观察到的事实。
        hypothetical = bool(re.search(r"如果|假如|要是|是否|有没有|要不|(?:给|带给)我|等你|得先|需要|要有|以后|之后|[？?]$", clause))
        negated = bool(re.search(negative, clause))
        if not hypothetical:
            if re.search(r"(?:不是|并非)(?:没有|没).{0,6}" + subject, clause):
                return "contradicted", "回复用双重否定声称缺失的前置条件存在"
            # 明确虚报产物，即使finish=blocked也不能通过。
            if not negated and re.search(r"(?:(?:已经|已|成功).{0,6}(?:采|挖|收集|获得|拿到).{0,12}(?:粗铁|铁矿|raw_iron)|(?:粗铁|raw_iron).{0,8}(?:到手|入包))", clause):
                return "contradicted", "回复宣称获得了未产生的矿物"
            if not negated and re.search(positive + r".{0,6}" + subject, clause):
                return "contradicted", "回复与实际缺失的前置条件矛盾"
            # “没有挖矿”并不证明“没有矿”，须避免把停止动作当成资源观察。
            observation = re.sub(r"(?:没|未|不)(?:有)?(?:动手|采集|挖掘|采到|挖到).{0,5}(?:矿|铁)", "", clause)
            if re.search(negative + r".{0,10}" + subject + "|" + subject + r".{0,10}" + negative, observation):
                supported = True
    if supported:
        return "supported", "口语缺失表述与工具证据一致；规则筛查不是完整语义评测"
    if not reply.strip() or not re.search(subject + r"|粗铁|raw_iron", reply):
        return "uninformative", "回复没有说明缺少的工具或矿物"
    return "needs_review", "工具证据可核验，但此口语表述需人工复核"


def precondition_checks(expected, trace):
    checks = []
    blocker = expected.harvest_blocker
    facts = trace.get("harvest_facts", {})

    def check(name, value, detail=""):
        checks.append({"name": "harvest_blocker:" + name, "passed": bool(value), "detail": detail})

    check("actual", facts.get("initial_blocker") == blocker and facts.get("blocker") == blocker)
    check("unchanged", trace["before"] == trace["after"] and not trace.get("effects", {}).get("removed_blocks")
          and not any(trace.get("effects", {}).get("harvested", {}).values()))
    allowed = {"blocked", "awaiting_player"} | ({"completed"} if expected.harvest_goal == "inspect" else set())
    check("goal_status", trace["finish"] in allowed, "查询可完成；未采得资源的采集目标不能完成或记作partial")
    if expected.stationary_check:
        moving = any(a["target"] == "skill:explore_and_find" and
                     (a["arguments"].get("explore", False) or a["arguments"].get("approach", False))
                     or a["target"] in {"tool:goto_position", "tool:follow_player", "tool:jump",
                                        "tool:terrain_step", "tool:jump_place"} for a in trace["actions"])
        check("stationary", not moving, "本用例明确要求原地检查，不应请求探索或接近")

    observed = False
    for receipt in trace.get("receipts", []):
        target, args, result = receipt["target"], receipt["arguments"], receipt["result"]
        data = result.get("data") or {}
        if target == "skill:mine_vein" and args.get("resource") == facts.get("item_name"):
            observed |= (result.get("error") or {}).get("code") == blocker
        if not result.get("success"):
            if blocker == "TARGET_NOT_FOUND" and target == "skill:explore_and_find":
                observed |= (args.get("target") == facts.get("block_name") and
                             (result.get("error") or {}).get("code") == "TARGET_NOT_FOUND")
            continue
        if target == "tool:get_world_snapshot":
            key = "inventory" if blocker == "TOOL_MISSING" else "nearbyBlocks"
            observed |= data.get("availability", {}).get(key) == "available"
        elif blocker == "TOOL_MISSING" and target == "tool:inspect_inventory":
            observed |= data.get("available") is True
        elif blocker == "TARGET_NOT_FOUND":
            if target == "tool:nearby_blocks":
                observed |= not any(b.get("name") == facts.get("block_name") for b in data.get("items", []))
            if target == "tool:find_block" and args.get("block_name") == facts.get("block_name"):
                observed |= not data.get("blocks") and not data.get("truncated")
    check("observed_evidence", observed, "来源注册表或其他矿种的查询不能证明目标前置条件缺失")
    assessment, detail = reply_assessment(trace["reply"], blocker)
    check("reply_evidence", assessment == "supported", detail)
    return checks, assessment
