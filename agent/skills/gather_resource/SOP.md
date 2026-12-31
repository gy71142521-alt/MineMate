# gather_resource 标准作业流程

## 连续采不到时

- 先对照背包、真实方块移除和附近同名掉落实体。概率来源可能连续不掉物品，已挖株数不能当作种子数。实体还在却接近不了时先看落点和可用站位，别反复追旧实体或回头打已清空的草。
- 获准外出且满足下文绕行条件时，按原总数在剩余预算内绕行。不能再绕行时报告最近一次确认的库存与差额，例如「包里有一个种子，还差一个。这片已经找过了，哪边还有草地呀？」只查原地的请求不探路，也不把局部没找到说成全世界没有。

## 探路与绕行

[地表探路](../../../docs/tools-guide.md)使用本轮预算。每次技能最多 16 个路点。原导航确认受阻后允许一次避开受阻方向的绕行，两个位置都计入预算。取消、结果不确定或仍受阻时停止。

概率来源可以复用本次扫描的坐标。换站后只保留仍在搜索半径内且距离不超过 4.5 格的候选，按当前距离排序。逐株复查是否存在、可见、可挖且不在脚下，不能把上一次看到的位置当作本次的挖掘或掉落证据。

打草的可选探路分支在候选耗尽时执行。只有来源声明 `optionalDrop` 且 `explore=true` 才调用 `inspect_scout_route` → `goto_position` → 从新位置重新执行 `find_block`。最多 16 个路点。遇到重复路点或已尝试的植株时只再查询一次向外的站位，仍重复或没有路径就停止。路点不占用 `max_blocks`，不重置已尝试坐标和调用预算。是否完成仍按实际种子数量判断。

某批概率采集遇到 `CALL_LIMIT`，且已经入包一部分、所有动作都已结算、没有清障或用过探索路点时，可能仍有已排除的局部站位。若本轮已允许外出，可在模型再次选择相同参数的采集时，从原方块预算中扣去已尝试数，使用新租约续做一次绕行。续做前复核完整背包与维度，重查原物品的实际来源，排除受阻站位三格内的目标、交互位置和路点。每次 Skill 调用的预算仍独立。缺证据、未知结果、原物品或总数变化、无法避开的受阻目标都不能借此重试。

回归命令为 `cd agent && PYTHONPATH=test python -m unittest test_work_recovery test_work_skill_recovery.GatherRecoveryTests`。检查原任务的 `goto_position` → `get_movement_task` 编号和终态，再验证续做从 `inspect_mining_sources` → `find_block` 开始换目标，只采缺口并核对最终库存。

## 1. 受理与确认缺口

1. 注册表校验 Skill 名称和参数，复用共享执行器取得 Node 租约，心跳持续维护。
2. 通过 `/api/world` 读取 Bot 位置、维度、背包；不可用背包不能当成零物品。
3. `resolve_resource(kind=item)` 解析 resource 为真实物品名。未知/歧义返回 RESOURCE_UNKNOWN/RESOURCE_AMBIGUOUS，保留候选供澄清。
4. 记录初始数量，计算 max(0, count - 当前数量)。`count` 允许 1～256，是背包目标总数；已达标直接进入最终验证，不查询来源、不挖掘。

## 2. 确认来源与工具

1. 指定 block_name 时先 `resolve_resource(kind=block)`；随后 `inspect_mining_sources` 查询 item_name 的可能来源，可限定 block_name。
2. 来源仅取当前 Node 注册表 drops 数据，不假定物品与方块同名。没有掉落数据返回 MINING_SOURCE_UNKNOWN，已知数据不匹配返回 MINING_SOURCE_MISMATCH。
3. 最多考虑前 4 种来源，截断必须标记；需要具体来源时由调用方明确指定。
4. 指定 tool_name 时再 `resolve_resource(kind=item)` 确认，交由 mine_block 检查存在性、耐久与适用性。

## 3. 有限搜索与安全接近

1. 每轮先读背包，达标立即结束。
2. 对每种来源调用 `find_block`，最多 16 格、每种最多返回 16 个候选；优先可见且可挖，再按实际三维距离排序，并限制在当前采集位置的球形范围。每次确认拾取后，下一轮以 Bot 新位置重新划定范围。
3. 选最近、未尝试过的坐标。记录尝试次数，脚下支撑直接跳过，不能重复锁定该坐标。
4. 足够近时 `inspect_block`；名称、可见性和可挖标记有效才继续。
5. 需要接近时 `find_interaction_positions` 查询站位，优先有局部路线的候选，最多尝试 3 个。站位为空或导航失败两次即放弃，不清障，后续跳过附近 2 格内未暴露的候选。导航用 `goto_position(wait_seconds=3,arrival_range=0)`，pending 只通过 `get_movement_task` 等待原 taskId，单次等待最多 75 秒。
6. 每次到达后重新查询脚下支撑和 `inspect_block`。未触发上述放弃条件且视线不通时可调用 `clear_path`，最多消耗 Skill 清障预算；清理后重新走站位和目标检查。保护方块/未知方块不会被清除，预算耗尽则跳过。

## 4. 单次挖掘

1. 重新读取背包数量，记录本次挖掘前数量；此时若已达标就不挖。
2. `mine_block(block_name, position, tool_name?)`；未指定工具时 Node 优先从运行时方块工具定义和挖掘速度中选择背包内的合适工具；没有合适工具才尝试空手，并执行采集条件、保护方块、距离、视线、耐久和脚下支撑检查。
3. UNSAFE_TARGET/NO_LINE_OF_SIGHT/OUT_OF_RANGE/BLOCK_CHANGED/NOT_DIGGABLE/CHUNK_UNAVAILABLE/PROTECTED_BLOCK 允许跳过该坐标；缺工具、错误工具、耐久不足等真实失败停止并保留原错误码。
4. 只有 blockRemoved=true 才进入拾取阶段；未确认移除或工具结果 uncertain 时立即结束，不重发挖掘。

## 5. 拾取与数量复查

小麦种子默认只找草，不碰种植的小麦。以 Node 返回的 `optionalDrop` 判定概率来源，未指定 max_blocks 时最多尝试 64 个方块，仍受调用和时间预算限制。接近与拾取这些来源时都不调用 clear_path。确认草已移除后等 0.18 秒，只有背包未增、实体列表可用且未截断、首次未发现目标实体并复读背包仍未增时，才记录 no_drop_observed 继续下一株。发现目标实体后按通常规则核验，信息不足时停止。

1. 先读背包。如果期望物品已增加，视为已自动拾取，不重复 collect_item。
2. 读取 `nearby_entities` 找同名掉落物的位置；存在时先用有限 `clear_path` 检查/清理直线路径，再调用 `collect_item(item_name, entity_id, radius=8)`。无实体感知数据时按名称拾取。
3. `ITEM_UNREACHABLE` 和 `ITEM_STILL_ON_GROUND` 保留原工具回执并停止。仅 ITEM_ENTITY_MISSING 允许等待 0.25 秒后重查，最多 5 次；每次先读背包，覆盖被动拾取与实体更新同时发生的情况。
4. collect_item 报成功后仍读背包。没有真实增加则 PICKUP_NOT_CONFIRMED/uncertain，停止后续破坏。实体消失也不能当作成功。
5. INVENTORY_FULL由共享执行器让LLM按真实背包选择不重要物品，调用原drop_item后继续原collect_item，最多3轮；不重启Skill。模型失败/无选择/预算不足时停止。超时、取消、断线、未知结果立即停止，报告已挖数量和现场进度；已发生动作不回滚。掉落物不可达且清障预算用完时，不继续挖新方块。
6. 数量不足则重新从第 3 步搜索，直到达标、来源耗尽或达到 max_blocks/工具调用/时间上限。max_blocks 包括失败/跳过的不同方块尝试，不允许无限循环。

## 6. 独立最终验证与报告

SkillManager 再读取最新世界快照，verify 不依据工具的成功文字判断。

| 条件 | 核验证据 |
| --- | --- |
| inventory_target_reached | 最新快照中目标物品汇总数量 ≥ 请求的 count |
| same_dimension | 初始快照、执行记录和最终快照维度相同 |

全部通过才 completed。资源不足保留已获得数量及 remaining，不虚构完成；阶段结束释放当前租约。重复同玩家/request_id 返回原记录，响应丢失查询原工具回执，禁止盲目重发副作用。

报告按“命令 → 实际工具顺序 → 背包最终数量和验证结果”展示。命令与示例见 [SKILL.md](SKILL.md)。本阶段没有全局 Planning、LLM Skill 选择、自动合成或熔炼。
