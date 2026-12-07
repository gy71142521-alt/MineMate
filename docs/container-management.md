# 容器管理第一步：登记与分类

本阶段实现`register_containers` Skill，不搬运、不重排、不丢弃物品。Node是容器位置、槽位、类别与Tool Schema来源；Python串行组合现有导航/开箱，保存位置和用途。正常执行不需要额外LLM请求；自然语言选择Skill仍使用现有模型。

## 配置与启动

无需安装新依赖，仍用现有启动器启动Node与Python。修改代码后重启两端。

`agent/.env.example`新增：

```dotenv
CONTAINER_WORLD_ID=local-lan
CONTAINER_DB_PATH=
```

默认存入项目根目录`data/minemate-containers.sqlite3`，独立于对话Memory。LAN连接不能可靠识别单人存档：换存档时请设置不同WORLD_ID并重启Python，例如`survival-demo`；同一存档LAN端口变化不用改。记录按世界命名空间、维度、规范容器ID隔离，不把端口当存档ID；不自动识别“两个同坐标箱子其实属于不同存档”。数据库受现有.gitignore保护。

目前仅支持原版普通箱子、陷阱箱和木桶，现代版本双箱通过方块状态归一；不提前承诺模组容器或旧版双箱结构兼容。陷阱箱开关可能触发游戏本身的红石机制；登记不主动移动物品或修改方块。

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

替换Player为真实昵称，坐标换成现场坐标。脚本直接调用Skill、不调用付费模型。`-Radius 1..16`、`-MaxContainers 1..16`（默认8），总调用最多192、默认300秒；自然语言还受现有TASK_TIMEOUT/TASK_MAX_TOOL_CALLS限制，不在此次修改真实.env。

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

新增实现：Node `interaction/classification.js`、`interaction/containers.js`，增强原open_container适配器；Python `app/containers/store.py`、`skills/register_containers/`和`skills/withdraw_items/`。新旧工具/Skill接口继续保留；本阶段不实现入库、自动监控和重排。出库使用`.\scripts\test-container-withdraw.ps1 -Player ArmothRain -Item 'iron_ingot=3;coal=20'`。

本次自动化结果（2026-12-03）：Node全量255/255、Python全量428/428通过；最终进度摘要修改后容器专项17/17再次通过，PowerShell测试脚本解析及git diff --check通过。最初并发运行两套全量测试时旧启动测试出现子进程超时，单独重跑启动及全量通过，未放宽断言或时限。新增测试覆盖分类/50%边界/双箱/空箱、结构化持久化及隔离、用途覆盖、消失与未加载、取消/超时/断线、自然语言Mock路由，以及Python Skill经真实Node HTTP/寻路/物理模拟完成登记。不连接真实Minecraft，不请求付费LLM，游戏验收尚待用户操作。

第二步专项测试：容器登记与出库相关 Python 测试20/20通过；Node 容器与交互测试45/45通过。全量回归需在本次代码变更后重新执行。

本阶段最终自动化结果（2026-12-07）：Node全量 **255/255**、Python全量 **431/431**通过；容器与出库专项 **20/20**、Node容器专项 **6/6**通过，`git diff --check`通过。测试未连接真实Minecraft或付费LLM，仍需按下方步骤实际验收。
