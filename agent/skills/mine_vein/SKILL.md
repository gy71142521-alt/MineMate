---
name: mine-vein
description: 先识别已加载矿脉区域，清障准确进入盒内坐标，再区域挖掘与拾取，核验实际库存、区域和自身垫块回收。
---

# mine_vein

雪地探采会保留入口脚边的单层积雪。覆盖待挖岩土的薄雪需占清障预算，明确指定工具时不选择需要额外空手清雪的路线。

自主探采示例为 `{"strategy":"prospect","resource":"raw_iron","count":2}`。先备好合适的镐。不得同时指定种子、入口或整脉开采。通过已加载方块数据寻找短阶梯，能读取被遮挡的矿物，不能称作肉眼发现。最多更换 16 个探索路点，不保证能在所有地形找到矿脉。完成时要求每块目标复查为空、入包数量足够、仍在同一维度且已走回最后的入口。未发生开采且库存已足时原地结束。

探采授权清障时可清理挡住下行入口的干燥天然叶。若被低树冠困住，可一次清理最多三片挡住出口的干燥天然叶后重新勘察。每片均消耗清障预算，回程不会清障。

API/Python名称仍为 `mine_vein`。LLM只选择Skill与参数，内部确定性执行，不逐块调用LLM。
`metadata.py`定义参数，`region.py`实现默认区域流程，`skill.py`保留旧六邻接流程及统一入口，`SOP.md`记录顺序。

| 参数 | 合同 |
| --- | --- |
| resource | 必填，目标背包物品，运行时解析名称和真实掉落来源 |
| mode | 默认quantity；whole_vein表示清空本次完整识别的同类矿石区域并拾取 |
| count | quantity必填，1～256，背包总数，包含已有库存；whole_vein省略 |
| strategy | 默认 region。adjacent 保留旧六邻接方式。自主定量找浅矿和圆石用 prospect，后两种只支持 quantity |
| seed_position | 可选{x,y,z}整数种子；region允许遮挡或埋藏，adjacent保留旧暴露/可见要求 |
| entry_position | region可选，盒内准确脚部坐标；默认Bot脚部方块坐标逐轴夹到包围盒内，得到最近一格；先进入后开挖 |
| block_name / tool_name | 可选，限定来源或指定背包工具；Node负责可采集性及装备 |
| search_radius / vein_radius | 区域和邻接默认 16/8，初始搜索最多 16 格，区域识别各轴最多 8 格。prospect 省略搜索半径时按石头 16 格、矿石 40 格逐次勘察，指定后按指定半径 |
| max_volume | 默认64、最多128格；识别触及边界返回失败，不能视作完整矿脉 |
| max_blocks | 默认16、最多32块目标矿石；不含岩石清障 |
| allow_clearing / max_clear_blocks | 默认true/64；每次Skill清障总预算0～64，含区域填充、进出通道和拾取路线 |
| batch_size / max_batches | 默认4/32；每批1～8块（含通道），最多64批 |
| max_route_steps | 默认64、最多128；区域移动与拾取诊断共用上限 |
| max_scaffolds / scaffold_block | 默认8/cobblestone，最多16次新增；需要自备完整实体垫块，0禁止搭块 |
| place_delay_ms | 默认300，范围300～500；仍须实际高度、方块和落地核验 |

## 命令 → 工具 → 验证

重启Node/Python，准备可用镐和圆石，在已加载矿区准备一小片铁矿，可完全埋在允许挖掘的石头中。

数量目标：“采集这片铁矿，让背包有3个粗铁”。根目录测试：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-mine-vein.ps1 -Player Steve -Resource raw_iron -Count 3
```

整脉目标：“把这片铁矿挖完并捡起来”：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-mine-vein.ps1 -Player Steve -Resource raw_iron -Mode whole_vein
```

明确种子，加 `-SeedX 10 -SeedY 64 -SeedZ 8`；指定盒内脚部入口，加 `-EntryX 10 -EntryY 64 -EntryZ 8`。入口必须落在识别出的bounds内，与种子坐标含义不同。旧方式加 `-Strategy adjacent`。

工具顺序：`resolve_resource` → `inspect_mining_sources` → `find_block`找已加载种子
→ `inspect_excavation_region`识别区域 → `excavate_region_batch(phase=enter,entry_position=...)`按直角路径清障准确进入
→ 独立快照确认脚部坐标、水平误差≤0.2与高度误差<0.15 → `excavate_region_batch(phase=excavate)`盒内分批挖掘
→ whole_vein先清空再统一`nearby_entities`/局部通道/`collect_item`；quantity进入和每批挖后检查拾取，以真实库存判断达标
→ 回收本任务记录的垫块（脚下用`terrain_step(down)`，其它用原导航和`mine_block`）
→ `inspect_excavation_region(bounds)`独立复查 → 最终世界快照核验。

数量模式库存达标即停，不声称挖完整脉。整脉模式必须区域为空、已挖矿石有对应库存净增、范围内无待收目标掉落。
二者都核验同维度、已挖位置实际为空和自身垫块已移除。回收只保证垫块从世界移除，不保证垫块物品全部入包。

## 边界

- 区域读取已加载的埋藏方块，不等同于视觉；外壳扩张可能合入对角/邻近同类矿石。本次只处理选中种子的同类方块，不全局探索。
- 会清理区域内岩石和有限接近通道，岩石不回填；不会把到Bot的整个大包围盒无条件清空，也不打开全局canDig。
- 保护规则沿用原工具：不挖设施、木板、液体及未知材质。天然石头无法与人工石头区分，请在授权矿区测试。
- 垫块记录来自实际placedBlocks；改变材质、没有安全落脚点或不可达时保留位置并失败，不能承诺取消后强行清理。
- whole_vein结束开挖后统一拾取，耗时较长时掉落仍可能消失，未入包会如实失败；quantity保留分段拾取。实体消失不代表成功。只收区域附近同名物品，以每矿至少一个目标物品作保守下限，特殊数据包掉落可能拒绝完成。
- 单批工具20秒，较慢工具请用 `-BatchSize 1`；总时间、步骤、192次脚本调用预算仍有限。自然语言一次Skill只计整轮TASK_MAX_TOOL_CALLS的1次，内部独立使用SKILL_MAX_TOOL_CALLS（默认192），仍受TASK_TIMEOUT约束。
- 超时/取消/断线不回滚已挖方块；不确定后不发后续副作用。失败记录包含已挖数量、区域和未回收垫块。不会自动转挖另一脉。

先验收裸露矿、混合石头区域、高处矿与垫块回收、拾取障碍、无镐、预算不足和执行中停止，再回归聊天/跟随/合成/投炉。自动化与回环HTTP不等同真实Minecraft测试。

自然语言Runtime的区域续做：开挖前额外固定读取一次原包围盒的全部剩余方块，结合真实 `dugBlocks/placedBlocks` 保存预期现场。确定失败且证据完整、无未回收垫块时，“继续”沿用原种子、原包围盒、初始库存、已挖列表及剩余预算；租约内复查全部剩余坐标/名称后才继续，不再搜索/扩张矿脉。quantity仍使用原count总数；whole_vein仍需原整脉清空及累计掉落入包。未知/取消/超时、垫块遗留、现场或背包变化、证据超限要求核对；旧adjacent前沿不自动恢复。独立HTTP/脚本仍为新任务，详见 `docs/task-runtime.md`。
