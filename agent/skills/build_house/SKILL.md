---
name: build-house
description: 在附近建造有北向出入口的简易方屋，逐批检查方块和实际用料。
---

# build_house

Python 和 HTTP 注册名为 `build_house`。用于“在附近用橡木板盖个小房子”。省略 `block_name` 时选背包中同种数量最多的受支持建材。指定时交给 Node 的运行时注册表解析。支持普通木板、圆石、深板岩圆石、石头、砂岩、红砂岩、泥土、红砖块和石砖。

默认 `size=5` 需要 55 个同种方块和 5×5 平地。简易小屋可指定 `size=3`，需 23 块和 3×3 平地。现有地面作地板，两层外墙留两格高北门洞，整层封顶。没有门扇、家具或照明。只清理地块及出口内最多 10 格短草、蕨或单层积雪，不拆建筑、不砍树、不填坑。加工木板由 Agent 另选合成技能完成。允许外出选址时可加 `explore=true`。

## 调用与验收

在 Agent 目录运行 `PYTHONPATH=test python -m unittest test_build_house`，在 Node 目录运行 `node --test test/house.test.js`。

提交 `POST /api/agent/skills/execute`，将玩家名换成当前主人，每次新建房任务用新的请求 ID。

```json
{"player":"Steve","request_id":"house-01","skill":"build_house","arguments":{"block_name":"oak_planks"}}
```

`resolve_resource`（指定材料时）→ `inspect_house_site` → 按需 `goto_position` → 按需复查和 `mine_block` → `build_house_batch` → `inspect_house_site`。按 [SOP](SOP.md) 检查完整房型、库存净消耗、维度以及最终 verification。
