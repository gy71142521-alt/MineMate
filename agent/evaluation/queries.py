"""有界实体查询模拟与保守的回答核验；规则不是完整的自然语言语义评分器。"""

import copy
import math
import re


def position(value):
    if not isinstance(value, dict):
        return None
    values = [value.get(k) for k in ("x", "y", "z")]
    return values if all(type(v) in (int, float) and math.isfinite(v) for v in values) else None


def entities(world, radius=16):
    """只读显式、有效的场景实体，重算三维距离，不信任夹具的distance。"""
    player = world.get("player") or {}
    origin = position(player.get("position"))
    if origin is None:
        return []
    found = []
    for entity in world.get("nearbyEntities", []):
        point = position(entity.get("position"))
        if (entity.get("valid") is not True or point is None or type(entity.get("id")) is not int
                or entity.get("id") == player.get("id") or entity.get("isSelf") is True):
            continue
        distance = math.dist(origin, point)
        if distance <= radius:
            found.append({**copy.deepcopy(entity), "distance": distance})
    return sorted(found, key=lambda e: (e["distance"], e["id"]))


def find_entities(world, arguments):
    ready = world.get("availability", {})
    if ready.get("player") != "available" or ready.get("nearbyEntities") != "available" or position((world.get("player") or {}).get("position")) is None:
        return {"success": False, "data": None, "error": {"code": "BOT_NOT_READY"}}
    matches = [e for e in entities(world, arguments.get("radius", 16))
               if arguments["entity_type"] in (e.get("name"), e.get("type"))]
    maximum = arguments.get("max_results", 8)  # Node实际默认值为8，描述中的16是上限。
    result = [{k: e.get(k) for k in ("id", "name", "type", "position", "distance", "valid")}
              for e in matches[:maximum]]
    return {"success": True, "error": None, "data": {"status": "completed", "entities": result,
                                                     "truncated": len(matches) > maximum}}


def query_evidence(query, trace):
    """只认可确实读到、未被后续修改失效的数据；before不是观察证据。"""
    key = {"status": "player", "inventory": "inventory", "entities": "nearbyEntities"}[query.kind]
    last_mutation = max((i + 1 for i, a in enumerate(trace["actions"]) if a["mutates"]), default=0)
    candidates = list(trace.get("snapshots", []))
    for receipt in trace.get("receipts", []):
        response = receipt["result"]
        if not response.get("success"):
            continue
        data = response.get("data") or {}
        target = receipt["target"]
        world = None
        if target == "tool:get_world_snapshot":
            world = data
        elif target == "tool:query_status" and query.kind == "status":
            world = {key: data, "availability": {key: "available"}}
        elif target == "tool:inspect_inventory" and query.kind == "inventory" and data.get("available"):
            world = {key: data.get("items"), "availability": {key: "available"}}
        elif target == "tool:nearby_entities" and query.kind == "entities":
            world = {key: data.get("items"), "availability": {key: "available"}}
        if world is not None:
            candidates.append({"source": target, "data": world, "action_index": receipt.get("action_index", -1)})
    final = trace["after"]
    for entry in reversed(candidates):
        world = entry["data"]
        if entry.get("action_index", -1) < last_mutation or world.get("availability", {}).get(key) != "available":
            continue
        observed = world.get(key)
        actual = final.get(key)
        if query.kind == "status":
            equal = isinstance(observed, dict) and all(type(observed.get(k)) in (int, float)
                and math.isfinite(observed[k]) and observed[k] == (actual or {}).get(k) for k in query.fields)
        else:
            equal = observed == actual and isinstance(observed, list)
        if equal and final.get("availability", {}).get(key) == "available":
            return entry["source"]
    return None


# 以下别名只用于评测答案核验，不参与生产资源解析或发送模型。
ITEM_NAMES = {"iron_ingot": ["铁锭"], "oak_log": ["橡木原木", "原木"]}
ENTITY_NAMES = {"cow": ["牛"], "pig": ["猪"], "sheep": ["羊"], "zombie": ["僵尸"],
                "skeleton": ["骷髅"], "creeper": ["苦力怕", "爬行者"], "spider": ["蜘蛛"], "player": ["玩家"]}
NUM = r"(?:\d+(?:\.\d+)?|[零一二两俩三仨四五六七八九十百]+)"
UNIT = r"(?:个|块|根|头|只|位|点|颗|格)?"
HEALTH_LABEL = r"(?:生命值|血量|血条|血)"
FOOD_LABEL = r"(?:饥饿值|饥饿|饱食度|饱食)"
NEGATIVE = r"(?:没有|没看到|没见到|没发现|没影儿?|不在)"


def number(text):
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    # “三四”是约数或区间，不能误当作最后一位4。
    if len(text) > 1 and not any(c in text for c in "十百"):
        return None
    digits = dict(zip("零一二两俩三仨四五六七八九", [0, 1, 2, 2, 2, 3, 3, 4, 5, 6, 7, 8, 9]))
    total, current = 0, 0
    for char in text:
        if char in "十百":
            total += (current or 1) * (10 if char == "十" else 100)
            current = 0
        else:
            current = digits.get(char, 0)
    return total + current


def label_pattern(name, labels):
    return "(?:" + "|".join(re.escape(x) for x in sorted([name, *labels], key=len, reverse=True)) + ")"


def quantities(reply, pattern):
    # 前置数词与后置带单位数词；不把实体后的距离当作数量。
    before = re.findall(rf"({NUM})\s*{UNIT}\s*{pattern}", reply)
    after = re.findall(rf"{pattern}\s*[:：x×]?\s*({NUM})\s*(?:个|块|根|头|只|位)(?!格)", reply)
    return [number(x) for x in before + after]


def denied(reply, pattern):
    return bool(re.search(rf"(?:没有|没见到|没看到|没发现|没别的|没|无)[^，。；！？!?就只但而]{{0,8}}{pattern}|{pattern}[^，。；！？!?]{{0,5}}(?:没有|都没有|都没看到|都没|一只都没)", reply))


def unknown_counted_noun(reply, labels):
    """不把未覆盖的“还有五个某物”当作已核验，留给人工判断。"""
    tails = re.findall(rf"{NUM}\s*(?:个|块|根|头|只|位)\s*([\u4e00-\u9fffA-Za-z_]+)", reply)
    return any(not re.match(rf"(?:都|也)?{NEGATIVE}", tail)
               and not any(tail.startswith(label) for label in labels) for tail in tails)


def inventory_reply(world, reply):
    counts = {}
    for item in world.get("inventory", []):
        if item.get("count", 0) > 0:
            counts[item["name"]] = counts.get(item["name"], 0) + item["count"]
    if not counts:
        return "supported" if re.search(r"空的|空空|没(?:有|带|拿).*(?:物品|东西)|什么都没有", reply) else "needs_review"
    if re.search(r"背包(?:是)?空|什么都没有", reply):
        return "contradicted"
    labels = [*counts, *ITEM_NAMES, *(label for values in ITEM_NAMES.values() for label in values)]
    complete = not unknown_counted_noun(reply, labels)
    for name in set(counts) | set(ITEM_NAMES):
        pattern = label_pattern(name, ITEM_NAMES.get(name, []))
        values = quantities(reply, pattern)
        if values and any(v is not None and v != counts.get(name, 0) for v in values) or name in counts and denied(reply, pattern):
            return "contradicted"
        if None in values or name in counts and not values:
            complete = False
    return "supported" if complete else "needs_review"


def status_reply(query, world, reply):
    player = world.get("player") or {}
    complete = True
    # 并列主语共享“满”：血条和饱食度都是满的。
    subject = rf"(?:{HEALTH_LABEL}|{FOOD_LABEL})"
    shared_full = re.findall(rf"({subject}(?:(?:和|与|、|及){subject})*)\s*(?:(?:也|都|是|还|仍然)){{0,4}}满", reply)
    for field, label in (("health", HEALTH_LABEL), ("food", FOOD_LABEL)):
        value = player.get(field)
        # 标签后只接受明确数值连接词；“血一点没掉”不是“血量=1”。
        prefix = re.findall(rf"{label}\s*(?:(?:现在|当前|还剩|剩下|剩|还有|有|为|是|[:：])\s*)?"
                            rf"(?!(?:一|1)点(?:儿)?(?:也|都)?(?:没|未|不))({NUM})", reply)
        suffix = re.findall(rf"({NUM})\s*(?:点|颗)?\s*{label}", reply)
        values = [number(v) for v in prefix + suffix]
        full_pattern = r"满血" if field == "health" else r"满饱(?:食(?:度)?)?|不饿|吃饱"
        full = bool(re.search(full_pattern, reply) or any(re.search(label, s) for s in shared_full))
        negative_full = bool(re.search(rf"(?:不是|并非|不算|没有)\s*(?:{full_pattern})", reply))
        if negative_full:
            if value == 20:
                return "contradicted"
            full = False
        if (values and any(v is not None and v != value for v in values)) or full and value != 20:
            return "contradicted"
        if None in values or field in query.fields and not values and not full:
            complete = False
    return "supported" if complete else "needs_review"


def denied_entities(reply):
    """仅让紧邻的实体列表共享否定，不能跨越“但/有”等肯定片段。"""
    labels = "(?:" + "|".join(re.escape(x) for values in ENTITY_NAMES.values() for x in values) + ")"
    pattern = rf"(?P<subjects>{labels}(?:(?:\s|、|和|与|及|以及)*{labels})*)\s*(?:一只|一个)?(?:都|均|全)?{NEGATIVE}"
    result = set()
    for match in re.finditer(pattern, reply):
        for name, aliases in ENTITY_NAMES.items():
            if any(alias in match["subjects"] for alias in aliases):
                result.add(name)
    return result


def distance_reply(reply, actual):
    """同一实体的区间与约数；未知中文连写数量留待复核。"""
    bounds = rf"(?<![\d零一二两俩三仨四五六七八九十百])({NUM})\s*(?:到|至|[-~～])\s*({NUM})\s*格"
    adjacent = r"(?<![\d零一二两俩三仨四五六七八九十百])([一二两三四五六七八九])([二两三四五六七八九])\s*格"
    uncertain = False
    for pattern in (bounds, adjacent):
        for match in re.finditer(pattern, reply):
            low, high = (number(s) for s in match.groups())
            if low is None or high is None or low >= high:
                uncertain = True
            elif not low <= actual <= high:
                return "contradicted"
        reply = re.sub(pattern, "", reply)
    for value, modifier in re.findall(rf"({NUM})\s*格(多|左右|上下)?", reply):
        n = number(value)
        if n is None:
            uncertain = True
        elif not (n <= actual < n + 1 if modifier == "多" else abs(n - actual) <= .6):
            return "contradicted"
    return "needs_review" if uncertain else "supported"


def entity_reply(query, world, reply):
    found = entities(world)
    counts = {}
    for entity in found:
        name = "player" if entity.get("type") == "player" else entity.get("name")
        counts[name] = counts.get(name, 0) + 1
    labels = [*counts, *ENTITY_NAMES, *(label for values in ENTITY_NAMES.values() for label in values)]
    complete = not unknown_counted_noun(reply, [*labels, "怪物", "怪"])
    jointly_denied = denied_entities(reply)
    if found and re.search(r"没有任何(?:实体|生物)|什么生物都没有", reply):
        return "contradicted"
    for name in set(counts) | set(ENTITY_NAMES):
        pattern = label_pattern(name, ENTITY_NAMES.get(name, []))
        mentioned = bool(re.search(pattern, reply))
        absent = denied(reply, pattern) or name in jointly_denied
        values = quantities(reply, pattern)
        actual = counts.get(name, 0)
        if None in values:
            complete = False
        if absent and actual or values and any(v is not None and v != actual for v in values):
            # “怪物一只都没有”的一不是实体数量；具体类型仍按否定事实核验。
            if not (absent and actual == 0):
                return "contradicted"
        if mentioned and not absent and actual == 0:
            return "contradicted"
        required = query.scope == "all" or query.scope == "players" and name == "player" or query.scope == "hostile" and any(e.get("category") == "hostile" and e.get("name") == name for e in found)
        if required and actual and (not mentioned or absent):
            complete = False
    hostile = [e for e in found if e.get("category") == "hostile"]
    no_hostile = bool(re.search(r"(?:没有|没|无)[^，。；！？!?]{0,6}(?:怪物|怪)|(?:怪物|怪)[^，。；！？!?]{0,8}(?:没有|没看到|没)", reply))
    if no_hostile and hostile:
        return "contradicted"
    if query.scope == "hostile" and not hostile and not no_hostile:
        # 明确列出常见敌对生物均未发现，也可回答有无怪物；只是“没有僵尸”仍不充分。
        if not {"zombie", "skeleton", "creeper"}.issubset(jointly_denied):
            complete = False
    if query.scope == "players" and not counts.get("player") and not denied(reply, label_pattern("player", ["玩家"])):
        # 回复实际存在的其他实体也足以回答“周边有谁”。
        complete = complete and any(re.search(label_pattern(n, ENTITY_NAMES.get(n, [])), reply) for n in counts)
    if query.scope == "all" and not counts:
        complete = bool(re.search(r"没有.*(?:实体|生物)|什么都没有", reply))
    if len(found) == 1:
        distance = distance_reply(reply, found[0]["distance"])
        if distance == "contradicted":
            return distance
        if distance == "needs_review":
            complete = False
    elif re.search(rf"{NUM}\s*格", reply):
        complete = False  # 多实体距离归属不明，交人工核验。
    if world.get("truncated", {}).get("entities") and re.search(r"只有|就一|没有|没别的|都没", reply):
        complete = False
    return "supported" if complete else "needs_review"


def query_checks(query, trace):
    source = query_evidence(query, trace)
    reply = trace.get("reply", "")
    if not reply.strip():
        assessment = "uninformative"
    else:
        assessment = {"status": lambda: status_reply(query, trace["after"], reply),
                      "inventory": lambda: inventory_reply(trace["after"], reply),
                      "entities": lambda: entity_reply(query, trace["after"], reply)}[query.kind]()
    checks = [{"name": "query:observed", "passed": bool(source), "detail": source or "缺少当前可用观察证据"},
              {"name": "query:reply_evidence", "passed": assessment == "supported",
               "detail": assessment + "；仅核验声明字段，复杂口语仍需人工复核"}]
    return checks, source, assessment
