# Task 006.5：Skill 系统

> 本文记录当时的阶段成果。最新能力、测试结果和待验收场景见[可靠性修复与验收](../reliability.md)。

## 阶段 A 交付范围

阶段 A 建立了 Skill 接口、独立注册表、严格参数校验、执行适配、后台 API 和最终目标核验；当时生产注册表为空。当前已实现阶段 B 搜索、C 采集、D 合成和 E 熔炼，生产目录注册了 `explore_and_find`、`gather_resource`、`craft_item`、`smelt_item`，详见后文。LLM Skill 选择、Minecraft 进度回复留待阶段 F。Task 006 的自然语言 Tool Calling、本地聊天指令和显式后台任务接口继续使用原行为。

没有新增依赖，没有修改 `.env`、密钥或认证缓存。Python 仍只通过 Node 工具执行游戏操作。

## 目录与职责

```text
agent/
  skills/
    __init__.py       # 公共导出
    base.py           # Skill 契约及执行/验收钩子
    models.py         # 参数、请求、检查证据、结果模型
    registry.py       # 独立注册与 Schema 生成
    runtime.py        # SkillManager 与受限 Tool 适配器
    catalog.py        # 生产 Skill 集中注册
    explore_and_find/ # 每个业务 Skill 独立目录
      __init__.py    # 保持旧公开导入路径
      metadata.py    # 运行时元数据和参数模型
      skill.py       # 阶段 B：有界搜索与接近
      SKILL.md       # 技能说明、输入与命令示例
      SOP.md         # 工具顺序、分支与验收
    gather_resource/ # 阶段 C：采集与拾取核验，同样一技能一目录
      __init__.py
      metadata.py
      skill.py
      SKILL.md
      SOP.md
    craft_item/      # 阶段 D：配方/材料/工作台检查、合成与产物核验
      __init__.py
      metadata.py
      skill.py
      SKILL.md
      SOP.md
    smelt_item/      # 阶段 E：选炉/原料与燃料投放/实际转移核验后结束
      __init__.py
      metadata.py
      skill.py
      SKILL.md
      SOP.md
  app/
    execution/
      models.py      # 共用 ExecutionRequest，保留原 TaskRequest
      manager.py     # 共用执行槽及 ExecutionContext
    main.py          # API 装配
  test/
    test_skills.py   # 测试专用 Skill、Mock HTTP 与真实 Node HTTP 集成
    test_explore_and_find.py # 搜索 Skill 的单元及 HTTP 集成测试
    test_gather_resource.py # 采集 Skill 的单元及真实 Node HTTP 测试
    test_craft_item.py # 合成 Skill 的单元、Mock 与真实 Node HTTP 测试
    test_smelt_item.py # 熔炼 Skill 与真实 Node HTTP/官方熔炉插件集成
scripts/
  test-explore-skill.ps1 # 手动提交与轮询真实 Skill 的测试入口
  test-gather-skill.ps1 # 采集 Skill 测试入口
  test-craft-skill.ps1 # 合成 Skill 测试入口
  test-smelt-skill.ps1 # 熔炼 Skill 测试入口
```

`Skill` 必须声明 `name`、`description`、`parameters`、`preconditions`、`success_criteria`、`required_tools`。参数模型继承 `SkillParameters`，拒绝额外字段、字符串数字和非有限数值。

执行顺序为：验证 Skill/参数 → 获取真实 Node 工具目录 → 核对依赖工具 → 取得原执行器租约 → 读取快照/检查前置条件 → 确定性 execute → 读取新快照 → verify 全部完成条件 → 释放租约。只有独立核验通过，才能标记 `completed`。

Skill 的 `execute(runtime, parameters)` 返回普通 JSON 对象；`verify(parameters, data, before, after)` 返回 `SkillVerification`，每个检查包含 criterion、passed、observed。criterion 必须覆盖该 Skill 声明的所有完成条件，不允许空验收。具体 Skill 的材料、目标、设施检查由各自的 `check_preconditions` 或 `execute` 中的修改前阶段实现，通用层负责 Bot 可用性和依赖工具存在性。

`SkillRuntime.call(tool, arguments, operation_id=..., wait_seconds=...)` 通过原执行器调用工具。参数按当前 Node Schema 再校验；同一 operation_id/参数重复只返回原结果，变更参数则报冲突。相同参数的两次有意操作必须使用不同 ID，调用数量受总预算限制。未知结果查询原回执，不能更换 ID 重发修改工具。

导航 pending 复用 `get_movement_task` 等待原 taskId；熔炼 start 的通用等待已包含 status/take，后续 Skill 不可再次取出。持续跟随和抢占停止不能插入 Skill 内部，停止通过现有外部停止/取消入口处理。

## HTTP 接口

服务仍按原方式启动：在 `agent` 中执行 `.\.venv\Scripts\python.exe -u -m app.main`，Node 使用原启动命令。开发阶段可继续使用项目的一键启动器。

| 方法与路径 | 行为 |
| --- | --- |
| GET `/api/agent/skills` | 返回已注册 Skill 的描述、参数 Schema、前置条件、完成条件和依赖工具 |
| POST `/api/agent/skills/execute` | 严格验证请求后提交后台执行，HTTP 202 返回执行 ID |
| GET `/api/agent/skills/executions/{execution_id}?player=Steve` | 查询该玩家的进度、账本、结果和核验证据 |
| POST `/api/agent/skills/executions/{execution_id}/cancel` | 请求体 `{"username":"Steve"}`，取消后续调用并释放对应租约 |

外层保持 `{success,data,error}`；HTTP 202 外层 success 仅表示提交成功。内层 SkillResult.success 只有最终状态 completed 时才为 true；pending/running 时 success=false、error=null，不表示请求失败。

请求合同示例（阶段 D 已注册 `craft_item`）：

```json
{
  "player": "Steve",
  "request_id": "craft-001",
  "skill": "craft_item",
  "arguments": {"item_name": "crafting_table", "count": 1},
  "timeout_seconds": 300,
  "max_tool_calls": 96
}
```

参数由后续各 Skill 的实际 Schema 定义，不复用原子工具参数合同。Skill 名称和 Node 工具同名时仍属于不同目录；阶段 F 会使用明确前缀向 LLM 导出，避免碰撞。

内层结果稳定包含 execution_id、player、request_id、skill、success、status、data、error、verification、steps、calls、created_at、updated_at。status 为 pending/running/completed/failed/uncertain/cancelled。错误保留真实错误码；工具失败详情在 steps 中，未知异常只给固定提示，不输出内部堆栈。

请求体最多 16 KiB，执行总时限默认 300 秒、最大 600 秒，工具调用默认 96 次、最大 192 次；单次等待最多 180 秒，轮询也消耗调用预算。与显式后台任务共用单执行槽和最多 64 条内存记录；不排队、不自动抢占、不跨重启恢复。记录保留期内相同玩家/request_id 重复提交返回原记录，内容或种类不同则 REQUEST_CONFLICT。回收后 10 分钟内拒绝重放，详见[执行记录](task007-preparation.md#python-后台接口)。

以上是直接 Skill HTTP/脚本请求的预算。自然语言 Runtime 每次选择 Skill 只计整轮 `TASK_MAX_TOOL_CALLS` 的1次，内部工具不扣整轮次数；每个 Skill 独立使用 `SKILL_MAX_TOOL_CALLS`（默认192、范围1～192），不使用整轮剩余次数。内部轮询、满包恢复继续计真实调用并受 Skill 上限/总超时约束，结果中的 `calls`/`steps` 不变。修改后重启 Python；详见[任务执行预算](../task-runtime.md#6-兜底与质量属性)。

## 已知风险及后续解决方案

以下记录阶段 B～F 的风险方案。阶段 B 搜索、C 采集、D 合成及 E 熔炼已实现；LLM Skill 选择仍按阶段 F 推进，不依赖 Memory。

| 风险 | 处理方案 | 实施阶段 |
| --- | --- | --- |
| 搜索不到就被误认为世界没有资源 | find_block/find_entity 当前上限 16 格，只说明本次可见范围内未发现；仅搜索模式不移动。探索模式增加有界路点、已访问坐标集合、移动距离与调用预算，逐点移动后再查询。未知区块不能当空气，无路候选跳过，预算用尽报告实际覆盖范围 | B |
| 模组/中文/“铁”有歧义 | LLM 仅提取目标短语，Node resolve_resource 验证真实名称。当前匹配是名称/显示名的文本排序，置信度不是概率，且通常显示名是英文；不能声称已提供完整中文语义解析。严格区分目标产物、输入原料、矿石方块；根据真实背包和 inspect_smelting_recipe 的结果选择，多个有效解释时澄清。需要实体解析时先核对 entitiesByName，再最小扩展 Node 的只读解析接口 | B、D、E |
| 搜索到但走不过去，或站到目标脚下卡住 | 共用有限候选站位选择：粗靠近后 find_interaction_positions，最多尝试有限候选，每次导航结束后重新检查距离、视线和目标是否改变。排除目标方块上方及当前脚下支撑；UNSAFE_TARGET/NO_LINE_OF_SIGHT 触发有限换站位或换资源目标，不反复挖同一位置。不能改成允许破坏脚下支撑 | B、C、D、E |
| 挖掉方块却没有收到资源 | mine_block 只代表方块移除。先记录期望掉落物数量，再挖、检查是否已经自动拾取、必要时 collect_item，最后重新查背包。不能把方块名当掉落物名（如 stone→cobblestone、iron_ore→raw_iron）；以实际查询到的掉落候选或明确用户参数为准。遇到精准采集、时运和模组未知掉落规则时澄清，不硬编码整套掉落表 | C |
| 资源候选被玩家挖掉，掉落物消失 | 每个交互前重新检查目标。记录已失败/已尝试候选并在本 Skill 内跳过，最多有限轮数；实体消失没有背包增量时只能 uncertain，不能确认拾取成功。这里的临时集合是执行状态，不是长期 Memory | B、C |
| 采集数量理解不一致 | gather_resource.count 表示背包目标总数，扣除已有数量；craft_item.count 表示本次期望新增产物数；smelt_item.count 表示本次新投入原料数，产物新增目标由 Node 配方给出。结果明确 total/increase，核验使用同一口径。多产物配方按整批取整，报告实际数量，不虚报精确数量 | C、D、E |
| 工作台存在但材料不足/设施不可达 | 先 inspect_recipe，区分背包配方和 requiresTable，返回材料缺口；需要工作台才搜索、接近和重新检查。阶段 D 不自动采集材料、建工作台或递归调用其它 Skill，避免提前引入 Planning | D |
| 熔炉被占用，输出满 64，或别人改动炉子 | 已补齐 furnace_* 子工具及阶段 E Skill：每次重读炉况，不同工艺跳过另选；use_existing=true 才允许续接兼容旧队列、整栈取出旧产物。最多 8 件队列且旧产品单独计数；投料后变化则停止，不切炉重投。旧原子 smelt_item 合同保留 | E 已实现，游戏验收待执行 |
| 熔炼完成被误报为已取出 | start 只一次；复用后台 status/take 续接，只在确认真实产物和背包新增数量后 completed。超时、取消后已投入物品留在炉内，报告原坐标与已发生步骤，不自动再次 start；恢复需先查询现场 | E |
| 单批上限与长耗时冲突 | 第一版遵守 Tool 的真实限制，超出单批上限返回明确反馈；有界分批作为后续显式扩展，不能只是调大模型调用次数。Skill 后台执行使用独立总时限；阶段 F 的聊天只提交并返回执行 ID，后续进度/结果另行展示，不让整个熔炼卡住聊天 HTTP | E、F |
| 多任务抢占、断线后迟到回调重复执行 | 阶段 A 已共用执行槽、Node instance/generation/lease、回执和幂等 ID；有变化即停止。后续补充游戏停止/死亡/重生/换维度验收。旧任务清理必须仍带旧租约，不能影响新任务 | A 已实现基础，F 游戏验收 |
| 熔炼等待中被怪物接近 | 第一版不承诺自动撤退或同时做其它主动任务。可在后续安全层添加中断、撤离及恢复前重新核对炉况；等待期间释放资源并做其它任务需要明确资源锁/恢复协议，不能在本版串行执行器中直接并行调用移动或挖掘 | 后续安全层/Planning |
| 模型忽略 Schema 或重复调用 | Skill 目录与 Tool 目录分别管理。阶段 F 给 LLM 的 function 名加 skill_ 前缀，所有 Skill 名称/参数都走程序校验，资源 ID 仍由 Node 校验。优先复合 Skill，保留单工具入口；基础设施的 request_id/operation_id 防重不能替代自然语言重复消息的判断 | A 已实现校验基础，F 接入 |

## 测试与验收

在 `agent` 运行 Skill 专项测试：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s test -p test_skills.py -v
```

测试涵盖注册/目录隔离、参数校验、成功与假成功、前置条件失败、工具失败、未知工具和错误参数、重复提交/操作、回执恢复、调用预算、导航等待、超时、取消、断线/重启、并发拒绝、原任务互斥、HTTP 生命周期及真实 Node HTTP 注册表链路。测试专用 Skill 不在生产注册。

Node HTTP 集成使用真实 Node 进程、原工具注册和 HTTP 服务，但 Bot 是测试对象，没有连接 Minecraft；不会调用付费 LLM API。

阶段 F 必须在测试世界验证搜索/接近、挖掘后拾取、工作台合成、熔炼三块粗铁并取出铁锭，以及停止、断线、熔炉占用和原聊天/移动功能。阶段 A 的空目录检查现在改为确认 `GET /api/agent/skills` 包含 `explore_and_find`，未知 Skill 请求仍返回 UNKNOWN_SKILL；目录接口正常不代表业务技能已通过游戏验收。

### 阶段 A 实际自动化结果

- Python 全量：`python -X utf8 -m unittest discover -s test -p 'test_*.py'`，111 项通过，其中 Skill 专项 21 项。
- Node.js 全量：在 `minecraft-bot` 运行 `npm.cmd test`，152 项通过。
- Python `compileall -q app skills test` 和 `git diff --check` 通过。
- 本次运行环境为 Python 3.14.10、Node.js v24.21.0；项目规范指定的 Python 3.12 尚未在本次环境复测。
- 未执行真实 Minecraft 验收，也未调用付费 LLM API；阶段 A 通过不代表四个业务 Skill 或整个 Task 006.5 已完成。

## 阶段 B：explore_and_find

阶段 B 只实现搜索 Skill；后续阶段 C 添加了采集 Skill。`catalog.py` 集中注册；通过原有 Skill HTTP API 调用，不调用 LLM。游戏聊天仍走原来的 Tool Calling，直接说“找一棵树”不会保证进入搜索 Skill。

技能已整理为独立目录 `agent/skills/explore_and_find/`。用途与命令见 [SKILL.md](../../agent/skills/explore_and_find/SKILL.md)，准确执行分支见 [SOP.md](../../agent/skills/explore_and_find/SOP.md)。元数据和参数由 `metadata.py` 统一维护并经注册表生成，执行逻辑位于 `skill.py`；原 `from skills.explore_and_find import ...` 保持兼容。辅助资源暂不添加，文档目前不会自动加载给 LLM。

目录整理后重新运行 Python 全量 130 项、Node.js 全量 153 项，均通过；迁移前后完整 Skill 目录定义的规范化 JSON SHA-256 相同，确认对外元数据及参数 Schema 一致。未进行真实 Minecraft 测试。

执行流程：读取初始快照 → resolve_resource 确认运行时名称 → find_block/find_entity 搜索 → 可选有限路点探索 → 可选接近 → 再次确认同一方块坐标/实体 ID → 独立检查搜索范围、实际距离及维度。不会调用挖掘、攻击、放置、背包修改工具。

| 参数 | 默认值及限制 |
| --- | --- |
| target_kind | 必填，block 或 entity；entity 表示实体类型，不是玩家用户名 |
| target | 必填，最多 64 字符；推荐真实名称，如 oak_log、cow、zombie，或注册表显示名 |
| search_radius | 默认 16，整数 1～64；以初始坐标为球心的三维目标范围 |
| explore | 默认 false；true 时仅在当前搜索/接近失败后尝试有限路点 |
| approach | 默认 false；true 时接近并验证最终距离，方块额外检查可见性 |
| approach_distance | 默认 3.5，3～4.5 格；使用 Bot 脚部到方块坐标/实体脚部的三维距离 |
| max_waypoints | 默认 4，1～8；未开启 explore 时无效 |
| max_results | 默认 4，1～8；限制展示结果，不表示整个范围只有这些目标 |

性能及行为边界：

- 每次 Node 搜索半径不超过 16 格，最多返回 16 个候选；Python 再按初始范围过滤和截断。仅搜索模式（explore=false 且 approach=false）不会移动。
- 探索采用最多 8 个水平路点、两圈四方向，不做整球穷举或洞穴挖掘。目标和导航终点必须在初始搜索范围内；实际寻路路线可能因绕障短暂超出该范围。累计请求导航的直线段预算为 256 格，不是实际行走路径长度的保证。
- 最多尝试 6 个不同目标；每个方块最多尝试 3 个候选站位；实体最多主动接近两次，不持续追踪。未知区块不能视为空气；阻挡、未加载或飞行目标可能无法接近。
- 导航使用原 goto_position 和 get_movement_task；不反复启动同一导航，单次等待最多 75 秒。仅明确失败可切换候选，超时、取消、断线或结果不确定立即停止。
- 输入名称仅由当前 Node registry 校验，没有中文别名表。中文可能因显示名为英文而无法匹配；TARGET_UNKNOWN/TARGET_AMBIGUOUS 会保留候选供澄清。这里没有提前引入翻译模型。
- Node resolve_resource 增加 kind=entity，读取 entitiesByName；旧 any 仍只查询物品/方块。没有增加游戏控制 API，也不承诺解决模组协议兼容问题。

### 如何观察真实执行

先在 Minecraft 测试世界开放 LAN，更新当前 MC_PORT，用项目原一键启动器启动 Node 和 Python。已运行的服务需要重启加载新代码，服务端口不用改变。

在 PowerShell 进入根目录（下面每个代码块是一条独立命令）：

```powershell
Set-Location 'D:\桌面\MineMate'
```

先只搜索附近橡木原木，不移动。将 Steve 换成实际游戏昵称；有 OWNER_USERNAME 时使用该主人昵称：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-explore-skill.ps1 -Player Steve -Target oak_log
```

搜索并接近原木：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-explore-skill.ps1 -Player Steve -Target oak_log -Approach
```

搜索并接近牛：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-explore-skill.ps1 -Player Steve -TargetKind entity -Target cow -Approach
```

允许在半径 40 格内尝试最多 4 个探索路点，再接近：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-explore-skill.ps1 -Player Steve -Target oak_log -SearchRadius 40 -Explore -Approach
```

脚本不修改系统执行策略，Bypass 只对该测试进程生效。自定义 Python 端口时增加 `-AgentUrl http://127.0.0.1:实际端口`。脚本每 0.5 秒轮询进度，仅在进度变化时打印，结束时输出完整 JSON；快速任务可能直接显示终态。

输出中的 `execution_id` 用于查询和取消。`data.stage` 表示 resolving/searching/exploring/moving/verifying 等阶段，`data.scans` 记录实际搜索位置与截断标记，`data.waypoints` 记录路点结果，`data.selected` 为最终目标，`steps` 是实际工具账本。失败也保留已有进度。`coverage_complete` 始终为 false，明确没有证明整个范围已搜索完毕。`results_truncated` 标记展示或底层候选数量被截断。

按 Ctrl+C 时脚本会尽力请求取消本次执行；取消确认失败可在游戏中发送「停止」。取消不会传送 Bot 回原位。也可在另一个终端按实际执行 ID 手动取消：

```powershell
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/api/agent/skills/executions/替换执行ID/cancel' -ContentType 'application/json' -Body '{"username":"Steve"}'
```

直接 HTTP 请求体示例（每次新操作使用新 request_id，重发相同 ID 只返回原记录）：

```json
{
  "player": "Steve",
  "request_id": "find-oak-001",
  "skill": "explore_and_find",
  "arguments": {"target_kind": "block", "target": "oak_log", "search_radius": 16, "approach": true},
  "timeout_seconds": 300,
  "max_tool_calls": 192
}
```

### 游戏内验收清单

1. 在 Bot 附近 8～12 格放原木，执行仅搜索：找到坐标，Bot 不移动，背包和世界不变。
2. 执行 -Approach：Bot 接近，结果 completed、verification.verified=true；确认只接近，没有砍树。
3. 附近放一头牛，测试 entity/cow，确认实体 ID 和三维距离；隔墙或垂直距离过大时不得误报到达。
4. 在初始 16 格外、40 格内准备原木，清除近处同类目标，开启探索观察路点。资源不在路点可见范围时允许明确失败，不能声称已搜遍全部区域。
5. 用墙阻挡站位或在途中移除目标，检查跳过候选/失败反馈，不无限重试、不挖墙。
6. 导航途中发「停止」、取消请求或断开 Minecraft，确认停止后续工具调用，重新连接后不会恢复旧任务。
7. 重复同一 request_id，确认不再次移动；新请求使用不同 ID。
8. 回归「你好」「状态」「跟随我」「停止」「前往 X Y Z」和原 Tool Calling。

以上搜索验收尚需用户在真实 Minecraft 执行；后续已添加阶段 C 的采集实现，但不代表搜索或采集已通过游戏内验收。

### 阶段 B 实际自动化结果

- Python 全量 130 项通过，含新增搜索 Skill 专项 19 项；阶段 A 的 21 项基础设施测试继续通过。
- Node.js 全量 153 项通过，新增实体类型解析测试，旧功能回归通过。
- 新增真实 Node HTTP 搜索→站位→导航→复查链路测试；世界是受控测试对象，没有连接 Minecraft。
- Python compileall 与 PowerShell 解析器语法检查通过。未请求付费 LLM API。

## 阶段 C：gather_resource

第二个 Skill 已注册，独立目录为 `agent/skills/gather_resource/`，包含 SKILL.md、metadata.py、SOP.md、skill.py 和 __init__.py。说明文件中的 name 使用 `gather-resource`；HTTP 和 Python 名称使用 `gather_resource`。辅助资源暂不添加。

入口继续使用 `POST /api/agent/skills/execute`，进度和取消沿用现有接口，没有新增依赖、后台队列、LLM 调用或 Planning。执行时复用原租约、心跳、回执和停止行为。

### 输入与执行过程

| 参数 | 约定 |
| --- | --- |
| resource | 必填，要入包的物品，如 oak_log、sand、cobblestone、raw_iron |
| count | 必填，整数 1～256，背包目标总数，先扣除已有物品 |
| block_name | 可选，限定来源方块，经过运行时名称/来源校验 |
| tool_name | 可选，指定背包中的工具，由既有 mine_block 校验并使用 |
| search_radius | 默认 16，整数 1～16，Bot 当前采集位置周围、每轮重新划定的三维目标范围 |
| max_blocks | 默认 16，整数 1～64，最多尝试的不同方块数，包含跳过/失败候选 |

最小请求：

```json
{
  "player": "Steve",
  "request_id": "gather-oak-001",
  "skill": "gather_resource",
  "arguments": {"resource": "oak_log", "count": 4},
  "timeout_seconds": 300,
  "max_tool_calls": 192
}
```

工具顺序：`resolve_resource(item)` → 读取背包计算缺口 → `inspect_mining_sources` → `find_block` → 必要时 `find_interaction_positions` / `goto_position` / `get_movement_task` → `inspect_block` → `mine_block` → 检查被动拾取 → 必要时 `collect_item` → 重读背包。未达标时有限重复；最终再读世界快照，验证真实背包总数及维度。

新增 Node 只读工具 `inspect_mining_sources(item_name, block_name?, max_results?)`，从当前运行时 registry 的 drops 查询可能来源，兼容已核对的数字和对象格式。只遍历注册定义，不扫描世界。输出 sources、available、truncated、source、lootRulesVerified；max_results 默认 16、范围 1～16。Python 最多考虑 4 种来源，未使用的候选会标记截断。没有增加第二份物品别名或静态掉落表。

### 手动测试命令

沿用原一键启动器，重启 Node 和 Python 加载新增工具与 Skill；不需要 npm/pip 安装。以下命令分别执行，Steve 换成实际游戏昵称：

```powershell
Set-Location 'D:\桌面\MineMate'
```

凑齐背包 4 个橡木原木：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-gather-skill.ps1 -Player Steve -Resource oak_log -Count 4
```

采集沙子：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-gather-skill.ps1 -Player Steve -Resource sand -Count 3
```

指定从石头挖圆石，使用背包中的铁镐：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-gather-skill.ps1 -Player Steve -Resource cobblestone -BlockName stone -ToolName iron_pickaxe -Count 3
```

采集粗铁，自动查询当前版本可能的矿石来源：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-gather-skill.ps1 -Player Steve -Resource raw_iron -Count 3
```

脚本默认执行预算 300 秒、192 次工具调用，每 0.5 秒查询进度，显示 stage、inventory、mined 和 calls。自定义端口可添加 `-AgentUrl`。Ctrl+C 尽力取消自己的执行，也可在游戏发送「停止」。脚本不接入 LLM，直接在游戏里说“采集四个木头”尚不保证选择这个 Skill。

数据与限制详见 [SKILL.md](../../agent/skills/gather_resource/SKILL.md) 和 [SOP.md](../../agent/skills/gather_resource/SOP.md)：

- 每个目标按坐标去重；初始/挖前的脚下支撑都禁止。不可达、方块变化、无视线可有限换候选；缺工具、满背包或未知结果停止。
- mine_block 只证明方块移除。先检查是否已经自动拾取，必要时 collect_item；只有 ITEM_ENTITY_MISSING 可短暂重查，最多 5 次、间隔 0.25 秒。未确认背包增加则 uncertain，不继续破坏更多资源。
- 来源只是静态注册表的可能掉落。精准采集、时运、模组或数据包可能改变实际结果，以实际背包为准。没有可靠来源时返回 MINING_SOURCE_UNKNOWN/MISMATCH。
- 背包满由拾取工具检查，当前没有完整挖前容量预检。当前共享执行器在collect_item明确返回INVENTORY_FULL后调用LLM选择真实丢弃项，有界腾空间再继续原拾取；模型不可用/无法选择时失败，已挖物品可能仍在地面。详见../inventory-management.md。
- data 保留 initial_count、current_count、collected（相对初始数量的净增加）、remaining、来源与扫描/截断标记、尝试和挖掘数量；最近 16 条 attempts 用于观察，完整工具账本在 steps。
- 不探索新路点、不挖隧道、不合成工具，不会为了采集而放置方块或攻击。资源不足或预算耗尽时报告真实缺口，不表示世界中没有资源。
- count 虽允许 1～256，但当前单次搜索最多尝试 64 个方块，且搜索半径、背包空间、工具耐久和工具调用预算仍有限；大目标可能需要分批执行或后续扩展任务预算。
- 每轮搜索中心取 Bot 当前采集位置；确认拾取后下一轮会重新划定范围，不再固定在任务起点，但仍只搜索有限的已加载区域。
- `mine_block` 未指定 `tool_name` 时优先按运行时方块工具定义/挖掘速度选择合适工具；没有合适工具时才尝试空手。若空手也无法采集，返回 `TOOL_MISSING`，不会继续尝试破坏。

### 真实 Minecraft 验收

1. 在测试世界给 Bot 2 个原木，附近准备至少 2 个可达原木，目标 count=4：应只补足差额，最终背包 ≥4，验证通过。
2. 背包已达标时再执行同一目标：不移动、不挖掘。使用新的 request_id 才是新任务，重复原 ID 只查原记录。
3. 把来源放在 8～12 格外，观察接近、挖掘及拾取；Bot 不应把“挖掉”直接当作采集成功。
4. 让 Bot 站在沙子上，旁边另有可挖沙子：应跳过脚下，选择其它目标；不要取消原有支撑保护。
5. 分别测试 stone→cobblestone、iron_ore→raw_iron，事先把合适的镐交给 Bot；查看最终物品名正确。
6. 缺工具、墙挡路、目标被玩家挖掉、资源不够、背包满、玩家抢走掉落物时应明确失败或 uncertain，显示已获数量，不无限重挖。
7. 接近/挖掘/拾取途中发「停止」、取消或断线：确认后续工具终止，重连不恢复旧任务。
8. 回归搜索 Skill、你好/状态/背包/附近/环境，以及跟随/停止/坐标导航和旧 Tool Calling。

当时未有真实 Minecraft 会话用于以上验收，不将自动化测试通过视为游戏测试通过。阶段 D 合成与阶段 E 熔炼见下文。

## 阶段 D：craft_item

第三个 Skill 已注册，独立目录 `agent/skills/craft_item/` 包含 SKILL.md、metadata.py、SOP.md、skill.py、__init__.py，未添加辅助资源。详细参数、命令、流程及限制见 [技能说明](../../agent/skills/craft_item/SKILL.md) 和 [SOP](../../agent/skills/craft_item/SOP.md)。

### 实现与调用

本阶段复用 Node 已有的 `resolve_resource`、`inspect_recipe`、`find_block`、`inspect_block`、`find_interaction_positions`、`goto_position`、`get_movement_task` 和 `craft_item`，没有新增或修改 Node 合成工具/配方实现，没有引入依赖。

| 参数 | 合同 |
| --- | --- |
| item_name | 必填，目标物品名/运行时显示名，经 Node 解析 |
| count | 默认 1，整数 1～16，本次希望新增的产物数量；不扣除已有产物 |
| search_radius | 默认 16，整数 1～16，以任务起点为球心搜索工作台 |
| table_position | 可选整数坐标 {x,y,z}，限定工作台位置，仍须在搜索范围内 |

先读真实背包和 `inspect_recipe`，缺材料立即报告 MATERIALS_MISSING 与缺口，不移动。可行配方优先使用无需工作台的一种；需要工作台才搜索/接近/复查。导航 pending 复用原 taskId，单次等待最多 75 秒。最多考察 8 个台子，每个最多 3 个站位；总过程仍受共享时间、调用和取消预算限制。

合成前重新读材料与工作台状态；一次调用 Node 合成工具，由它管理工作台窗口。不调用 open_workbench 保持窗口，也不重新实现底层合成。未知结果只查询原回执，不更换 ID 重发合成。

默认背包配方例子：

```json
{
  "player": "Steve",
  "request_id": "craft-table-001",
  "skill": "craft_item",
  "arguments": {"item_name": "crafting_table", "count": 1},
  "timeout_seconds": 300,
  "max_tool_calls": 96
}
```

同名 Skill 与 Node Tool 的名字位于各自注册表中，不能混用 API；自然语言 Skill 选择仍留待阶段 F。当前普通聊天中的 Tool Calling 行为保留。

### 命令 → 工具顺序 → 验证

在 Minecraft 给 Bot 5 个铁锭，16 格内放置工作台，重启两个服务后，在项目根目录分别执行（Steve 换成真实玩家昵称）：

```powershell
Set-Location 'D:\桌面\MineMate'
```

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-craft-skill.ps1 -Player Steve -ItemName iron_helmet -Count 1
```

顺序：`resolve_resource` → 快照 → `inspect_recipe` → `find_block(crafting_table)` → 必要时 `find_interaction_positions` / `goto_position` / `get_movement_task` → `inspect_block` → 材料/配方/工作台复查 → `craft_item(position)` → 快照核验。无需工作台的配方省略设施和导航步骤。

成功要求真实背包中目标物品相对执行前净增加至少 count，且初始与最终维度一致。例如背包已有 1 个头盔，再请求 1 个，必须最终至少有 2 个。请求 5 个木板可能实际产出 8 个，结果和验证均报告真实数量，不将工具的“完成”文字作为成功证据。

data 记录 stage、count_mode=increase、初始/当前数量、actual_increase、预检配方、material_shortages、table_position/table_attempts 和 tool_result；完整 Tool 执行记录在 steps。材料缺口最多展示 4 种候选，各候选是替代关系，不能相加。

### 自动化结果（2026-11-23）

- Python 全量：`agent/.venv/Scripts/python.exe -X utf8 -m unittest discover -s test`，**192 项通过**。
- 新增 `test_craft_item.py` 共 **23 项**：严格参数及坐标、注册、无工作台/需工作台合成、已有产物仍新增、整批产量、材料缺口、缺配方、设施变化/不可达/视线、移动后材料复查、断线/维度变化、超时/取消、未知结果与幂等回执、预算、HTTP 和最终独立核验。
- 其中一个集成测试运行真实 Node HTTP、工具注册表/租约、Mineflayer 配方查询与 1.21.4 数据，依次验证木板、工作台、铁头盔；背包、世界和实际合成动作均为受控模拟，未连接 Minecraft。
- Node 全量 `npm.cmd test`：**157 项通过**，旧搜索/采集/移动/聊天等测试保留。旧 Skill 的目录断言仅更新为包含新注册的 craft_item，功能断言未放宽。
- 新 Python 文件编译检查、PowerShell 脚本语法检查通过。现有虚拟环境为 Python 3.14.10；尚未单独验证目标 Python 3.12 环境。
- 未使用真实付费 LLM，也未执行真实 Minecraft 会话。

### 游戏验收与已知限制

1. 交给 Bot 至少 4 个橡木木板，脚本目标 crafting_table/count=1：无需已有工作台就能完成，背包工作台真实增加 1。
2. 交给 Bot 至少 2 个橡木原木，目标 oak_planks/count=5：应实际增加 8 个木板，报告整批取整。
3. 交给 Bot 5 个铁锭，在 8～12 格外放置工作台，目标 iron_helmet/count=1：自动导航接近，合成后背包新增头盔。
4. 背包已经有一个目标物品时再运行：仍应新增请求数量；同一 request_id 重复提交只查原执行，不能再次合成。
5. 材料不足时检查 material_shortages；例如少于 5 个铁锭不能合成头盔，不能仅因找到工作台而开始移动/合成。
6. 无工作台、工作台被拆/隔墙不可见/不可达时明确失败；停止/取消/断线应终止后续调用，未发生的合成不能继续，已消耗材料不回滚。
7. 检查满背包、已有窗口以及原有聊天、跟随、停止、坐标导航、搜索和采集 Skill。工具可能返回失败/uncertain，不应自动丢弃物品。

当前缺材料不会采集/递归合成中间产物，不会自动放工作台。16 格内没有可用台子即报告，不探索整个世界。Node 合成时自行选择满足条件的真实配方，Skill 只做预检，不锁定 recipe ID；特殊/模组配方、元数据不完整和回收净产量不满足的配方可能不支持。满背包的完整前置容量规划仍未实现。

本阶段代码与自动化已交付；用户随后反馈合成游戏测试通过。阶段 E 熔炼见后文，不能把前序验证推广为新熔炼 Skill 已通过游戏验收。

### 工作台接近距离修复（2026-11-23）

平地、有工作台和材料仍可能出现 WORKBENCH_UNREACHABLE_OR_CHANGED：先前 Skill 选取的可交互站位可能位于 4.5 格交互边缘，而通用导航默认 GoalNear 半径 2，会在距离站位两格时报告 arrived。两种距离相叠加后，Bot 实际仍够不到工作台。

修复为：Node `goto_position` 新增可选 `arrival_range`（0～2、默认 2），沿用原移动控制器与 GoalNear；0 要求进入指定脚部方块。合成 Skill 到候选站位时显式传 0，再检查实际距离/方块名称/视线。原聊天和独立 HTTP 导航保留默认两格，不另建寻路控制器。

新的 workbench_check 保存 Bot/目标坐标、interaction_distance、maximum_distance=4.5、actual_name、visible 和 reason。失败时 Python 终端打印“工作台最后检查”，测试脚本也显示最后检查摘要，能够区分 OUT_OF_RANGE、CHUNK_UNAVAILABLE、BLOCK_CHANGED、NO_LINE_OF_SIGHT。它是最后一次检查结果，完整导航与站位尝试仍须结合 steps 查看。

回归测试加入默认两格提前停止的 Skill 模拟，以及真实 pathfinder A* 的平地路径终点对比；原测试使用精确站位的模拟未覆盖到达误差。真实 Node HTTP 测试也按到达半径模拟停车。更新后须同时重启 Node 与 Python，再用原铁头盔命令验收，仍不能将内存地形/Mock 测试视为真实 Minecraft 验收。

本次合成专项 24 项、移动专项 43 项通过；最终 Python 全量 **193 项通过**、Node 全量 **159 项通过**。首轮 Python 全量曾有搜索/采集两项回环集成因 5/12 秒外层等待到期而被取消，单独复跑确认存在时间波动；测试改用短轮询、30 秒外层等待，功能断言及产品超时/取消专项断言保持原样，最后全量通过。Python 编译、PowerShell 脚本语法及差异检查通过。未连接真实 Minecraft。

## 阶段 E 前置：独立熔炉槽位工具（2026-11-23）

按用户要求，先实现添加原料、添加燃料、补充原料、补充燃料、取出产品。添加/补充采用同一个增量语义，注册三个工具覆盖五种操作。当时只交付子工具；用户反馈子工具游戏测试通过后，继续实现下文的阶段 E Skill。

### 文件与合同

- `minecraft-bot/src/tools/crafting/furnace.js`：注册 furnace_add_input、furnace_add_fuel、furnace_take_output；复用现有 interact/窗口生命周期及原注册表调度，不开第二套游戏控制入口。
- `crafting/data.js`：集中存放原 SMELTING 和共享 FUEL，已有 crafting/index.js/recipes.js 改为引用此单一来源；旧 index.js 导出仍兼容。
- `interaction/adapters/furnace.js`：保留原字段并附加 fuelSeconds/totalFuelSeconds（未知为 null），支持核验燃料即时燃烧。
- `agent/app/tool_loop.py`：增加新工具的调用指导和明确错误回复；Schema 仍由 Node 返回，不复制到 Python。
- `minecraft-bot/test/furnaceTools.test.js`、`agent/test/test_tool_loop.py`：覆盖行为、官方插件接口、真实 HTTP 和 Python 动态目录/转发。
- `scripts/test-furnace-tool.ps1`：一次调用一个 Node 工具，自动读取当前目录、实例 ID 和 generation，打印 request_id 和结果，不重发副作用。
- README、AGENTS、工具指南同步更新。依赖、真实 .env、密钥和缓存未修改。

详细参数、独立测试命令与游戏验收见 [工具指南 10.3～10.4](../tools-guide.md#103-添加补充与独立取出)。新工具添加/补充 count 是本次增量、1～64；燃料默认 1 件。空燃料槽优先煤炭，其次使用共享支持表中的已知可燃物。非空槽只同类补充；所选燃料不足时拒绝，不偷偷混用或减少数量。

独立产品取出使用官方 takeOutput，可在炉子仍在加工时取当前输出整栈（含 64 个）。count 可省略；显式值必须等于当前栈，部分取出尚未开放。核对官方源码发现，通用 transfer 的部分取出会尝试将余量放回来源，而熔炉输出槽只读，因此没有采用该方式。加工中取出保守预留完整输出栈的背包容量，避免 putAway 的余量处理造成掉落。

投料、加燃料、取产品均检查窗口背包和炉槽的真实增减；允许已确认的原料转产品、燃料即刻消耗等变化；属性未知时有界观察，仍无法确认则 uncertain。工具 completed 只表示本次槽位操作已确认，不表示熔炼目标完成。

原料/产品冲突会拒绝，不清空其它工艺。输出满时先显式取出产品，再补料。自动挑选其它炉子及整个熔炼目标的等待/最终验证由下一阶段 Skill 负责。

### 本次实际自动化结果

- 新熔炉专项 **19 项通过**，包括添加/补充、煤炭优先与缺煤回退、燃料冲突/容量、满栈取出、加工/燃烧并发变化、未知结果、参数、取消/断线/超时、幂等回执、真实 HTTP 与实际 Mineflayer 熔炉插件。
- Node 全量 `npm.cmd test`：**178 项通过**。
- Python 全量 `.venv/Scripts/python.exe -X utf8 -m unittest discover -s test`：**195 项通过**；含新增炉槽 Tool Calling 转发/冲突反馈与真实 Node Schema 合同检查。
- Python 编译、PowerShell 测试脚本语法检查通过。
- 测试使用受控窗口/背包/内存世界，官方插件与 HTTP 是真实调用；未进入 Minecraft、未请求付费 LLM，不等同于游戏验收。

### 需要实际游戏验证

1. 向空炉添加 3 个粗铁，自动加煤，确认输入槽与 Bot 背包数量相符。
2. 加工中再补 3 个粗铁、补 1 个煤，确认不要求炉子为空、不替换已有原料和产品。
3. 背包无煤而有木炭/原木时自动回退；燃料槽已有木炭时，即使背包有煤也只同类补充。
4. 炉子已有不同原料/不同产品时拒绝；数量/容量不足时不静默少投，不自动清炉。
5. 输出满 64 时独立取出整栈，验证实际入包 64，然后可继续补料；加工中取出也核对实际数量。
6. 背包满、窗口占用、停止/取消/断线时终止后续操作；未知结果不重复投料。回归旧 smelt_item 接口以及已通过的三个 Skill。

## 阶段 E 当前合同：仅启动熔炼

按最新需求，已有 `smelt_item` Skill 改为仅将原料/燃料放进兼容炉，核验实际转移后结束。实现仍复用原选炉、导航、同工艺检查、煤炭优先、同类燃料补充、64 上限、先填当前炉再分配剩余量，以及取消/超时/幂等处理。没有新增收集 Skill、后台监视器或其它游戏能力。

不调用任何取产品工具，不等待加工、不自动续补。use_existing=true 仅续接兼容原料并保留产品，输出满 64 时跳过。默认不使用已有原料/产品。弱燃料只先填一栈，未投入需求记录为 fuel_pending_count，requires_fuel_followup 提示之后需处理；燃烧余量不可确认时明确未知。旧 wait_timeout/-WaitTimeout 保留兼容但不生效，执行超时与取消仍限制找炉和投料过程。

完成条件变为 input_deposited、fuel_deposited、furnace_load_confirmed、same_dimension：核验实际背包消耗及炉内原料/产品按 Node 配方折算守恒，允许投料期间自然加工。SkillResult.completed 只表示投料目标完成，data.completion_scope=furnace_loading、stage=loaded、smelting_completed=null。投料后释放租约，Bot 可立即执行其它任务；材料留炉内，不回滚。详细当前参数、字段、工具顺序与验收见 [SKILL.md](../../agent/skills/smelt_item/SKILL.md) 和 [SOP](../../agent/skills/smelt_item/SOP.md)。

修改文件：`agent/skills/smelt_item/{metadata.py,skill.py,SKILL.md,SOP.md}`、`scripts/test-smelt-skill.ps1`、`agent/test/test_smelt_item.py`、`agent/skills/models.py`（仅同步预算注释）；同步 README、AGENTS、Node README、tools-guide 和本任务说明。Node 原工具及其它 Skill 的实现不修改；旧等待/收取测试根据主动变更的 Skill 合同改为投料、保留产物、无等待、后续移动、部分失败、取消和实际转移验证，原底层工具测试继续保留。

游戏验收：重启服务，空炉+64 粗铁+8 煤，执行原脚本 -Count 64。确认投料后即返回成功，炉中继续加工、产品不进入 Bot 背包，再发送移动指令验证控制权已释放；-UseExisting 检查同工艺产品保留、输出满槽跳过、按 54+10 分配，以及弱燃料待补提示、停止/断线不继续操作。真实 Minecraft 此次变更尚待用户验证。

本次最终自动化结果：Python 全量 **246 项通过**，其中熔炼 Skill **51 项**；Node 全量 **180 项通过**。覆盖投料即结束、无产品等待、无取出调用、旧产品保留、满输出槽换炉、64 件及多炉投料、弱燃料待补提示、部分失败、取消/断线、响应丢失幂等、独立背包/炉内守恒核验，以及释放控制权后立即执行移动任务。真实 Node HTTP、租约/注册表及官方 Mineflayer 熔炉插件的受控集成确认 64 件投料只提交一次，产品留在模拟炉内，未使用取出工具。Python 编译、PowerShell 语法、git diff --check 通过；未连接真实 Minecraft，未调用付费 LLM。

## 阶段 E 历史实现：等待熔炼与取出（已由上述投料合同替代）

用户反馈合成 Skill、独立熔炉子工具游戏测试通过后，基于现有工具实现了第四个 Skill。其 Python/HTTP 名称为 smelt_item，文档标识为 smelt-item，与旧 Node 同名原子工具分属不同注册表。本次未修改 Node 游戏逻辑、未安装依赖、未修改真实 .env。

### 新增与修改文件

- 新增 `agent/skills/smelt_item/`：`metadata.py` 为元数据/参数唯一来源，`skill.py` 负责选炉、投料、燃料、等待、取出和独立核验，`SKILL.md`/`SOP.md` 记录合同和步骤，`__init__.py` 提供导出。
- 修改 `agent/skills/catalog.py` 注册第四个 Skill。
- 新增 `agent/test/test_smelt_item.py`，旧搜索/采集/合成测试仅同步目录断言，功能断言保留。
- 新增 `scripts/test-smelt-skill.ps1`：提交后台 Skill、轮询进度、显示完整结果；中断尽力取消，未知结果不重发。
- 更新 README、AGENTS 和本任务说明。详细模块合同见 [技能说明](../../agent/skills/smelt_item/SKILL.md) 与 [SOP](../../agent/skills/smelt_item/SOP.md)。

### 合同与执行策略

| 参数 | 含义 |
| --- | --- |
| item_name | 必填，原料名称，例如 raw_iron，经 Node resolve_resource 解析 |
| count | 默认 1，整数 1～64，本次新增投入原料总数，产物新增目标由 Node 配方返回 |
| fuel_name | 可选指定燃料，经 Node 解析；未指定时优先煤炭或可用同类槽内燃料，替代燃料以 Node 定义为准 |
| search_radius | 默认 16，整数 1～16，以任务起点为球心的三维炉子搜索半径 |
| furnace_position | 可选整数坐标，指定后只检查该炉 |
| use_existing | 默认 false；true 明确允许续接兼容旧原料并取该炉同类产物 |
| wait_timeout | 每炉默认 900、最大 1500 秒；熔炼 Skill 整体默认 1200、最大 1800 秒，默认调用预算 192，其它 Skill 仍保持原超时合同 |

一次最多查找 8 个炉子、每炉最多尝试 3 个交互站位，导航显式 arrival_range=0，按原 taskId 等待。不同工艺跳过另选；默认不使用已有原料/产品，允许复用现有燃料。指定了炉子位置则不会擅自换坐标。

use_existing=true 时先整栈取出已有同类产品（含 64 个），每炉投入 min(本次剩余数量, 64-已有原料数量)。不因为当前炉放不下全部原料就跳过，先填该炉，再将剩余原料交给下一座兼容炉。满炉和其它工艺跳过；明确指定炉子时只用该炉。容量不足返回 INSUFFICIENT_FURNACE_CAPACITY，报告已投入量和 remaining_input，已投原料留炉内。旧产品、旧原料、本次目标分开核验：已有 64 铁锭、2 粗铁，再投 3 粗铁，应总取出 69，但本次新增目标仍是 3。炉内 10 粗铁、本次新增 64 时，应投 54 到第一炉、剩余 10 到第二炉，最终共取出 74。

选择后复查炉况、配方和背包，每炉原料只投一次，最多 8 炉。使用 furnace_add_input / furnace_add_fuel / furnace_take_output，不使用旧 smelt_item(start)，避免执行器自动等待/取出造成重复。先完成各炉投料，再逐炉接近、等待和取出；炉子被动加工可以重叠，Bot 的操作仍串行。产物每次发现即可整栈收取；最后一件在取出期间完成时继续收取，满栈不会被当作无法取出的状态。furnaces 记录各炉真实投料/产物/最终槽位，独立验证全部使用炉。

加工时约每 10 秒轮询一次，每炉最多 150 轮。确认空燃料槽、燃烧为零且连续至少 15 秒无原料减少或产物入包，才检查是否补充燃料；每炉最多续补 3 次，每次后重置无进展计时。燃料总需求可超过一栈，但单次最多 64，先装满燃料槽再按真实剩余量补充。只使用 Node 返回的燃料用量，预留本次尚未投炉原料，不把可燃原料的预留数量拿去烧。

写入后遇到炉况变化、未知结果、取消或断线，停止并保留进度，不换炉重投。已投入原料/燃料留在炉内，不回滚、不自动恢复。等待超时、轮询/补燃料/工具调用预算耗尽均有明确错误。

### 命令 → 工具顺序 → 验证

给 Bot 3 个粗铁和至少 1 个煤炭，在 16 格内放置普通熔炉，重启 Node/Python，分别执行（Steve 换成实际玩家名）：

```powershell
Set-Location 'D:\桌面\MineMate'
```

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-smelt-skill.ps1 -Player Steve -ItemName raw_iron -Count 3
```

工具顺序：`resolve_resource` → 快照 → `inspect_smelting_recipe` → `find_block(furnace)` → 必要时 `find_interaction_positions/goto_position/get_movement_task` → `inspect_block/open_furnace` → 材料/炉况复查 → 一次 `furnace_add_input` → 必要时 `furnace_add_fuel` → 有界 `open_furnace` 轮询 / `furnace_take_output` → 最终快照与炉况核验。

测试明确允许续接旧队列：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-smelt-skill.ps1 -Player Steve -ItemName raw_iron -Count 3 -UseExisting
```

预期最终结果 success=true、status=completed、verification.verified=true。独立检查：本次原料从背包真实减少、产品净增量达到含旧物品的全部目标、炉内输入/输出均清空、维度一致。剩余燃料可以留在炉内。不会把投料完成、工具文本或旧库存数量当作本次目标完成。

data 包含阶段、炉子尝试/拒绝原因、furnace_check 交互诊断、真实炉况、初始/当前数量、existing_collected、existing_input、expected_total_take、input_submitted_count、fuel_plan/added/refills、output_taken、polls；完整工具账本在 steps。

### 实际自动化结果

- 新熔炼专项 **37 项**：注册/参数、正常串行、精确站位、资源/燃料解析、煤炭优先及替代燃料、明确指定燃料、现有燃料利用、预留原料、工艺冲突另选、续接许可和旧数量核算、64 产物、燃料耗尽/续补/上限、旧状态不重复加燃料、最后产物竞态、材料变化、工具失败、未知结果、回执恢复/去重、超时/取消、断线/换维度、调用预算、最终验证和 HTTP。
- Python 全量 `.venv/Scripts/python.exe -X utf8 -m unittest discover -s test`：**232 项通过**。
- Node 全量 `npm.cmd test`：**178 项通过**。
- Python 编译、PowerShell 脚本语法、SKILL.md 标识/描述与差异检查通过。
- 一个测试使用真实 Node HTTP、注册表/租约、实际 Mineflayer 熔炉插件与 prismarine 窗口，炉况、背包和加工时钟受控；确认只投一次原料/燃料，走原 taskId 导航、取出真实测试数据中的三铁锭。没有进入真实 Minecraft，没有请求付费模型。

### 游戏验收与限制

1. 三粗铁、一煤炭、附近普通炉：自动接近、投料、等待、收取，背包铁锭真实新增 3；原来已有铁锭不能减少本次目标。
2. 缺原料时不导航/投料；无可用燃料时记录原因。炉内已有足量燃料时可以利用，不重复投入；无煤有足量木炭/木板时使用真实替代燃料用量。
3. 最近炉子为其它工艺，附近另有空炉：跳过原炉，使用其它炉，不覆盖旧物品。
4. 默认跳过炉内已有原料/产品；-UseExisting 时允许同工艺队列和 64 铁锭整栈取出，核对既有和新增数量分别报告。重点验证单炉 64 件完整加工、炉内 10 件再新增 64 时按 54+10 分配，以及总容量不足时报告真实已投/未投数量。
5. 加工中缺燃料、输出满栈、背包容量不足、炉况被别人改变：正确续补/取出或失败，不重投原料，不无限等待。
6. 等待中发“停止”、取消、断线/换维度：后续工具停止，原料留炉，重连不恢复旧任务。回归你好/状态、移动、搜索、采集、合成和旧炉槽工具。

当前本次新增原料为 1～64，每炉总原料队列容量 64，优先填当前炉后分配剩余量；等待时间、每炉最多 150 轮轮询和调用预算仍有限。普通炉搜索为起点 16 格内，不探索/造炉/采矿/递归准备材料，不并行执行其它游戏任务；只支持 Node 已实现的普通熔炉配方/燃料。取产品仍是整栈，加工中须预留完整栈容量，未知燃烧属性可能导致等待到上限或无法确认燃料充足。自然语言自动选择 Skill 及 Minecraft 进度回复留待阶段 F。

### 同工艺续接队列修复验证

修复前已通过回归测试复现“炉内 2 粗铁 + 新增 7 粗铁”返回 NO_COMPATIBLE_FURNACE/QUEUE_LIMIT。修复后 Python 全部 236 项、Node 全部 179 项通过；新增覆盖续接 9 件、总队列 64 件边界、超容量不投料、弱燃料槽容量和超过 8 件队列熄火后的补燃料。Python 编译、PowerShell 语法及 git diff --check 通过。真实 Minecraft 的此次续接场景尚待用户验收；重启 Node/Python 后使用原 -Count 7 -UseExisting 命令复测，检查新投入原料仅 7 个、既有产物另计且最终实际入包。失败时脚本会额外打印各候选炉原因及队列数量。

### 数量上限统一 64 与按炉容量投料

此次修改文件：`agent/skills/smelt_item/{metadata.py,skill.py,SKILL.md,SOP.md}`、`agent/skills/models.py`、`scripts/test-smelt-skill.ps1`、`minecraft-bot/src/tools/crafting/{index.js,recipes.js}`、`agent/test/test_smelt_item.py`、`minecraft-bot/test/{execution.test.js,toolactions.test.js}`，以及根 README/AGENTS、Node README、本任务说明和 tools-guide。

熔炼原料、燃料、取出数量的单次上限统一为 64。Skill 保持 count 为本次新增原料总数，不擅自超出玩家要求；先填当前兼容炉，装满后仅把未投部分分配到其它炉。若所有可用炉均已检查仍有原料，明确报告失败及真实部分进度，已投材料不会回滚。弱燃料按槽容量分次补充，前炉未来续补量为其预留，不能重复承诺给下一炉。整栈默认等待与总预算见上表；旧显式工具序列的步骤时限不扩展，完整熔炼使用 Skill API。

最终 Python 全量 **242 项通过**，Node 全量 **180 项通过**；熔炼 Skill 共 **47 项**。新增/更新测试覆盖：64 件严格参数与预算、模拟经过 640 秒仍可完成、54+10 先填炉再分配、全部投料后再等待/取出、满炉换候选、总容量不足时保留已投/剩余量、弱燃料分次补充及跨炉预留、旧 start/status/take 的 64 件合同。真实 Node HTTP、注册表/租约、官方 Mineflayer 熔炉插件的受控集成测试也已升级为整栈 64 件，验证原料仅提交一次、产物实际进入模拟背包。Python 编译、PowerShell 语法及 git diff --check 通过；未连接真实 Minecraft。

游戏验收：重启 Node 和 Python。先准备空炉、64 粗铁、8 煤及足够背包空位，运行测试脚本 -Count 64，确认实际新增 64 铁锭。再用 -UseExisting：第一炉已有 10 粗铁、另有空炉，准备本次新增 64 粗铁及覆盖旧/新队列的足量燃料，确认按实时空位尽量填第一炉，再给第二炉投剩余量，最终核验合计产物。最后只留一座容量不足的炉，确认报告部分投料、未投原料仍在背包；停止/断线时无后续投料和重复操作。

代码与自动化已交付，新的熔炼 Skill 游戏验收仍待用户执行；前序子工具游戏测试通过不等于本组合流程已验收。

### 阶段 C 实际自动化结果

- Python 全量：152 项通过，其中新采集 Skill 22 项；已有搜索/执行器/聊天测试继续通过。
- Node.js 全量：156 项通过，其中新增采集来源查询 3 项，使用真实 1.21.4 注册数据核对圆石、粗铁来源。
- 真实 Node 进程 + HTTP 注册表/租约 + 原站位/挖掘/拾取工具的链路测试通过；游戏数据为受控模拟，未连接 Minecraft。
- Python 编译检查、PowerShell 测试脚本语法检查、Skill frontmatter 名称检查通过；未调用付费 LLM API。
