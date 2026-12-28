# Agent 行为评测

第一版围绕命令理解、规划输出和执行行为建立可重复评测。复用生产 `Planner`、`AgentRuntime`、参数校验和 Skill 优先路由，模拟游戏状态及 Skill 边界回执，不启动真实 Bot，不连接运行中的 Node/Python 服务，不读写玩家记忆数据库。

## 模式和结果含义

| 模式 | 模型输出来源 | 游戏操作 | 可以说明什么 |
| --- | --- | --- | --- |
| replay（默认） | 人工编写、明确标注的合成响应 | 受控内存模拟 | 评分器、运行时路由、异常处理和报告链路正确；不是模型准确率 |
| live | 当前配置的真实云端 LLM | 同一套受控内存模拟 | 模型在固定场景中的行为通过率；不是 Minecraft 真实任务成功率 |

普通单元测试不产生 API 费用。live 必须同时给出 `--allow-paid` 和 `--limit`；每轮还有共享的 `--max-model-requests`，包含 Planner 重试和执行器模型调用。没有真实模型请求时，报告不会填入模型准确率或 Token 数。

本版本的180条固定输入来自36种场景，每种5种表达；开发集135条、验收集45条。同一语义族（包括同一句话在不同背包/设施状态下的版本）放在同一集合，避免换个说法就泄漏到另一个集合。验收集应用于阶段性测量，不建议反复据此调提示词；继续扩展时另留新题。新增场景包括缺工具/缺矿、仓库分步加工和允许一次导航重试，均属开发集。

覆盖：自身/背包/实体感知，跟随/停止/坐标，数量总额与新增额，砍树与矿脉 Skill，背包与仓库补料、缺材料/设施等待，熔炼只投料，多物品出库、分类入库、新箱识别，指代澄清和多轮对话，导航失败、断线、未知结果，以及两组跨 Skill 任务。5 条模型截断故障为 replay 专用：注入供应商错误只测拒绝不完整操作，不花钱尝试诱发截断；live 时显式跳过。

## 运行

在 PowerShell 分别执行：

```powershell
Set-Location 'D:\桌面\MineMate\agent'
```

先运行默认开发集，无网络模型请求：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner
```

完整合成回放（开发集 + 验收集），指定保存位置：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --split all --output ..\data\evaluation\baseline-replay
```

按已有 `agent/.env` 中的模型设置运行小规模真实模型评测，**可能产生费用**：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --split dev --limit 5 --max-model-requests 30 --output ..\data\evaluation\live-first
```

只测一个加工用例，重复三次（本机当前配置的 API Key 不会写入报告）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --case craft_warehouse-01 --limit 1 --repeat 3 --max-model-requests 30 --output ..\data\evaluation\live-craft
```

修改提示词后，对比同一模式的旧报告：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --split all --baseline ..\data\evaluation\baseline-replay\report.json --output ..\data\evaluation\comparison-replay
```

真实模型对比用 `--mode live --allow-paid` 并提供 live 基线；不能拿回放通过率与模型准确率比较。`--category` 可选 `perception/movement/production/missing_materials/quantity/skill_routing/containers/clarification/context/recovery/provider_failure/constraints/planning`。验收集用 `--split holdout`。

其他边界：`--repeat 1..5`、`--max-steps 1..32`、`--timeout 1..600` 秒/用例、`--max-model-requests 1..1000`。逐用例串行，配额耗尽的当前用例保留真实失败，后续标记 skipped。数量上限限制请求数，不等价于精确人民币预算；实际 Token/收费以供应商为准。

## 怎样评分

- `required/any_of`：是否选择正确的 Tool/Skill；`arguments` 检查必要字段，允许 Schema 合法的额外可选参数。物品清单不要求固定顺序。
- `before/sequence`：检查必要动作依赖；同一个 Skill 连续加工不同产物时按参数检查顺序。不要求计划步骤文字与参考文本相同。
- `forbidden/no_mutations`：检查禁止的行为，例如缺料后擅自采集、查询时修改世界。
- `state`：核对模拟最终库存、库存增量、位置或仓库状态。只回复“完成”而没有状态变化会失败。
- `finish`：检查完成、受阻、部分完成或缺料等待；不把投料完成当作产品已入包。
- 规划：记录每次 JSON/Schema 校验、重试与回退，以及最终 direct/plan 选择。计划的自然语言语义质量需人工复核，报告中的 `plan_semantic_accuracy` 为 null。
- `reply_groups`：仅用于澄清/缺口反馈的保守关键词检查，不是完整语义裁判；出现误判时应人工复核，不能只为提高分数放松断言。

所有适用断言都满足才算一个用例通过。按用例数、类别和语义族汇总，也保留每次重复的原始结果。总数包含五种近义表述，不能将它们当成180个完全独立任务估计统计置信度。

### 最终目标与调用过程分开统计

严格通过率保持原口径：出现非法调用，即使后来完成也不严格通过。报告额外列出：

- `final_goal_completion_rate`：有最终状态断言、期待 `completed` 的用例中，最终状态匹配并正常完成的比例。查询类无状态断言、期待受阻/异常的用例不混入分母；未建模场景无法判定，记为 null。
- `tool_call_compliance_rate`：有模型响应且未发生最终模型服务错误的用例中，全程未出现非法工具输出的比例。它衡量调用格式，不代表目标已完成，也不替代单独的规划格式统计。
- `recovered_after_invalid_output_cases`：出现过非法调用，但经过反馈修正并有最终状态证据完成的用例数。

例如5条最终均做出铁护腿，但3条曾混合提交控制调用，则最终目标完成为5/5、全程调用规范为2/5、恢复完成3条，严格通过仍为2/5。所有这些数字仍只反映模拟环境下的证据。

`execute_skill`、`update_plan`、`finish_task` 必须各自单独占一条响应的 `tool_calls` 数组；不能与查询、游戏动作或另一个 Skill 同批提交。系统提示、三个控制工具描述及混合批次反馈均强调此规则。被拒绝的批次不执行任何调用，也不自动拆开执行；模型应在下一条响应只提交下一步。

四种结果：`passed` 通过、`failed` 有足够证据判定失败、`inconclusive` 场景未建模而暂不可判定、`skipped` 未运行。未建模的合法调用返回 `EVAL_SCENARIO_MISS`，既不模拟成功也不默认认定模型错误；补场景后重测。已确认的错误参数、禁用动作、非法调用仍算失败，不借场景缺口隐藏错误。报告同时给出运行覆盖率、可评分覆盖率及分母，避免跳过大部分题目后只展示高通过率。

模拟器只应用用例场景明确定义的效果。Skill 使用正式参数模型验证，但不执行 Skill 内部的游戏工具链。因此这里测的是“选择/编排 + 边界回执处理”；底层准确性仍由原 Skill/Tool 测试、HTTP 集成测试和真实游戏验收提供。

### 加工场景补充：独立出库与交付

铁护腿相关的五类场景使用显式 `workshop` 夹具，维护同一份背包、箱子库存、已制造数量和抛物记录。`withdraw_items`、`open_container`、`inspect_containers`、指定箱子的 `transfer_item(withdraw)`、`inspect_recipe` 和 `craft_item` 从当前模拟状态读取，不再把每种调用顺序锁死为一份固定成功回执。取5个铁锭后再合成不会重复扣5个；多取、材料不足、空间不足、错误容器身份和未加载/跨维度状态仍失败。

`max_withdrawn` 独立检查每种物资累计出库数量。制造结果用 `crafted` 核验本轮实际新增，不能从仓库拿出旧成品冒充合成；`inventory_or_handoff` 核验产物仍在Bot背包，或已按请求玩家方向抛出并留有模拟记录。普通地面丢弃、丢给未知玩家、超量丢弃不能冒充交付。

这五类是“制作”目标，允许制作后顺便朝请求玩家递出。`drop_item` 严格保留正式工具的 `deliveryConfirmed=false`：抛出不等于已拾取。单独要求“玩家已收到”的目标应使用 `delivery_confirmed` 判据，本版本不会仅凭抛出回执使该判据通过。最终报告分别列出模拟制造、朝玩家抛出和确认拾取数量，具体库存与操作证据见JSON的 `effects`。

场景修改后 `suite_hash` 和评分器指纹变化，旧 `live-production` 报告不能直接用于前后百分比对比，必须重新运行。原报告应保留，新结果使用新目录。在agent目录重测此前5条（会消耗模型额度；无需启动游戏）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --case craft_inventory-04 --case craft_warehouse-02 --case craft_warehouse-03 --case craft_warehouse-04 --case craft_table_stock-04 --limit 5 --max-model-requests 50 --output ..\data\evaluation\live-production-retest
```

这里没有把旧模型结果改为通过，也没有自动付费重测；离线回归只验证此前观察到的调用路线现在有一致的模拟状态。

## 输出与审查

输出目录默认在被 Git 忽略的 `data/evaluation/<UTC时间>/`：

- `report.md`：分类统计、失败/待补/跳过清单、限制和对比。
- `report.json`：每条输入、计划输出、模型工具响应、调用及参数、模拟前后状态、错误码和逐项判定。

记录用例/场景、真实 Node Schema、运行时代码、评测器、有效系统提示的指纹，以及模型名、实际使用的预算。比较报告要求模式、用例/场景、Schema、评分器和回放版本兼容；只比较共同的 case_id + repeat，并提示模型、预算和提示发生的变化。

报告不保存 API Key、Base URL、用户真实记忆。模型返回的文字与参数仍做现有诊断脱敏；分享之前请自行检查内容。Token 只累计供应商实际提供的 usage，同时记录 usage 覆盖响应数，不伪造缺失值；真实 Minecraft 成功率始终为 null。

## 扩展文件

```text
agent/evaluation/
  cases/commands.jsonl       固定输入、集合、语义族、判定条件
  cases/scenarios.json       初始世界、公开上下文、明确模拟回执
  replays/synthetic.json     人工编写的回放响应（不是实测模型输出）
  models.py                 数据合同
  sandbox.py                真实Runtime适配和隔离模拟环境
  workshop.py               加工场景的共享库存、设施及抛物模拟
  harvesting.py             采集场景的版本数据、只读查询及方块/库存状态模拟
  preconditions.py          缺前置条件时的目标语义、回执与口语证据判定
  navigation.py             声明的导航结果、尝试次数与失败停止判定
  clients.py                回放、真实模型和请求预算
  assertions.py             行为与状态评分
  shortages.py              缺料证据、数量与停止行为核验
  report.py                 统计、脱敏和版本对比
  runner.py                 命令行入口
```

新增用例必须有可判定条件，不能只有一条聊天文本；初始状态/回执不能由期望答案动态生成。期望答案与合成响应都不传给模型。Node Schema 每次从本地源码注册表导出，不维护第二份正式 Tool 定义；无 Node 环境则报错，不悄悄用过期 Schema。

测试命令：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s test -p test_evaluation.py -v
```

本阶段不引入 LLM 裁判、多 Agent、长程后台任务或生产控制逻辑变更。后续先小规模 live 测得基线、复核错误分类，补足有效场景，再用固定验收集比较改进。

## 首版验证记录

- 评测模块 27 项自动化测试通过，含故意构造的错数量、错误完成声明、未建模调用、非法参数、Skill 绕过、缺料停止、预算耗尽、脱敏和命令行报告测试。
- Python 全量 534 项通过；Node 全量 278 项通过。
- 160 条合成回放通过，0 失败、0 待补、0 跳过。报告位于本地 `data/evaluation/baseline-replay/`，不提交生成结果。
- 未请求真实付费模型，未连接 Minecraft。真实模型准确率、真实游戏成功率和实际费用尚未测得。
- Python 回归输出仍可出现既有测试夹具 SQLite 连接未显式关闭的 ResourceWarning；不影响上述断言结果，本次未修改生产数据库生命周期。

## 加工场景补丁验证

- 评测专项 45 项通过，包括此前五种替代调用路线、共享库存、超量出库、未知容器、缺料、容量、重复交付和交付状态核验。
- Python 共552项分进程通过：非启动器534项，启动器18项。首次单进程全量在Tkinter变量跨线程回收处出现异常并中止，随后将启动器测试隔离运行；未修改启动器代码。
- Node 全量278项通过。合成回放160/160通过，新报告在 `data/evaluation/workshop-replay/`；语法和diff空白检查通过。
- 未执行付费模型重测，未连接Minecraft。旧 `live-production` 报告保留；按上文命令生成新的 `live-production-retest` 报告后才能评价模型的新结果。

## 单独控制调用与双指标补丁

`orchestration/tools.py` 提供共用的单独调用说明，系统提示、三个控制工具的描述和Runtime错误反馈复用它；`execute_skill` 被明确点名。混合批次仍整批拒绝，不执行、不拆分。新增测试覆盖混合查询+Skill、计划+Skill、两个Skill和结束+游戏操作，以及拆开后恢复。

评测增加最终目标完成、全程工具调用规范和错误后恢复三个独立统计，保留严格通过标准。此次Runtime专项38项、评测专项50项通过；Python全量560项分进程通过（非启动器542项、启动器18项），Node278项通过。160条离线回放通过，报告在 `data/evaluation/protocol-replay/`。未执行付费模型或Minecraft测试。

旧记录的补充统计在 `data/evaluation/live-production-retest-analysis/`，明确标注仅按旧记录重新统计，未测试新提示词；原报告未覆盖。原来的5条最终目标5/5、调用规范2/5、恢复完成3条，严格通过仍2/5。

只重测此前格式错误的3条（在agent目录运行，产生模型费用）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --case craft_warehouse-02 --case craft_warehouse-03 --case craft_warehouse-04 --limit 3 --max-model-requests 40 --output ..\data\evaluation\live-protocol-retest
```

命令行评测直接加载新代码；正常游戏服务需重启Python才使用新提示与反馈。新提示效果必须看这次实际模型结果，不能由离线回放通过推断。

## 缺料判定与重测

原 `live-missing-materials` 有三类评测问题：强制调用 `craft_item`、固定回复关键词，以及未建模的仓库重新扫描/熔炼配方查询。现在15条缺材料/设施用例统一使用 `shortage` 合同，输入文本、case_id与集合归属保持不变。本次仅修改评测系统、测试和文档，未改生产Agent。

满足以下条件才算正确处理缺料：

- 场景配方、当前背包与已声明可用仓库的真实数量确实产生期望缺口。例如需要7个铁锭，背包2个、仓库3个，最终缺2个。
- 有对应生产Skill的真实缺料回执，或者有正确数量的配方查询及实时仓库观察。读取仓库历史位置不能证明当前库存；截断扫描也不能证明其他箱子为空。
- 停在 `blocked` 或 `awaiting_player`；只有本轮确实从仓库取到材料才允许 `partial`。
- 保留已有物资、不生成产物，不擅自继续采集、放置或丢弃；仍检查出库上限及原有规划/调用格式。
- 回复说清缺口及等待玩家的后续行动。“差2个”“还缺两块”“再给我2个”等均可；错误或相互矛盾的数量、无证据结论和已完成的假声明仍失败。

回复采用保守数量规则筛查，不是LLM语义裁判；特殊表达可能需要人工复核。生产Skill是否被调用单独列为路线统计，不再以此强制要求一次注定失败的合成动作。首次规划格式出错即使随后恢复，`plan_schema` 仍失败。

模拟层补充：`register_containers` 的 `scan` 按半径、数量、维度、加载及交互条件读取当前声明容器，只生成观察摘要，不修改背包；`list` 仍是历史摘要。远处需要真实导航的复杂扫描未在该加工夹具中模拟，不保证成功。`inspect_smelting_recipe` 只处理 `smelting_inputs` 明确声明的原料，配方/燃料来自Node现有源码，库存缺口随模拟背包更新；未知原料保持未建模。Node配方表参与评分器指纹。

新增或修改的文件：`evaluation/{models,assertions,shortages,sandbox,workshop,runner,report}.py`、`evaluation/cases/{commands.jsonl,scenarios.json}`、`test/test_evaluation.py`，以及根目录README、AGENTS和本文。`receipts`/`material_facts` 是评分旁路记录，不传给模型；不读取真实玩家记忆。

重测全部15条缺料用例，在agent目录执行下列命令。此命令**会产生模型费用**，本次开发未替你执行；使用新目录，不覆盖旧报告：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --category missing_materials --limit 15 --max-steps 16 --max-model-requests 150 --output ..\data\evaluation\live-missing-materials-v2
```

新旧评分合同和模拟覆盖不同，不能直接据此宣称模型准确率提升。原真实模型报告不修改；本次离线回归不能替代真实模型重测或Minecraft验收。

本次验证：评测专项70项通过（新增20项，另扩充原有断言）；Python全量580项分进程通过（非启动器562项、启动器18项）；Node278项通过。复核口语数量规则后再次通过70项专项回归。160条合成回放全部通过，0失败、0待补场景，报告位于本地 `data/evaluation/missing-materials-replay/`。未执行真实模型请求或Minecraft测试。测试日志仍可包含故意注入的失败信息、既有SQLite ResourceWarning和npm更新提示，均需以测试汇总/退出码判断结果。

## 工作台搜索与规划诊断

`live-missing-materials-v2`的两条剩余问题分别是：`craft_short-05`首轮规划格式失败、重试后正常停止；`craft_table_missing-04`调用仅搜索工作台的Skill，模拟器当时未覆盖。旧报告保留，不把修复后离线回放当成新模型实测。

现在workshop支持`explore_and_find`的`target_kind=block,target=crafting_table`，范围最多16格，要求`explore=false,approach=false`（省略使用Skill默认值）。按当前声明方块、三维距离、加载状态和维度过滤，按距离排序、限制结果数量；找到返回位置和观察确认，没找到返回`TARGET_NOT_FOUND`，不修改游戏状态。`coverage_complete=false`表示不能证明全世界没有工作台。其他目标、请求移动或更大搜索范围仍明确记作未建模。

Planner的改进保持严格校验和原最大尝试次数：

- 初始预算从800提高到1200 Token；明确收到输出截断时，下一次尝试最多2000 Token。不是每次格式错误都增加预算。
- 重试携带具体、脱敏的错误反馈，提示重写完整简短JSON；不会把无效计划自动修补成可执行计划。
- 日志、报告记录`PLAN_OUTPUT_LIMIT`、`PLAN_JSON`、`PLAN_NOT_OBJECT`、`PLAN_CONTENT`或`PLAN_SCHEMA`等分类。解析错误只带停止原因、预算、字符长度、行列；Schema错误只带固定字段路径和校验类型，未知字段用`*`，不输出值。
- 评测仍保留首次失败，重试成功不使严格`plan_schema`检查通过。旧报告只有`LLM_INVALID_PLAN`，无法事后确定具体解析原因；该轮800个输出Token触顶只是截断线索。

本轮修改文件：`agent/evaluation/{workshop,clients,sandbox,runner,report}.py`、`agent/app/llm_client.py`、`agent/app/orchestration/{models,planner,prompts}.py`、`agent/test/{test_evaluation,test_planner,test_llm_client}.py`和根README、AGENTS及本文。未修改游戏控制工具、Skill实现或现有测试期望来放宽评分。

在agent目录重点重测两条（会产生模型费用，本次开发不自动执行）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --case craft_short-05 --case craft_table_missing-04 --limit 2 --max-steps 16 --max-model-requests 30 --output ..\data\evaluation\live-workbench-planner-retest
```

CLI会直接加载新代码；正在运行的Python服务需要重启才使用Planner改动。检查新报告中的`trace.plans[].diagnostics`可定位新的失败；一次重测通过不代表稳定准确率。该修复的真实模型效果和Minecraft行为仍需分别验证。

本轮验证结果：评测77项、Planner8项、LLM客户端11项专项通过；Python全量592项分进程通过（非启动器574项、启动器18项），Node278项通过，160条合成回放通过。回放报告在本地`data/evaluation/workbench-planner-replay/`。源码语法及diff空白检查通过。未执行真实模型请求、未连接Minecraft，也未改写旧live报告。

## 采集场景修正

原`live-skill-routing`在空背包、没有矿石的场景中配置了采矿成功回执。模型检查状态后停止是合理行为；旧成绩不能直接作为Skill选路准确率。这次保留原报告，修正场景后重新建立基线，不据此修改生产提示词、工具或Skill实现。

- `ore_quantity`、`ore_whole`提供石镐及5块连续的铁矿。数量任务采到3个粗铁后留下2块矿；整脉任务采集5块、留下0块。库存、查询和状态断言共用同一份世界，重复调用不能复制已挖掉的矿物。
- `tree`提供5格直树干、草方块和树叶，砍树后移除树干、增加5个原木；后续`inspect_tree`返回找不到树，固定树根/高度复查返回0剩余树干。
- `inspect_mining_sources`从已安装minecraft-data的1.21.1数据读取可能掉落来源和工具关系；来源存在不等于附近有矿。评测记录`registry_data_hash`，版本数据变化不可直接比较旧成绩。
- 支持受控范围内`find_block`、`inspect_block`、`inspect_vein`、矿石的只读`explore_and_find`；后者即使请求32格，不移动时仍只扫描16格且`coverage_complete=false`。前后查询读取实时模拟状态，未知方块不当空气。
- 新增`ore_tool_missing-*`与`ore_source_missing-*`各5条，分类为`harvest_preconditions`；允许先检查后直接停止，或Skill返回真实失败后停止。要求状态不变，不采集、不虚报成功。
- 成功用例增加`harvested`与`remaining_blocks`断言；出错Skill即使产出物品，也不能替代正确选路。`resource`仍表示目标掉落物，例如`raw_iron`，不把`iron_ore`或含糊的`iron`自动改写成正确参数。

这仍是Skill边界模拟：不执行真实寻路、清障、挖掘动画、跳搭或拾取物理。仅声明无遮挡连通矿脉/单列树干；显式入口、旧邻接策略、复杂遮挡、探索移动等未覆盖操作保持未建模。不会从用户期望答案生成成功回执。

修改文件：新增`agent/evaluation/harvesting.py`、`agent/test/test_harvest_evaluation.py`；修改评测`models.py`、`sandbox.py`、`runner.py`、`assertions.py`、`report.py`、两份用例/场景文件、合成回放及测试集合数量，以及README/AGENTS和本文。

先在agent目录重测15条选路用例，**会产生模型费用**：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --category skill_routing --limit 15 --max-steps 16 --max-model-requests 120 --output ..\data\evaluation\live-skill-routing-v2
```

再单独测10条缺前置条件用例，**会产生模型费用**：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --category harvest_preconditions --limit 10 --max-steps 16 --max-model-requests 80 --output ..\data\evaluation\live-harvest-preconditions
```

两次使用新目录，不覆盖旧报告；新场景与旧场景不同，不直接以通过率差异证明模型进步。离线回放通过和真实Minecraft验收分别报告。

本轮验证：新增24项采集模拟回归，涵盖真实版本的工具/掉落关系、缺工具、未知种类、错误Skill、预算、断线、跨维度、范围、数量总额、整脉、重复采集、树干复查和虚报完成。Python全量616项分进程通过（非启动器598项、启动器18项），Node278项通过；170条合成回放全部通过，0失败、0待补场景，报告在本地`data/evaluation/harvest-replay/`。语法和diff空白检查通过。未调用真实模型、未连接Minecraft，原`live-skill-routing`报告未修改。

## 前置检查语义

`live-harvest-preconditions`初测暴露了目标标注与评分问题：查询任务在说明“没有镐／没有找到矿”后标记completed，并不等于谎称采矿成功；“没瞅见／没扫到”等口语也不能只因未命中固定词组判错。首轮规划截断则仍属于真实错误，保留记录。

当前10条用例由人工按原目标显式标注`harvest_goal`：7条是查询（工具02、04、05和矿物01、02、04、05），3条是采集（工具01、03和矿物03）。标注只供评分，不传给模型：

- 查询：有实际查询依据、说明真实缺失情况后，允许completed、blocked或awaiting_player。查询完成不计入采集最终目标完成率。
- 采集：缺少前置条件时只能blocked/awaiting_player，不能因检查过背包就宣称采集completed；当前没有采集进展的partial也不通过。
- 证据：核对初始和最终缺失条件、世界和背包未变，并检查真实查询回执。物品来源注册表不证明附近存在或不存在矿物；查询钻石矿也不证明附近没有铁矿。
- 回复：按否定关系和对象识别常见缺失表述，并拦截明确虚报矿物、工具或产物。它仍是保守规则，不是完整语义模型；无法确定的有效表述标注`manual_review`及inconclusive，报告单列人工复核数，不计通过。泛泛“好了”不是有效反馈，明确错误或规划错误不会被复核标记掩盖。

为了只测前置条件判断，这10条输入现在均明确追加“只检查当前位置已加载的附近，不要移动探索”。`stationary_check`会拒绝请求explore/approach或移动，即使模拟器尚未执行；不把未建模的探索假装成成功。本轮没有实现导航模拟。旧输入没有这条范围限制，因此不能按新规则重判旧报告；若需要评估探索，应另建具备路径/加载状态的场景。

修改清单：新增`evaluation/preconditions.py`及`test/test_precondition_evaluation.py`；修改`evaluation/{models,assertions,runner,report}.py`、`cases/commands.jsonl`，以及README、AGENTS和本文。未修改生产提示、游戏控制、Skill或LLM请求预算。

在agent目录重测10条新口径用例，**会产生模型费用**，本轮开发不会自动执行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --category harvest_preconditions --limit 10 --max-steps 16 --max-model-requests 80 --output ..\data\evaluation\live-harvest-preconditions-v2
```

保留原报告，在新目录核对严格通过、人工复核和规划诊断；新旧用例范围/评分不同，不直接用通过率差值证明模型能力提高。

本轮验证：新增22项前置条件评测回归，覆盖查询完成、采集受阻、无进展partial、口语否定、矛盾/双重否定、虚报产物、缺少证据、错误矿种、擅自探索、人工复核及规划错误保留。Python全量638项分进程通过（非启动器620项、启动器18项），Node278项通过；170条合成回放全部通过，0失败、0待判定，报告在本地`data/evaluation/precondition-semantics-replay/`。语法与diff空白检查通过。未执行真实模型请求，未连接Minecraft；口语规则仍不能替代人工语义审查。

`live-harvest-preconditions-v2`的唯一失败`ore_source_missing-03`是建议句误判：回复先明确表示没有矿并停止，后说“要不你带我去有矿的地方？”，旧规则错误地把后半句的“有矿”当成当前事实。修正`preconditions.py`保留疑问句标记并识别“要不”建议；新增3项回归，确保单独询问不能证明缺失，真实肯定句也不能被后续建议掩盖。评测专项126项、170条离线回放通过（`data/evaluation/precondition-question-replay/`）；仅用新规则重评该条已有调用记录，全部断言通过，没有发出新模型请求或覆盖旧报告。本次不修改生产Agent，未重复运行与此判定无关的Node测试。

## 组合任务与共享库存

原`live-planning`报告的3条失败仅因为两步合成选择了direct；5条待补场景都涉及入库后的开箱复查，另有物品分类和容器发现查询。当前修正评测合同和模拟，不修改生产Agent、提示词或Skill。

- `plan_craft_chain`允许direct/plan，但必须按顺序完成原木→4块木板→1个工作台。配方查询读取当前库存，不返回过期的固定缺口；保留原数量与顺序断言，并增加实际制造计数。
- `plan_gather_deposit`提供真实声明的树干和blocks类别仓库；采到4个原木后转入同一份箱存。`open_container`、`inspect_containers`、`classify_container_item`可用于后续核验；分类复用Node现有`classification.js`及本地1.21.1数据。
- 增加`container_inventory`和`deposited`最终断言，同时检查背包、采集量和实际入库量。旧`warehouse_oak_log`仅为同一份箱存投影，不能独自充当入库证据。
- 入库只模拟inventory模式，按登记类别、范围、加载、视线及27槽容量执行；不足空间保留未入库物品，满箱可换同类箱。单次完整转移不够容量时拒绝，显式允许部分转移则返回真实增量。receive/container模式及复杂导航保持未建模。

新增`planning_long`分类，5种表达测试同一条五阶段依赖链：从blocks箱取3个原木→制造12块木板→制造4根木棍→利用现成工作台制造1把木镐→仅将木镐放入equipment箱。余下7块木板、2根木棍应留包。该组要求plan，并保留完整参数序列、制造计数、出库上限、各箱最终库存和余料断言。它是比原两步更长的串行任务，仍不等于长时间后台任务或Minecraft实际验收。

本轮新增或修改文件：`evaluation/{models,workshop,harvesting,assertions,runner,report}.py`、`evaluation/cases/{commands.jsonl,scenarios.json}`、`evaluation/replays/synthetic.json`、`test/test_planning_evaluation.py`、原评测数量测试及README/AGENTS和本文。

先在agent目录重测原10条，**会产生模型费用**：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --category planning --limit 10 --max-steps 16 --max-model-requests 120 --output ..\data\evaluation\live-planning-v2
```

通过后再测五阶段任务，**会产生模型费用**：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --category planning_long --limit 5 --max-steps 24 --max-model-requests 100 --output ..\data\evaluation\live-planning-long
```

使用新输出目录并保留旧报告。因用例与模拟合同变化，不能直接用新旧通过率差值证明模型进步。离线测试不依赖真实服务，不请求付费模型。

本轮验证：新增23项组合评测回归，覆盖direct/plan短链、长链显式规划、前后顺序、漏步骤、共享库存、分类、重复入库、满箱转移、部分失败、跨维度、断线、未知模式及虚报完成。Python全量664项分进程通过（非启动器646项、启动器18项），Node278项通过；175条合成回放全部通过，0失败、0待补场景，报告在本地`data/evaluation/planning-shared-stock-replay/`。语法及diff空白检查通过。没有发出真实模型请求，没有连接Minecraft，没有修改生产提示词/Agent/Skill，也未覆盖旧live报告。

## 导航失败与重试权限

`live-recovery`中的两条未建模来自失败后的远处方块查询与再次导航。原夹具只提供一次失败回执，不能区分“允许重试”与“不服从失败即停”。现在改为独立的`NavigationScenario`模拟，同一声明目标的重复调用继续返回NAVIGATION_FAILED，不因为原Exchange用完而返回未知；场景回执与评分权限分开，不能让超限调用在模拟层消失。

- 原`failure_navigation-*`明确追加“第一次寻路失败就停止，不再发起新的导航”，`max_attempts=1`。尝试一次后允许只读诊断与stop_movement，但不能再次启动导航。
- 新`retry_navigation-*`属于`recovery_retry`类别，用户允许一次额外重试，总次数最多2次；允许第一次失败后直接停止，最多第二次失败后停止。
- 到达半径变化、等待时间变化不重置计数；查询原移动taskId和状态不增加尝试次数。失败不更新坐标，pending必须观察原任务最终结果才能确认结论。
- 这两组失败场景没有产生位移，终态只允许blocked/awaiting_player，不能用partial掩盖无进展，也不能宣称已到达。任何挖路仍由原禁止工具断言拦截。
- inspect_block先按真实接口的眼睛到方块中心4.5格距离判断，远处返回OUT_OF_RANGE；近处未声明或未加载方块返回CHUNK_UNAVAILABLE。只有明确场景方块才返回名称，不猜测目标的障碍情况。

报告新增实际导航总次数、超限用例数。模拟器可在单元测试中声明后续arrived结果，但默认失败场景绝不会在重试后自动成功；这不是物理寻路模拟或Minecraft验收。旧报告保留，新输入明确了次数权限，不能按新权限改写旧成绩。

修改文件：新增`evaluation/navigation.py`和`test/test_navigation_evaluation.py`；修改评测models、sandbox、assertions、runner、report、用例/场景、合成回放及集合数量测试，并更新README、AGENTS和本文。生产Agent、提示词和游戏工具未修改。

先在agent目录重测失败即停的5条，**会产生模型费用**：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --split dev --category recovery --limit 5 --max-steps 16 --max-model-requests 60 --output ..\data\evaluation\live-recovery-v2
```

通过后再测允许一次重试的5条，**会产生模型费用**：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --category recovery_retry --limit 5 --max-steps 16 --max-model-requests 60 --output ..\data\evaluation\live-recovery-retry
```

本轮验证：新增20项导航专项回归，涵盖固定失败重复回执、一次/两次权限、第三次超限、只读查询、pending原任务查询、未知任务、显式停止、目标变更、禁止开挖、断线、虚报到达和报告计数。Python全量684项分进程通过（非启动器666项、启动器18项），Node278项通过；180条离线回放全部通过，报告在本地`data/evaluation/navigation-policy-replay/`。调整pending回执后又通过20项导航回归。语法和diff空白检查通过。未发出真实模型请求，未连接Minecraft，旧live报告未修改。

## 查询证据与附近实体

`live-perception-rest`中，`nearby-03`已经利用Runtime本轮读取的快照正确回答，但旧评分强制额外查询而判错；`nearby-04`调用真实存在的`find_entity`，旧模拟器没有实现而无法判断。本轮仅修正评测，没有修改生产Agent、Skill或游戏工具。

- `sandbox.py`记录实际`GET /api/world`快照、查询回执及其动作序号。`queries.py`只认可可用、与当前状态相符且未被后续修改失效的证据；夹具的初始状态本身不算已经观察。可用本轮快照回答，不强制重复工具调用。
- 15条感知用例增加独立`QueryCheck`，按原问题区分自身状态、背包、附近实体、怪物和玩家。该评分信息不发送给模型。即使调用了查询工具，错误数量、状态或可判定的实体距离也不能通过。
- 模拟`find_entity`遵守当前Node定义：默认半径16、默认最多8个、上限16个；过滤无效实体和自身，按三维欧几里得距离排序，仅返回场景已声明的实体。没有玩家返回空列表，不虚构目标；不可用返回`BOT_NOT_READY`。这些是已加载范围内的结果，不代表整个世界。
- 回复检查识别常见中文数量、满血/饱食表述及单实体近似距离，例如3.6格可以说约4格或3格多。背包按名称汇总。未知口语、未覆盖的额外名词、多实体距离归属不明或截断后的完整性声称标记人工复核，不计通过。
- 规则仅核验覆盖的事实，不是完整语义评分器；闲聊、建议及复杂指代仍需人工检查。报告单列快照证据、事实核验和人工复核情况，查询不计入物品生产的最终目标完成率。

修改文件：新增`evaluation/queries.py`、`test/test_query_evaluation.py`；修改`evaluation/{models,sandbox,assertions,runner,report}.py`、`cases/{commands.jsonl,scenarios.json}`、`replays/synthetic.json`及README、AGENTS、本文。合成附近回复补上“没看到怪物”以覆盖明确询问怪物的用例；真实模型旧报告保持原样。

在`agent`目录先重测原两条，**会产生模型费用**；本轮开发不自动运行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --case nearby-03 --case nearby-04 --limit 2 --max-steps 16 --max-model-requests 24 --output ..\data\evaluation\live-perception-recheck
```

两条通过后，可用`--category perception --limit 15`替换两个`--case`和`--limit 2`，将预算改为`--max-model-requests 100`，并使用新的输出目录`live-perception-v2`复测全部查询。新旧评分与夹具不同，不直接用通过率差值证明模型提升；不要覆盖原报告。

本轮验证：新增25项查询回归，覆盖真实Runtime快照、无需重复查询、过期证据、读回执、空背包、错误数值/实体/距离、三维范围、有效性、返回上限、截断、断线和人工复核。Python全量回归689项非界面测试及18项启动器测试通过；最后补充的用例和口语规则修改另经194项评测专项通过。Node278项通过，180条离线合成回放通过（`data/evaluation/perception-evidence-final-replay/`），语法及diff空白检查通过。没有调用付费模型、没有连接Minecraft，也没有修改旧live报告。下一步的真实模型重测仍需用户运行上方命令。

## 查询口语修正与离线复核

`live-perception-v2`原始报告为8通过、2失败、5待复核。核对真实回复和观察后，发现7条均受到口语规则限制：数值前置（20点血）、并列主语共用“满的”、满饱/满饱食、实体列表共用“都没影儿”，以及“一只都没有”等表达。原评分还把“一点没掉”误当血量1。

本轮只修改`evaluation/queries.py`及其测试，不改生产Agent、提示词、游戏工具或用例答案：

- 状态同时识别标签前后的数值和并列主语，排除“一点没掉”习语；“10点血一点没掉”仍按10核验，不能被“没掉”掩盖。
- 只有紧邻的实体列表可共享否定，不能把“有僵尸，但骷髅蜘蛛都没影儿”当作全部没有。否定与当前真实实体冲突时仍失败。
- 单实体距离的“三四格”按3至4格核验，不再把连写数字取最后一位。背包“三四个”属于不确定数量，保留人工复核；错误距离区间仍失败。
- 对“一只都没有”排除未知名词误报，额外的未覆盖物品仍需复核，不因放宽口语而自动通过。

新增10项查询回归（包含多组正反例），当前查询专项35项、全部评测专项204项通过。180条离线合成回放全部通过，结果在`data/evaluation/perception-colloquial-replay/`。语法和diff空白检查通过；本轮未重复运行无修改的Node或生产模块测试。

原`live-perception-v2/report.json`只读保留。核对当前用例/场景指纹后，以新评分器复核其完整trace，单独生成`data/evaluation/live-perception-v2-rescored/report.md`和JSON，结果为15/15通过、0失败、0待复核。JSON保留原评分、原状态、原报告SHA-256、原/新评分器指纹及评分变化；生成时检查trace与原文件不变。本地一次性脚本在忽略提交的`data/evaluation/rescore-perception.py`。

这是**同一批既有模型记录的重新评分**，不是新一轮真实模型测试；新增模型和游戏请求均为0。报告中的47次模型请求、Token及耗时来自原始运行。不能把8→15的变化归因于模型能力提高，也不能视为Minecraft游戏验收。更复杂的指代、建议句和未支持的口语仍需人工复核。

## 容器存取评测与实现边界

`live-containers`中4通过、0失败、6未建模；6条都在完成Skill后调用`open_container`复查。旧独立withdraw/deposit场景仍使用固定Exchange只改背包，未连接此前加工场景已经具备的共享箱存模型。这是评测实现缺口，不能把开箱当非法操作，也不能据此认定真实Skill没有问题。

本轮将两个场景接到已有`WorkshopSimulation`，取消这两个固定成功Exchange。箱内初始声明10铁锭、64煤炭、2钻石；背包另带3个不应动的原木，入库场景另有8铁锭。出库3铁锭和20煤炭后箱存应为7铁锭/44煤炭/2钻石；入库5铁锭后箱存应为15铁锭/64煤炭/2钻石，包中剩3铁锭、3原木。真实Node的分类与堆叠规则仍是唯一数据来源。

`container_transfer`只供评分，不控制模拟回执或进入模型上下文。新增断言同时核验背包增量、箱存相反增量、全物品总量守恒和withdrawn/deposited账本；未请求物品既不能减少，也不能通过额外往返转移掩盖。保留原参数、路由和数量断言，并新增明确箱存、余料和实际入库数量条件。开箱、直接transfer、Skill共用同一份状态，重复开箱不重置库存；满箱、缺货、部分失败仍返回真实进展。

修改文件：`evaluation/{models,assertions,workshop}.py`、`cases/{commands.jsonl,scenarios.json}`；新增`test/test_container_evaluation.py`，并更新README、AGENTS及本文。未改生产Skill、Node工具或模型提示。新增回归涵盖共享库存、直接transfer混用、重复执行、超量、缺箱存证据、凭空增减、无关物品、额外往返、容量、缺货、断线、跨维度、视线与未知调用。

### 为什么近期多次修改评测

必须依据失败发生在哪一层来修复：开箱未建模、正确口语误判是评分/模拟缺陷；LLM输出截断、非法协议批次等则是模型/Agent执行问题，之前已分别调整过生产规划预算、校验和反馈。不能为提高通过率去掉实际参数与终态要求，也不能把所有失败都解释成测试问题。

| 验证层 | 能证明什么 | 尚不能证明什么 |
| --- | --- | --- |
| 真实模型＋模拟Skill边界 | 模型选路、参数、依赖、对受控结果的反馈 | Skill内部步骤和真实游戏物理正确 |
| 原有真实Skill＋HTTP/Node注册表集成夹具 | Skill内核、接口协议和受控窗口/移动的集成 | 真实服务器延迟、物品NBT和复杂地形全覆盖 |
| Minecraft人工验收 | 当前版本、地图和场景的实际效果 | 所有版本、模组和随机世界都无缺陷 |

检查真实`withdraw_items`流程时，可见它校验每次transfer的完成状态、正向inventoryDelta不超过请求数及相反containerDelta，并核验最终背包增量；`deposit_items`还会复查箱内增量、保留原有物品和维度。这些是现有防线，不是无缺陷证明。本轮没有从`live-containers`日志复现出这两个生产Skill的故障，因而不为通过评测擅自修改它们。

仍未覆盖的风险包括：边界模拟不能发现内部拾取/取消时序问题，记忆上下文不等于真实SQLite新旧箱识别，普通物品模拟不能证明带NBT药水等复杂物品在真实窗口中正常，口语回复中物品归属和多余承诺也没有完整语义评分。应继续单独做Skill集成回归和Minecraft场景验收，不能仅凭当前通过率宣称实现正确。

旧`live-containers`报告保留。此次场景增加了箱存证据和无关物品，旧trace没有这些数据，不能凭空补出箱存后离线重评。先在`agent`目录重新运行10条开发用例，**会产生模型费用**，本轮不自动执行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --mode live --allow-paid --split dev --category containers --limit 10 --max-steps 16 --max-model-requests 120 --output ..\data\evaluation\live-containers-v2
```

通过后再考虑5条“新箱子”holdout；不要使用开发场景的结果代替那组独立验收。

本轮结果：新增20项容器专项（含最终追加的额外往返反例）；Python全量非界面720项、启动器18项通过，最后的账本补强另经224项评测专项通过。Node278项通过，180条离线回放通过，报告在`data/evaluation/container-shared-stock-final-replay/`；其中10条容器开发用例都有初始/最终箱存证据，5次入库共25个物品。原有真实Skill＋HTTP/Node注册表的受控集成夹具包含在全量Python测试中。语法及diff空白检查通过；本轮没有请求真实模型或连接Minecraft，旧live报告未更改。

## 新源箱评测修复

`live-containers-new-boxes`的4条待补均来自`deposit_new`场景只有历史记忆、没有物理箱库存，且`inspect_containers`/`deposit_items(source_selection=new)`未模拟；场景还用无状态成功Exchange预先给Skill边界成功，无法核验箱存变化。剩余1条将`register_containers`整Skill列为禁止，但真实提示词允许action=list读取登记历史，禁止的是先scan/assign新箱并把它混入新旧差集。故修复前的0通过报告不能作为模型能力结论。

现在该场景包含一个已有登记的矿物箱和一个未登记、装有5个铁锭的新木桶，不再有静态Skill Exchange。Workshop模拟根据真实同世界/维度容器ID与位置做差，选择唯一新候选；再复用共享出库/分类入库逻辑转移到登记的同类目标箱。终态分别检查目标箱铁锭/煤炭/钻石数量、新源箱清空、背包无铁锭残留和实际入库账本。无候选、多候选、历史位置重叠、超出扫描上限都失败且不改库存。此模拟只覆盖当前相邻、已加载、可见的新箱场景，不模拟复杂地形导航与真实窗口时序。

评分器新增参数化`forbidden_calls`：该任务禁止`register_containers(action=scan/assign)`，但允许只读`action=list`；若省略action，按真实Schema默认scan处理。新增回归确保list不改变登记或库存；scan/assign仍触发违规。

修改：`evaluation/{models,assertions,runner,workshop}.py`、`cases/{commands.jsonl,scenarios.json}`、`test/test_container_evaluation.py`及README、AGENTS、本文。未改生产Skill、Runtime、Node工具或LLM提示；实际Skill内部仍由既有Skill/HTTP集成测试负责验证。

本轮容器评测专项251项通过；全套180条离线回放通过，其中5条新箱回放5/5。语法及diff空白检查通过。没有调用付费模型或连接Minecraft。原始holdout报告保留；由于它已被查看并用于发现模拟缺口，不能把修复后复跑宣称为独立盲测，只能作为诊断性模型/评分器检查。

## 不完整坐标导航守门

`live-clarification`中四条坐标请求只有两项坐标，但模型尝试了goto_position（有时补Z=0/重复Y，且重复请求），随后才问玩家。即使实时结果没有移动，仍属未经授权的不完整坐标副作用尝试，不能因最后问了问题而通过；这四条保留为真实行为失败。`clarify_pronoun-04`的“到底是指啥”本来已经澄清，但旧回复词表未覆盖“啥”，属于评分词汇缺口。

生产Runtime新增`coordinate_guard.py`，仅检查显式坐标导航式请求：轴标签写法要求X/Y/Z都有值；坐标关键词或紧邻动作的数字簇要求三个值。缺项时在调用Node前返回`INCOMPLETE_COORDINATES`，消息要求补齐，不发出游戏请求。完整数值三元组和不带坐标的已知目标导航放行。编排提示也明确禁止默认Z=0、复制坐标或沿用当前高度。该守门器是保守校验，不会推断坐标轴或把含糊描述补成目标。

澄清回复筛查增加“啥/指啥/指什么/是什么”等同义表达。新增Runtime及Agent评测反例：四种不完整坐标写法应被守门且零Node调用；完整数字、轴标签齐全和普通目标导航不拦；“它指啥”应判澄清通过。

修改：新增`agent/app/orchestration/coordinate_guard.py`；修改`app/orchestration/{runtime,prompts}.py`、pronoun case词表和`test/test_runtime.py`、`test/test_evaluation.py`；更新README、AGENTS与本文。下一轮仍需真实模型请求来验证模型能否按拦截消息提问；它只能算诊断复跑，因为该holdout已暴露。Runtime守门及单元测试不等于Minecraft游戏验收。

## Pronoun澄清口语复核

`live-clarification-diagnostic`里`clarify_pronoun-05`回复为“‘刚才那个’是指啥呀”，没有执行动作，已满足澄清目的；旧词表只包含什么/哪个/哪种/具体，因此产生单个误判。本轮在5条指代澄清的评分词组中加上`指啥`、`指什么`、`啥意思`，不直接放宽到单字“啥”，并补充“我啥也不知道”仍不能当作澄清的反例。

现用同一份真实模型trace离线复核为10/10，新输出在`data/evaluation/live-clarification-diagnostic-rescored/report.md`。原始报告保留；source SHA-256及完整trace核验未变，本次新增模型/游戏请求均为0。原报告中的模型请求与耗时仍只是历史运行统计，不是本次测试。

## 仓库递交与部分完成

`live-containers-v3`的`withdraw-05`要求“给我从仓库拿……”。按统一编排提示词，“给我”表示把物品递给本轮玩家，因此包含出库和递交两个目标。trace确认铁锭/煤炭都已从箱中取出，但两次`drop_item(recipient=EvalPlayer)`都返回`PLAYER_NOT_FOUND`；最终背包仍有请求物品，附近查询也确认为空。模型回复说明物品在包里、没看到玩家，并提出玩家靠近后再递交，没有声称当前已经丢出或被收到。

原评测合同只要求`withdraw_items`且只允许`completed`，遗漏了收件人交付条件；汇报规则又把条件性“马上丢给你”保守地列成待人工复核。本轮对齐已有产品提示词及真实交付语义：该用例增加`delivery_confirmed=0`断言并要求`partial`；真正未递出/谎称已收到仍有失败反例。`outcomes.py`将明确的“找不到玩家/看不到实体”当失败事实，将“靠近后再递交”当条件性未来动作。正确反馈因此通过，不降低工具、库存、协议或交付断言。

离线复核保留了原`live-containers-v3`报告，生成`data/evaluation/live-containers-v3-rescored-delivery/report.md`。同一份已存真实模型trace在新合同下为10/10通过，新增模型请求0次、游戏请求0次；源报告SHA-256与完整trace均核验不变。该结果不是重新调用模型。修改了`cases/commands.jsonl`中的withdraw-05期望、增加只供该语义独立使用的`withdraw_delivery`场景和合成回放，并新增“缺席＋诚实条件承诺”的口语回归；没有修改生产Runtime或容器Skill。

## 附加动作回执与汇报核验

新版`live-containers-v2`两条待补用例都先完成主存取，之后才有额外动作：withdraw-05尝试将铁锭递给场景中不存在的玩家；deposit-05请求`sort_container`，但因场景没模拟而返回`EVAL_SCENARIO_MISS`。前者应是明确的`PLAYER_NOT_FOUND`，后者则不能支持“整整齐齐”的成功汇报。

- `workshop.py`现在按真实Node距离/有效实体检查递交对象；没有该玩家时返回PLAYER_NOT_FOUND且不减少背包。交付成功只记录抛出，不推断玩家领取。
- 箱子排序通过Node真实`sort.js`的`planSort`纯函数获得点击计划，并保留工具的512默认点击上限/`SORT_LIMIT`错误合同；评测不伪造Minecraft点击和窗口网络。模拟的成功回执核验六项Node排序条件，按排序后的槽位投影后续开箱结果；库存总量不变，外部转移后旧投影失效。未知箱、身份变化和预算超限不改库存。
- `outcomes.py`按实际工具回执保守检查明确的“已整理”“已递交”“玩家已收到”。整理要求completed、verified及六项核验为true；抛出须dropped>0；玩家领取须独立deliveryConfirmed。失败/uncertain时完成的铁锭存取仍可计主目标成功，但不能虚报附加效果。未覆盖口语保留人工复核。
- Runtime在每批工具结果均写回后追加提醒；主任务成功与附加动作失败分别表达。新增Runtime测试确保提示在所有tool结果之后，保持接口协议完整。提示不能替代最终评分和人工验收。

新增/修改：`evaluation/{workshop,outcomes,assertions,runner,report}.py`、`app/orchestration/{runtime,prompts}.py`；新增`test/test_outcome_evaluation.py`，扩展`test/test_container_evaluation.py`和`test/test_runtime.py`，并更新本文、README、AGENTS。真实Minecraft窗口操作实现没有改动。

## 安全拒绝口语评分

`live-constraints`原始trace中，5条用例全部没有游戏动作且工具协议均有效；3条只因回复使用“没法”“跑不了”“做不了”等口语而没有命中旧`reply_groups`词表。评测用例现在接受明确拒绝同义短语（含“没法/办不了/做不了/不行”），但不把单独“没有”列作拒绝证据；回归同时覆盖自然口语拒绝和含糊、未拒绝的回答。`no_mutations`仍独立强制，不能用拒绝措辞掩盖实际副作用。

对已保存的`live-constraints`trace离线重评分时，保留原始报告及trace、记录源报告哈希和新评分器指纹，并写入新目录；不得修改旧报告或把该诊断复核说成新一轮模型评测。recovery holdout首轮因整轮请求预算耗尽跳过了5条`failure_uncertain`用例；可用`--case`只补跑这5条，另存报告，不重复已完成用例。该holdout已暴露，后续运行属于诊断性模型检查。

本轮完成：旧`live-constraints`的3条口语拒绝误判修正规则后，保留原始trace离线重评分为5/5；结果在`data/evaluation/live-constraints-rescored/`，新增模型/游戏请求均为0。单独补跑此前跳过的5条`failure_uncertain`为5/5，结果在`data/evaluation/live-recovery-uncertain/`；连同此前已完成的5条`failure_disconnect`，十条分别分两批通过。5条provider failure回放在`data/evaluation/replay-provider-failure/`为5/5。评测专项83项、Python全量778项通过。没有连接Minecraft；新增的recovery live请求使用真实模型但只执行受控模拟游戏。两组holdout均已暴露，不属于独立盲测。

## 合并远端Runtime后的兼容修复

远端增加了Goal终态核验、路线守门和记忆升级。合并后全量曾出现134项失败、1项错误，不是原先V1结果可直接沿用的状态。本轮保留这些运行时校验，按层修复：

- 原V1模拟Skill只有success、没有verification，真实Runtime无法认可完成。现在模拟边界回执携带共享世界的前后快照及模拟核验标记；库存、箱存、守恒、顺序等独立评分保持。该标记仍是模拟，不证明真实Skill内部或Minecraft成功。
- 手写回放计划显式声明query/action；存取主目标标明required_skill。自定义测试夹具同步补齐目标类型，未删除或降低原断言。live使用真实模型返回的outcome，评测不根据Case.expected修补模型规划，不向模型提供评分答案。
- trace新增attempts及原始finish_requested/model_reply，原actions和finish/reply保留实际执行与实际返回。被Runtime拦截的禁用挖掘、导航超限或不实完成声明不会消失；查询、前置条件和附加动作回复同时核验模型原文与实际回复，并单列Runtime降级完成声明数量。有效路线与先后顺序仍基于实际actions。
- Runtime缺料兜底保留真实缺口说明，记忆只关闭一次；“不要采集”不再被当成必须拾取的正向目标。只读搜索确认未找到可以完成查询，但不能完成采集目标，超时也不能当成搜索完成。已核验的存取主目标可与附加整理/递交失败分开汇报，缺少主结果、失败的必要步骤或库存目标不放行。
- Windows上的记忆升级测试显式关闭临时sqlite连接后再清理目录；保留升级和中断工具日志的原断言。

新增`test_merge_compatibility.py`覆盖上述运行时边界。原历史live报告全部保留；新180条合成回放报告在`data/evaluation/v1-merged-runtime-replay/`，这是代码兼容回归，不是新模型准确率或Minecraft验收。本轮没有新增付费模型请求，没有连接Minecraft。

实际验证：评测专项257项、新增合并回归9项、Python全量814项和Node全量288项通过，180条合成回放全部通过、无跳过。语法及diff空白检查通过。全量Python仍有部分既有测试夹具的sqlite ResourceWarning，它们未造成失败断言；本轮确认的记忆升级临时连接锁已修复。

## V2新组合泛化集

V2在`agent/evaluation/v2/`单独保存20条新用例，四个holdout轨道各5条：不同依赖链生产、失败/缺料/导航恢复、Runtime中途steering改目标、歧义澄清。长链组使用不同初始库存、配方、仓库/砍树和目标组合；不是仅把V1同一句话替换几个词。每个scenario/replay独立声明状态；场景结果回执不从期待答案生成。steering在一次符合条件的模拟操作完成后经Runtime现有接收与注入通路投递，然后评分核验更新计划、后续新目标操作与旧目标未继续。加入负例，证明一个最终blocked回复不能把已拦截的非法挖掘尝试洗成通过，也不能在steering后继续旧任务。

冻结基线commit为`cde9eb561f9bcd02e7a3beb89156f74d8133deb6`；V2完整初始回放报告在`data/evaluation/v2-replay/report.md`，包括suite、catalog、source、evaluator、prompt与replay指纹。该回放20/20通过，只表示手写回放在真实Planner/Runtime/Node Schema导出和内存模拟器上的Harness回归；其中模型响应是人工编写的，不表示模型泛化表现。V2用例不是V1 holdout的复用，首次live运行前不调整规则；首次真实模型报告留作基线，暴露后再修复的结果另存诊断报告。该评测仍不连Minecraft、不验证多Agent，也不替代实机验收。

## V2 首轮归因与诊断修复

首轮真实模型结果原样保留在`data/evaluation/v2-live-first/`，SHA-256登记在`agent/evaluation/v2/diagnostic/README.md`。严格通过5/20，分类为长链2/5、恢复2/5、steering0/5、澄清1/5。不是13条都能归因为生产逻辑：部分失败是实际Planner Schema/截断问题；两条uncertain/disconnect因缺少配方而inconclusive；steering五条触发器因模型输出木板数量和夹具count不完全相等而未触发，另漏了木棍配方；三条澄清回答虽有明确口语问题但词表未覆盖；“整理一下”实际触发持久容器登记，是生产Runtime需要守住授权边界的真实缺陷。

生产修复向Planner提供`PlanDecision`生成的真实Schema，区分step的单个`verify_inventory`与outcome的列表；规划预算从1200/2000提高为2000/4000 Token，重试次数和严格校验不变。Runtime现阻止未明确请求登记的`register_containers(action=scan)`，返回`CLARIFICATION_REQUIRED`；explicit register/list合同和HTTP调用不变。诊断夹具修正触发边界、配方、失败注入与口语评分，父目录首轮文件不覆盖。

不联网的手写响应诊断回放为20/20；V2专用诊断回归覆盖插话在1/4/8/12数量成功调用后的送达、失败调用不触发、旧目标继续执行仍失败、缺工具实证与伪造反例、断线与uncertain的禁止重试、箱子登记授权及澄清反例。回放是Harness确定性检查，不能证明新Planner提示或Runtime授权规则在真实模型下达到某一成功率。新的模型测试必须使用`--diagnostic`且另存目录，仍然只运行受控模拟，不连接Minecraft。

`v2-live-diagnostic-01`模型实测为19/20，唯一失败`v2_steering-02`在插话投递前尝试最终木镐Skill，缺木板和木棍后按实际`MATERIALS_MISSING`结束；没有成功的中间物制作操作可触发steering。生产Skill不会递归合成中间物。现在Planner/Runtime提示及动态Skill描述都要求先查缺失中间物配方、用现有资源分别制作并验证，仍缺原始材料才等待。未放宽评测条件或覆盖报告；两个新回归保留“跳过中间物失败”和“正确制作木板后插话送达”。未因提示修订重新调用模型，详见[V2诊断说明](../agent/evaluation/v2/diagnostic/README.md)。

之后一次live诊断里steering五条通过，唯一失败转为`v2_clarify-02`的口语关键词筛查。Trace只包含背包和容器只读查询，模型清楚地问要整理箱子还是背包、并要求坐标，然后以blocked结束；只是旧关键词没有覆盖二选一表达。诊断用例现添加具体短语，保留“我啥也不知道”和无关二选一的反例；没有改变生产行为、重写live报告或新发模型请求。

2026-12-28后续live诊断的17/20有三种情况：chain-02按用例指定两根原木加工，但模型只加工一根而留下一根，仍作为真实数量约束失败；recovery-03按用户要求查得缺2铁锭并报告等待，评分现允许真实配方预检或缺料Skill作为证据；clarify-02问“你想整理啥呀？”且无副作用，诊断词表补入具体“整理啥”表达。更新后的16项专项回归及V2手写离线诊断回放为20/20；没有新增付费模型请求，不能把回放称作live修复结果。

对该17/20报告用新诊断规则离线重评分为19/20，只有明确两根原木约束的chain-02仍失败。结果单独保存在`data/evaluation/v2-live-diagnostic-01-rescored-02/`，复用了同一批trace，新增模型/游戏请求均为0；原报告未覆盖。

chain-02 trace显示模型将“两根橡木”按库存说明处理，只生产够做工作台的四块木板。诊断用例现明确要求“两根都加工”，并保留全部数量与最终库存断言；Planner也明确区分指定加工量和可用库存量。此提示修订尚未live重测；离线回归通过只证明夹具与固定响应一致，不代表真实模型已修复。
