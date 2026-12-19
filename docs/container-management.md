# 容器管理：登记、出库、分类入库与整理

容器功能分为登记、出库、入库Skill，以及 Node `sort_container` 工具。Node是容器位置、槽位、类别与Tool Schema来源；Python Skill串行组合现有导航/开箱并保存位置和用途。出库、入库 Skill 在每个发生实际存取的容器离开前最多调用一次排序工具，同箱多物品集中整理；无实际存取则跳过。正常Skill执行不需要额外LLM请求；自然语言选择Skill仍使用现有模型。

## 配置与启动

无需安装新依赖，仍用现有启动器启动Node与Python。修改代码后重启两端。

`agent/.env.example`新增：

```dotenv
CONTAINER_WORLD_ID=local-lan
CONTAINER_DB_PATH=
```

默认存入项目根目录`data/minemate-containers.sqlite3`，独立于对话Memory。LAN连接不能可靠识别单人存档：换存档时请设置不同WORLD_ID并重启Python，例如`survival-demo`；同一存档LAN端口变化不用改。记录按世界命名空间、维度、规范容器ID隔离，不把端口当存档ID；不自动识别“两个同坐标箱子其实属于不同存档”。数据库受现有.gitignore保护。

目前仅支持原版普通箱子、陷阱箱和木桶，现代版本双箱通过方块状态归一；不提前承诺模组容器或旧版双箱结构兼容。陷阱箱开关可能触发游戏本身的红石机制；登记不主动移动物品或修改方块。

## 原版 1.21.1 药水窗口兼容性

记录日期：2026-12-11。用户在无模组的 Minecraft Java Edition 1.21.1 中反馈：同一个箱子放入喷溅型粗制药水时，`open_container` 约 20 秒后返回 `TIMEOUT`；改放泥土后很快成功。日志中容器扫描和方块检查均成功，开箱连续两次超时，但没有输出底层解析错误。

当前检查环境为 Mineflayer 4.39.0、minecraft-protocol 1.68.0、minecraft-data 3.119.0。本地 `minecraft-data` 的 1.21.1 协议将 `potion_contents` 定义为 `potionId`、`customColor`、`customEffects` 和 `customName`，而 [1.21.1 游戏组件文档](https://maven.fabricmc.net/docs/yarn-1.21.1+build.3/net/minecraft/component/type/PotionContentsComponent.html) 只有前三项。额外读取 `customName` 会使该版本的药水数据读取越界或后续字段错位。

本地构造药水组件数据进行解析对照：已安装的协议定义触发 `PartialReadError`；仅在内存中去掉多余字段后，相同数据正常解析。Mineflayer 要等窗口及槽位数据就绪才完成开箱，因而协议解析失败可能表现为上层 20 秒超时。此证据与用户的药水/泥土对照现象吻合，但尚未通过真实游戏抓包确认本次超时的完整链路，也未执行修复后的游戏复验。

影响发生在开箱读取阶段，早于仓库分类；`splash_potion` 已列入酿造类别，不是分类白名单缺失。当前已复现场景是喷溅型粗制药水，其他携带药水组件的物品可能受同一协议定义影响，尚未逐项验证；不据此认定所有版本或所有药水都无法使用。开箱失败也会阻断依赖它的容器登记、出库、入库或整理操作。

2026-12-18 补充。`src/bot.js` 在创建 Bot 前调用 `src/protocol.js`，只在协议 767 且字段名、顺序和额外类型匹配时移除多余的 `customName`。只调整进程内协议表，保持磁盘依赖和锁文件原样。升级依赖时复跑 `node --test test/reliability.test.js`，上游修正后保护条件应跳过。

回归使用独立构造的窗口字节，含喷溅药水、泥土和空槽，验证读写往返、模拟开桶读取及窗口关闭，并检查协议 768 保持不变。仍需在原版 1.21.1 测试箱复查含药水和没有药水两组开箱、存取及重开计数。超时后先核对现场，避免重复转移。

## 调用示例（每条命令单独执行）

在项目根目录：

```powershell
.\scripts\test-container-registration.ps1 -Player ArmothRain -Action scan
```

```powershell
.\scripts\test-container-registration.ps1 -Player ArmothRain -Action list
```

将已存在于`10 64 8`的容器设为食物用途，须在搜索范围内：

```powershell
.\scripts\test-container-registration.ps1 -Player ArmothRain -Action assign -X 10 -Y 64 -Z 8 -Category food
```

清除该容器手动用途，按这次真实内容重新确定：

```powershell
.\scripts\test-container-registration.ps1 -Player ArmothRain -Action assign -X 10 -Y 64 -Z 8 -Category auto
```

替换Player为真实昵称，坐标换成现场坐标。脚本直接调用Skill、不调用付费模型。`-Radius 1..16`、`-MaxContainers 1..16`（默认8），内部总调用最多192、默认300秒；自然语言每次Skill只占TASK_MAX_TOOL_CALLS的1次，内部使用独立SKILL_MAX_TOOL_CALLS（默认192），仍受TASK_TIMEOUT约束。不修改真实.env。

自然语言示例：“记住附近箱子分别存放什么”“查看登记过的箱子”“把坐标10 64 8的箱子记为食物箱”。“这个箱子”无法确定坐标时需要澄清；世界标识使用配置，不能由模型凭空猜测。

HTTP仍使用已有`POST /api/agent/skills/execute`、执行记录轮询和取消：

```json
{"player":"Steve","request_id":"warehouse-001","skill":"register_containers","arguments":{"action":"scan","search_radius":16,"max_containers":8},"max_tool_calls":192,"timeout_seconds":300}
```

## 分类与记录合同

规则来自`docs/improvements/container_management`：明确物品类别优先，再使用运行时食物、装备附魔类别、方块属性；未知非方块落misc，未知已注册方块落blocks，不猜测模组用途。原木按该方案归blocks，而不是额外新增木材类。

分类：minerals矿物、equipment装备、tools工具、brewing炼药、enchanting附魔书、food食物、biomass生物质、misc杂项、blocks方块。红石归炼药、青金石归附魔书等明确例外优先。每个非空槽位只计一次；两槽矿物加一槽方块是矿物箱，一槽矿物加一槽食物是mixed；空箱unclassified。

每条记录包含container_id、block_name、规范position、positions（双箱两格）、capacity、occupied_slots、inferred_category（本次内容推断）、purpose_category（既定自动用途）、assigned_category（手动用途）、category（有效用途）、category_slots、last_observed（Node毫秒时间戳）、last_checked（Agent秒时间戳）、state与inventory_current=false。只存分类摘要，不持久保存一份用于假定实时数量的库存清单。

手动用途优先于自动用途。首次明确主类可确定自动用途；以后箱子被取空或临时混装，当前推断更新但既定用途保留。auto会清除手动用途并用当前内容重置用途。

记录不是当前事实：list不开箱，必须称“上次登记”。不同request_id的scan重新读取；实际存取功能下一阶段仍必须重新开箱。单箱合并双箱/容器种类变化使旧身份replaced；原位置明确非容器才missing；未加载/不可交互为unavailable。原地拆除重放相同类型且结构相同的箱子无法仅凭方块状态识别成新物体，不声称能追踪箱子搬家。

## 边界、结果与验收

发现阶段固定起始位置半径，最多16格，不扫描整个世界；默认最多8个逻辑容器。结果保留truncated和coverage_complete=false，完成只表示当前有界批次，不能宣称登记了整个仓库。历史复查同样有界，每轮最多max_containers条；每世界/维度最多256条记录，达到上限返回CONTAINER_HISTORY_FULL，不自动删除历史。

接近复用find_interaction_positions/goto_position/get_movement_task，并使用arrival_range=0复查真实站位、距离和视线；不为开箱挖路或搭路。不可达/遮挡返回部分失败，已保存记录保留。超时/取消/断线/换维度停止，不无限重试。数据库失败返回CONTAINER_STORE_FAILED，不声称已记住。

测试“登记附近箱子”实际顺序：inspect_containers → 每箱inspect_block → 必要时find_interaction_positions/goto_position/get_movement_task → open_container → 写入记录 → 独立读取记录和Bot前后快照。验收要求：分类/身份正确、记录确实保存、Bot背包数量不变、维度一致；Node测试另检查箱内槽位及NBT不变、窗口关闭。

游戏内请准备矿物占2/3槽、恰好50%混合、空箱和双箱，运行scan并核对；重启Python后list应保留；assign后再scan核对用途；拆除箱子再scan核对missing；尝试遮挡/不可达及停止。最后回归“你好”“状态”“跟随我”“停止”与现有采集Skill。自动化Mock、HTTP回环和物理模拟均不能代替真实Minecraft验收。

登记/出库实现：Node `interaction/classification.js`、`interaction/containers.js`，增强原open_container适配器；Python `app/containers/store.py`、`skills/register_containers/`和`skills/withdraw_items/`。新旧工具/Skill接口继续保留；分类入库见下文，自动监控尚未实现，存取后整理见第四步。出库使用`.\scripts\test-container-withdraw.ps1 -Player ArmothRain -Item 'iron_ingot=3;coal=20'`。

本次自动化结果（2026-12-03）：Node全量255/255、Python全量428/428通过；最终进度摘要修改后容器专项17/17再次通过，PowerShell测试脚本解析及git diff --check通过。最初并发运行两套全量测试时旧启动测试出现子进程超时，单独重跑启动及全量通过，未放宽断言或时限。新增测试覆盖分类/50%边界/双箱/空箱、结构化持久化及隔离、用途覆盖、消失与未加载、取消/超时/断线、自然语言Mock路由，以及Python Skill经真实Node HTTP/寻路/物理模拟完成登记。不连接真实Minecraft，不请求付费LLM，游戏验收尚待用户操作。

第二步专项测试：容器登记与出库相关 Python 测试20/20通过；Node 容器与交互测试45/45通过。全量回归需在本次代码变更后重新执行。

本阶段最终自动化结果（2026-12-07）：Node全量 **255/255**、Python全量 **431/431**通过；容器与出库专项 **20/20**、Node容器专项 **6/6**通过，`git diff --check`通过。测试未连接真实Minecraft或付费LLM，仍需按下方步骤实际验收。

## 第三步：分类入库

接收体验：Bot会以普通聊天说“好呀，丢给我吧！丢完跟我说‘结束’就行，我最多等你10秒。”，不再发送带 `[MineMate]` 的系统流程提示。当前接收玩家可回复“结束”“丢完了”“我丢完了”“扔完了”“给完了”“放完了”“好了”“好啦”“就这些了”“不用等了”“结束等待”“结束接收”“停止接收”等完整短句，立即结束等待并进入入库；“停止”取消整个任务。其他玩家和非接收阶段的消息不作为此窗口的结束信号。不回复仍在配置的最长时间后自动入库。结束时只计算已实际入包的新增物品，仍在地上的掉落物不会冒充已收到。无需LLM处理这次结束信号；脚本启动的接收Skill同样支持游戏内结束。

新增 `agent/skills/deposit_items/`，含运行时元数据、确定性执行逻辑、[Skill说明](../agent/skills/deposit_items/SKILL.md)和[SOP及验收](../agent/skills/deposit_items/SOP.md)。复用原 TaskManager、工具账本、租约、取消与超时；没有第二个执行器，也不增加依赖。自然语言通过同一 Skill Registry 提供参数定义。

三种方式分别为：

| mode | 用法 | 原有背包保护 |
| --- | --- | --- |
| receive（默认） | 记录基线后游戏内提示；在接收窗口内将物品扔到脚边，只存新增量 | 保留所有基线数量 |
| inventory | 必须明确 items 名称和数量 | 仅允许清单对应数量入库 |
| container | 源箱 source_position 或 source_selection=new 二选一，items 可指定或省略为当前全部 | 保留基线，按清单先尽量装满背包（可混装多类），再分类入库，必要时下一趟 |

目标箱必须先 scan/assign 登记为对应分类，手动用途优先。无用途空箱或 mixed 不自动承接；没有同类目标报告 NO_CATEGORY_CONTAINER。满箱按实时兼容空间先存能存部分，再换同类箱；全部放不下返回 DEPOSIT_INCOMPLETE、已存数量及随身剩余，不继续取下一批。源箱不作为目标，双箱另一半也不例外。直接确认原位置已无容器才更新 missing；不可达或未加载不能视为消失。

选箱顺序固定为任务起点三维距离从近到远，距离相同按容器ID排序；只取同一世界/维度、起点半径范围内的已登记同类容器，排除源箱和missing/replaced记录。每种最多尝试max_containers个（默认8），逐箱实时核验容量，不自动把空箱/混合箱改作新用途。

上述距离顺序适用于**目的仓库箱**。玩家说“我新放了一个箱子在这，把里面的东西放入仓库”时，源箱使用 `mode=container, source_selection=new`，不能取最近仓库箱充当来源。Skill先读取容器记忆快照，再只读扫描最多16个附近已加载逻辑容器，排除同世界/维度已有ID及历史位置（包括missing/replaced记录）；双箱只要与旧位置重叠，也不自动当新箱。唯一未记录候选才选中，并继续实际身份/开箱核验；多个候选、没有候选或扫描截断/配对未知时停止并请玩家给坐标，结果的 `source_selection` 保留候选、排除原因、是否截断和选中ID。

请**先登记仓库，再放待搬运的新源箱**；不要为了找新箱先重新登记全部，否则新旧差集会消失。这里的“新”是相对结构化容器记忆而言，不是读取玩家放置时间；原位同类型拆除重放无法辨别，未登记的旧箱也会成为候选。源箱不会擅自登记成目的仓库；以后重复操作仍有歧义时应指定坐标。扫描只覆盖附近已加载容器，不代表全世界唯一；容器记忆为空时不能据此猜源箱。

无模型费用测试（在登记仓库后放置新箱，再执行）：

```powershell
.\scripts\test-container-deposit.ps1 -Player ArmothRain -Mode container -NewSource
```

`-NewSource` 与三个源坐标参数互斥。原有坐标脚本和HTTP方式保持兼容。新增错误：`SOURCE_CONTAINER_AMBIGUOUS`（多个新候选）、`NEW_SOURCE_NOT_FOUND`（没有新候选）、`SOURCE_SCAN_INCOMPLETE`（扫描截断或身份/维度信息不完整）。这些失败不会自动改选仓库或搬运，需要澄清。

新源箱识别回归（2026-12-11）：Python全量 **470/470**、Node全量 **278/278**通过，入库专项 **38/38**通过。新增覆盖唯一新箱与更近的旧仓库、多个/没有新候选、历史missing位置、双箱重叠、扫描截断/配对/维度异常、世界与维度隔离、选中后箱子消失、非法组合参数、Mock自然语言到Skill，以及真实Node HTTP扫描/导航物理模拟后搬运130件物品。窗口与物品回执为受控模拟，不等于游戏验收；PowerShell语法、新参数与旧坐标提交、互斥拒绝检查通过。本轮未连接真实Minecraft或付费LLM。重启Python后先登记仓库，再放一个独立新源箱说原指令，核对只从新箱取物；两个未知箱应询问坐标而不搬运，原坐标模式应保持可用。

源箱搬运现为“装载一趟 → 分送各类箱 → 再取下一趟”：先按清单顺序尽量取足，多种物品可同趟装载；背包无空槽时仍检查是否能叠入已有同类栈。取量不超过授权剩余量和实时来源量，不覆盖原有物品、不丢弃腾空间。装不下就先送货，送完释放空间再继续；最后不足一包也照常送。若某类货物入不了库，保留已拿部分，停止继续拿该类货物，其它类别仍可尝试。Node存/取均取消固定16件上限，按当前窗口实际槽位、堆叠上限与metadata/NBT/components兼容容量计算，单次授权参数上限4096，明确数量不会多拿。

Node 原 `transfer_item` 新增可选 `allow_partial`、`retain_count`、`expected_container_id`；不传保持旧行为。容量检查考虑 metadata/NBT/components；向官方 deposit/withdraw 传递选中变体，真实双向增减不符则 uncertain。无空槽但同类栈未满时，使用Mineflayer官方 bot.transfer 在当前容器/背包槽位范围转移，按真实兼容容量裁剪；不直接发背包协议、不为了搬运丢弃原物品。`announce_item_receipt` 只发送固定开始接收提示，不实际拾取或修改物品。

每轮独立重开目标箱确认新增，并最终读取真实背包检查保留量和维度；工具返回 completed 本身不足以宣布 Skill 完成。进度包含 requests（requested/available/acquired/deposited/remaining/held）、transfers（按物品和方向聚合）、transfer_count、evidence、issues（最近32条）。完整每次工具及容器位置见 steps 账本。取消/未知结果不自动重试，不回滚已存入的物品。

在项目根目录，每条单独执行；替换真实玩家与现场坐标：

```powershell
.\scripts\test-container-deposit.ps1 -Player ArmothRain -Mode receive -ReceiveSeconds 15
```

```powershell
.\scripts\test-container-deposit.ps1 -Player ArmothRain -Mode inventory -Item 'iron_ingot=20;coal=8'
```

```powershell
.\scripts\test-container-deposit.ps1 -Player ArmothRain -Mode container -SourceX 10 -SourceY 64 -SourceZ 8 -Item 'iron_ingot=20'
```

源箱省略 -Item 搬运全部有限内容。脚本直接调 Skill 无模型费用，支持 -Radius/-MaxContainers/-MaxTransfers/-MaxToolCalls/-TimeoutSeconds，退出未结束时尝试取消。HTTP 使用同一入口，例如：

```json
{"player":"Steve","request_id":"deposit-001","skill":"deposit_items","arguments":{"mode":"inventory","items":[{"item_name":"iron_ingot","count":20}]},"max_tool_calls":192,"timeout_seconds":300}
```

自然语言可说“我要把丢给你的物品分类入库”（等接收提示后再丢）、“把背包的20个铁锭入库”或“把坐标10 64 8的箱子物品分类入库”。模型参数仍须通过严格校验，不根据含糊的“这个箱子”编造坐标。

单次最多8种、每种授权数量最多4096，单次实际转移由请求/来源/兼容容量决定，不再固定16件；接收窗口1～60秒；每种最多尝试8个同类目标（可配16），范围以初始位置16格为限；存取预算默认64、最多96。仍受整任务工具次数和时限约束，多个远箱的大批量往返可能先达到 CALL_LIMIT 或超时，这些参数不是单次必定能搬完的承诺。继续操作前请按返回的 remaining/held 核对现场，不原样重发整个已部分完成的请求。

`max_transfers` 和 `transfer_count` 统计已确认成功的存取次数；失败尝试仍消耗共享 `max_tool_calls`，不会无限换箱重试。`transfers[].calls` 是各物品/方向的成功次数，聚合不会重置预算。若PowerShell禁止直接运行脚本，用 `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-container-deposit.ps1 ...`，无需修改系统执行策略。

已入包与新收到的区分按名称数量，不区分同名物品中具体某件附魔实例；接收也无法认证掉落来源，可能接收窗口内自然掉落的新增物品。请先等提示、在安静场地给 Bot 丢物。容器管理工具不提供无人值守监控和跨世界自动识别。

游戏验收：原有5铁锭再丢10，核对只存10；同类箱余少量空间时换箱；指定背包清单与源箱多物品/多批搬运核对双向数量；缺类别、全满、来源不足、遮挡、拆箱、取消/断线分别验证诚实部分结果与停止；最后回归登记、出库、聊天与移动。自动化结果与真实Minecraft验收分开记录。

第三阶段自动化结果（2026-12-09）：Node全量 **260/260**、Python全量 **456/456**通过（新增入库Python **25项**，Node存取/接收提示新增 **5项**）。覆盖部分容量、原有数量保护、多类别/多批搬运、来源不足、满箱剩余、接收窗口、非法参数、取消/超时/断线/维度变化、不确定不重试、幂等、最终核验及Mock自然语言路由。跨Python与真实Node HTTP/工具注册表/寻路/物理模拟的登记后搬运测试通过，窗口与物品转移回执为受控模拟。PowerShell脚本语法及三种模式Mock HTTP参数/轮询检查、`git diff --check`通过。本轮未连接真实Minecraft或付费LLM，游戏验收待实际操作。

容量搬运优化回归（2026-12-09）：Node全量 **261/261**、Python全量 **457/457**通过。测试验证1/16/64真实堆叠容量、无空槽但能叠入、明确数量不多拿、同趟混装多类、装满后两趟搬运、来源1000件单趟（容量受控模拟）和HTTP/物理模拟中130件跨栈仅一次取出一次存入。两个PowerShell脚本的语法、1000件参数与4097越界拒绝检查通过；未连接真实Minecraft或付费模型。游戏请增加“源箱物品超过一背包、原有工具占槽、同类栈接近满、最后不足一包、目的箱中途满和停止”的场景，核对数量和多趟行为。

## 第四步：独立容器整理工具

Node 工具`sort_container`（`minecraft-bot/src/tools/interaction/sort.js`）通过现有工具注册表提供，不新增依赖，也不增加 Python 侧重复的工具Schema。它由出库/入库Skill在该箱发生存取后自动调用，也可由Agent直接调用；一个箱子在一个Skill任务内最多整理一次。调用示例：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-container-sort.ps1 -Player ArmothRain -X 10 -Y 64 -Z 8
```

坐标必须指向Bot当前可见且在约4.5格交互范围内的普通箱、陷阱箱或木桶；支持能够正确识别的双箱。工具先合并相同完整物品变体的非满堆，再按英文物品`name`排序并将空槽放在末尾。合并兼容性同时比较`name`、`type`、`metadata`、NBT、components、removedComponents和真实`stackSize`，因此1/16/64等堆叠上限按物品数据处理；附魔、NBT或组件不同的同名物品会排在一起，但不会合并。

排序仅点击容器槽位，不移动Bot背包中的物品作为中转，不丢弃物品，也不负责寻路。满箱、背包满时仍可通过箱内交换排序；是否能在点击预算内完成取决于原始槽位布局。默认计划最多512次点击，可用`max_clicks`设置1～1024；预算在执行改动前核算。工具逐次检查窗口状态，关闭后重新打开容器核对物品总量、背包不变、游标为空和最终布局。成功后的结果包含排序前后槽位摘要、合并/移动数、释放槽位数及验证字段。

取消、断线、死亡、窗口或容器变化可能发生在已经完成部分点击后，操作不回滚。工具只会在同一容器仍打开且本次来源槽为空时，尝试将当前游标中的本组物品放回来源槽；返回`uncertain`时先查看箱内与游标状态，不要原样盲目重试。超时仍受Node工具的共享执行限制。

游戏验收建议先备份/选测试箱，准备同种石头2+4、50+30，以及不同附魔的同名物品。运行脚本后检查分别合并为6、64+16，属性不同的物品未合并，名称顺序正确、空槽在末尾，Bot背包完全不变；再用满箱、背包满的场景验证交换排序。测试脚本只调用Node HTTP工具，不连接Minecraft的自动化测试不能代替实际验收。

排序工具及Skill集成自动化结果（2026-12-10）：Node全量 **276/276**通过；容器出库 **21/21**、入库 **27/27**、既有砍树专项 **17/17**通过。Python全量 **459**项中有1项既有砍树物理模拟在全量串行运行时超过40秒等待，单独重跑该专项通过；其余未出现断言失败。排序测试使用Mock Mineflayer与真实Prismarine Item/Window点击语义，并覆盖HTTP调用、合并、排序、满箱、取消、超时、异常、重开验证及Skill接入；没有连接真实Minecraft或付费LLM。
