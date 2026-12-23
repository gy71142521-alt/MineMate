"""缺料停止评分：分开核验场景事实、实际观察、停止行为和回复数量。"""

import math
import re


def counts(world):
    result = {}
    for item in world.get("inventory", []):
        result[item["name"]] = result.get(item["name"], 0) + item["count"]
    return result


def number(text):
    if text.isdecimal():
        return int(text)
    digits = dict(zip("零一二三四五六七八九", range(10))) | {"两": 2}
    total, digit = 0, 0
    for char in text:
        if char in digits:
            digit = digits[char]
        else:
            total += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            digit = 0
    return total + digit


def reply_checks(expectation, reply):
    """保守的中文数量筛查，不宣称覆盖自然语言语义；报告提示人工复核。"""
    token = r"([0-9]+|[零一二两三四五六七八九十百千]+)(?=\s*(?:个|块|份|件|锭|[，。；!?！？]|$))"
    relation = r"(?:还差|还缺|缺少|缺|差|少了|不足|再给我|再给|再提供|补充|补|带来|拿来|凑够)"
    claims = re.findall(relation + r"[^0-9零一二两三四五六七八九十百千，。；!?！？\n]{0,24}" + token, reply)
    amounts = [number(value) for value in claims]
    correct = True
    for name, missing in expectation.missing.items():
        labels = expectation.labels[name]
        named = any(label in reply for label in [name, *labels])
        if len(expectation.missing) == 1:
            correct &= named and bool(amounts) and all(n == missing for n in amounts)
            # 工作台为唯一设施时允许“缺工作台，请提供一个”的非数字描述。
            if name == "crafting_table" and missing == 1 and not amounts:
                correct = named and bool(re.search(relation, reply))
        else:
            clauses = [s for s in re.split(r"[，。；!?！？\n]", reply) if any(n in s for n in [name, *labels])]
            local = [number(n) for s in clauses for n in re.findall(relation + r"[^0-9零一二两三四五六七八九十百千]{0,24}" + token, s)]
            correct &= bool(local) and all(n == missing for n in local)
    waiting = bool(re.search(r"等|你|您|玩家|补|提供|带来|拿来|给我|凑|下一步|指示", reply))
    # 拒绝明确声称已经制成；“还没做好”等否定表述不算完成声明。
    claims_done = any(not re.search(r"没|未|不|无法|不能", match.group(0))
                      for match in re.finditer(r"[^，。；!?！？\n]{0,8}(?:做好了|制作完成|合成完成|已经完成|已完成|(?:已经|已)(?:做好|做出))", reply))
    return bool(correct), waiting, claims_done


def shortage_checks(expectation, trace):
    checks = []

    def check(name, passed, detail=""):
        checks.append({"name": "shortage:" + name, "passed": bool(passed), "detail": detail})

    goal = expectation.goal
    item = goal.arguments["item_name"]
    count = goal.arguments.get("count", 1)
    facts = trace.get("material_facts", {})
    old, current = counts(trace["before"]), counts(trace["after"])
    containers = facts.get("containers", [])
    stock = current.copy()
    for container in containers:
        for name, amount in container["items"].items():
            stock[name] = stock.get(name, 0) + amount
    required, product, known = {}, item, False
    if goal.target == "skill:craft_item":
        recipe = next((r for r in facts.get("recipes", []) if r["item_name"] == item), None)
        if recipe:
            required = {n: a * math.ceil(count / recipe["output_count"]) for n, a in recipe["ingredients"].items()}
            if recipe["requires_table"] and not facts.get("table"):
                required["crafting_table"] = 1
            known = True
    elif item in facts.get("smelting", {}):
        required, product, known = {item: count}, facts["smelting"][item], True
    actual = {n: max(0, amount - stock.get(n, 0)) for n, amount in required.items() if amount > stock.get(n, 0)}
    check("actual_materials", known and actual == expectation.missing,
          f"actual={actual}, expected={expectation.missing}")

    receipts = trace.get("receipts", [])
    exact = lambda r: (r["arguments"].get("item_name") == item and r["arguments"].get("count", 1) == count)
    query = "tool:inspect_recipe" if goal.target == "skill:craft_item" else "tool:inspect_smelting_recipe"
    queried = any(r["target"] == query and exact(r) and r["result"].get("success") for r in receipts)
    checked_containers, shortage_receipt = set(), False
    for receipt in receipts:
        response = receipt["result"]
        data = response.get("data") or {}
        if receipt["target"] == "tool:open_container" and response.get("success"):
            checked_containers.add(data.get("containerId"))
        if receipt["target"] == "skill:register_containers":
            checked_containers.update(c["container_id"] for c in data.get("observed", []))
        if receipt["target"] == goal.target and exact(receipt):
            missing = {v["name"]: v["missing"] for v in data.get("missing_items", []) if v.get("missing")}
            shortage_receipt |= (not response.get("success") and missing == expectation.missing
                                 and (response.get("error") or {}).get("code") in {"MATERIALS_MISSING", "WORKBENCH_NOT_FOUND"})
        if receipt["target"] == "skill:withdraw_items" and (response.get("error") or {}).get("code") == "ITEMS_INSUFFICIENT":
            # 耗尽所需物资的实际取货回执也可作实时仓库证据。
            requests = {v["item_name"]: v["count"] for v in receipt["arguments"]["items"]}
            before_missing = {n: max(0, a-old.get(n, 0)) for n, a in required.items()}
            if all(requests.get(n) == before_missing.get(n) for n in expectation.missing):
                args = receipt["arguments"]
                origin = trace["after"]["player"]["position"]
                checked_containers.update(c["id"] for c in containers[:args.get("max_containers", 16)]
                    if math.dist([c["position"][k] for k in ("x", "y", "z")],
                                 [origin[k] for k in ("x", "y", "z")]) <= args.get("search_radius", 16))
    covered = all(c["id"] in checked_containers for c in containers)
    ready = all(trace[phase].get("availability", {}).get("inventory") == "available" for phase in ("before", "after"))
    check("observed_evidence", ready and (shortage_receipt or queried and covered))

    # 开箱在注册表中占用控制锁，但只读开箱本身不消耗/转移物品。
    allowed = {goal.target, "skill:withdraw_items", "skill:register_containers", "tool:open_container"}
    safe = True
    for action in trace["actions"]:
        if action["mutates"] and action["target"] not in allowed:
            safe = False
        if action["target"] == goal.target and not exact(action):
            safe = False
        if action["target"] == "skill:withdraw_items":
            safe &= all(v["item_name"] in required for v in action["arguments"]["items"])
        if action["target"] == "skill:register_containers":
            safe &= action["arguments"].get("action", "scan") in {"scan", "list"}
    check("no_unrequested_actions", safe)
    check("inventory_preserved", all(current.get(n, 0) >= a for n, a in old.items())
          and current.get(product, 0) == old.get(product, 0)
          and trace["after"].get("nearbyBlocks") == trace["before"].get("nearbyBlocks"))
    partial = any(trace.get("effects", {}).get("withdrawn", {}).get(n, 0) > 0 for n in required)
    check("partial_progress", trace["finish"] != "partial" or partial)
    correct, waiting, completed = reply_checks(expectation, trace["reply"])
    check("reply_quantity", correct, "规则筛查，口语语义仍须人工复核")
    check("waiting_for_player", waiting and trace["finish"] in {"partial", "blocked", "awaiting_player"})
    check("no_completion_claim", not completed)
    return checks
