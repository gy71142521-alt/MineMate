---
name: build-house
description: 在附近建造有北向出入口的简易方屋，逐批检查方块和实际用料。
---

# build_house

Python 和 HTTP 注册名为 `build_house`。用于“在附近用橡木板盖个小房子”。省略 `block_name` 时选背包中同种数量最多的受支持建材。指定时交给 Node 的运行时注册表解析。支持普通木板、圆石、深板岩圆石、石头、泥土、红砖块和石砖。

需要 55 个同种方块、已加载的 5×5 平地及北侧出口。现有地面作地板，两层外墙留两格高门洞，上方整层封顶。没有门扇、家具或照明。只清理已选地块及出口内最多 10 株短草，不拆建筑、不砍树、不填坑。加工木板等前置工作由 Agent 另选合成技能完成。

## 调用与验收

在 Agent 目录运行 `PYTHONPATH=test python -m unittest test_build_house`，在 Node 目录运行 `node --test test/house.test.js`。

提交 `POST /api/agent/skills/execute`，将玩家名换成当前主人，每次新建房任务用新的请求 ID。

```json
{"player":"Steve","request_id":"house-01","skill":"build_house","arguments":{"block_name":"oak_planks"}}
```

`resolve_resource`（指定材料时）→ `inspect_house_site` → 按需 `goto_position` → 按需复查和 `mine_block` → `build_house_batch` → `inspect_house_site`。按 [SOP](SOP.md) 检查完整房型、库存净消耗、维度以及最终 verification。
