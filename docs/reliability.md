# MineMate 可靠性复核与验收

2026-12-18 · [原始问题与优先级](todo.md) · [运行时](task-runtime.md) · [记忆](memory.md) · [游戏工具](tools-guide.md)

本次用当前注册表和真实执行代码复查旧清单。Python 3.12.16 全量 **516/516**，Node 24.24.0 全量 **288/288**。自动化使用独立临时副本、临时 SQLite、受控模型响应、回环 HTTP、真实寻路器与物理模拟。未连接 Minecraft 存档，未调用真实付费模型，未在 Windows 上启动图形界面。

## 逐项结论

后续的 [1.21.4 生存验收](survival.md) 补充了真实游戏结果。普通寻路仍按脚部坐标限制单步下降 1 格。砍树从树冠接近低处树根时可临时允许从树叶下降最多 3 格，要求下落列畅通、干燥且有完整支撑。到达或取消后恢复普通限制。

| 旧编号 | 当前处理与选择依据 | 可复查的测试 |
| --- | --- | --- |
| P0-1、P0-5 | 复用禁挖、禁搭、最多下降一格的寻路设置。先验支撑、碰撞和视线，最多探查 6 条局部路线。空站位、同目标两次视线失败或附近两次导航失败后，运行时拦截原地换坐标和修路。普通采集优先暴露资源，再选其它来源或结束。 | Node `reliability.test.js` 的隔墙台阶与封闭目标，Python `test_gather_resource` 的空站位和两次导航失败，`test_reliability` 的 direct/plan 和切换工具回归 |
| P0-2、P1-7 | 挖掘只证明移除，报告可能掉落和实际库存差。单独挖除时，结束回复明确说明拾取尚未确认，采集缺证据则降为部分完成。拾取按实体 ID 跟踪，分别处理仍在地面、寻路失败、消失未确认、自动入包。失败回执给出位置和路径诊断。相同失败实体不能通过切换技能和工具再次尝试。 | Node `reliability.test.js` 的深坑、延迟拾取和石头，Python `test_gather_resource` 的回环 HTTP 挖掘拾取和终态核验 |
| P0-3 | 两种模式均可声明背包总量、净增量、维度和必需技能。完成时重读快照，缺证据改为部分完成。普通的只读查询不会重置库存目标的无进展计数。旧计划没有明确条件时尝试从合成、采集回执提取目标。 | Python `test_reliability` 的无操作、只读、错误中间产物、库存随后丢失、维度不符、连续查询 |
| P0-4 | 每轮快照附带有限的当前视线与可挖标志。计划的技能必须存在，库存条件严格校验。精确挖掘前必须检查同一方块。规划失败回退 direct 时沿用同一组限制。 | Node `perception.test.js` 的缓存视线复查，Python `test_reliability` 的非法计划及不可达目标 |
| P1-1 | 会话事件新增 `plan/checkpoint`。带物品条件的技能步骤用执行前后数量核验，更新计划不能自报步骤成功。恢复时展示近期尝试和剩余目标，避免自动重放。 | `test_checkpoint_tracks_verified_products_through_compaction`、`test_revision_cannot_erase_inventory_goal_or_assert_step_done` |
| P1-2 | 复用 9 个已注册技能和独立游戏工具。中间物品由运行时组合，技能内部保持明确边界。 | 下表、`test_real_skill_composition_for_workbench_pick_and_furnace`、`test_real_node_http_uses_real_recipes_and_registered_crafting_tool` |
| P1-3 | 普通插话先记接收事件，再返回回执。完成前二次检查队列。消费、答复和中断状态由同一事件日志推导。回执丢失时不另起任务重发。 | Python `test_reliability` 的终态竞态、取消后重启，Node `agentclient.test.js` 和 `agentchat.test.js` |
| P1-4、P1-6 | 中断批次保留真实结果，缺项显式记为未知。模型提示在完整批次之后送入，异常修复有告警。摘要降级保留近期失败，按进程累计尝试与降级次数。 | `test_memory`、`test_runtime`、`test_reliability` 的部分回执、压缩取消、摘要失败和协议修复 |
| P1-5 | 原代码已经覆盖。当前注册表有 53 个工具，其中 21 个只读，152 个顶层参数均有说明。继续使用 Node 的唯一 Schema。 | Node `tools.test.js` 的全目录参数描述断言 |

可达性只反映已加载区域和本次搜索预算。候选被排除不说明世界中不存在路线。采集未自动扩展为无界探索或开竖井。目标理解和技能参数选择仍取决于模型，机器核验覆盖声明的条件和已有技能证据，无法判定任意自然语言描述的全部含义。

## 技能选择与组合

| 玩家目标 | 执行依据和顺序 | 完成证据 |
| --- | --- | --- |
| 搜索、按数量采集、挖矿脉、砍整棵树 | 分别选择 `explore_and_find`、`gather_resource`、`mine_vein`、`chop_tree`。先解析资源和来源，再在技能的搜索和清障预算内行动。 | 搜索复查同一目标。采集看背包总数。矿脉和树另查范围、垫块和现场。 |
| 工作台 | 每次让 `craft_item` 查询实际配方。缺木板时先制作木板，再制作工作台。 | 工作台净增。若工作台是中间物，后续放置须另外复查。 |
| 石镐 | 缺工作台时按上行制作并用 `place_block` 放置。缺木棍时先合成，圆石不足时按实际缺口采集。工作台可交互后合成石镐。 | 核实石镐净增。不能以木棍入包或工作台放置替代。 |
| 熔炉 | 核对工作台和圆石缺口，备料、放置所需工作台，最后调用 `craft_item`。 | 核实熔炉净增。 |
| 投料或收取熔炼产物 | `smelt_item` 技能只投料。明确要求收取时另查 `open_furnace`，按授权用 `furnace_take_output`，可传 `wait_seconds=15`。 | 投料以炉内和库存核对为准。产物以实际入包为准。取出只提交一次整栈操作，没有后台监视或自动续补。 |
| 仓库登记、取物、存物 | 分别选择 `register_containers`、`withdraw_items`、`deposit_items`，复用既有容器记忆及开箱检查。 | 登记记录与实时库存分开，搬运检查双方增减。 |

组合回归从已有原木、少量木板和圆石开始，使用脚本化模型与配方、放置响应，走实际 SkillManager、TaskManager、租约与库存核验。独立 Node HTTP 回归覆盖实际配方接口。尚无从空背包到成品的真实模型成功率数据。

## 排查中一并修复

- **取消和任务代次**。原先外层取消可能仅打断等待，后台技能仍继续。当前取消精确到执行 ID、请求 ID 和租约，等待获取租约时取消也会结算原申请。正常释放中断该租约尚在途的动作，底层操作结算前不释放互斥锁。消息和插话携带原始代次，技能开始前核对 Node 实例和代次。已发生的游戏操作无法回滚。
- **长期运行**。第 65 个任务可回收最早的已结算账本。回收后短期拒绝旧请求 ID，保留键最多 1024 个、10 分钟。详情见[执行记录](tasks/task007-preparation.md#python-后台接口)。服务重启后没有跨进程幂等保证。
- **药水窗口**。在创建 Bot 前只处理协议 767 已知错误字段形状，使用独立窗口字节验证反序列化、重编码、普通物品及模拟开桶。见[兼容范围](container-management.md#原版-1211-药水窗口兼容性)。
- **启动器**。Python 环境优先 `agent/.venv`，其次根目录 `.venv`。服务启动线程选择 PATH 中的 Node 24。见[启动器](launcher.md)。

## 复现自动化

在已有依赖和 Node 24 的环境中从项目根目录执行。以下示例使用根目录 Python 虚拟环境。

```sh
(cd agent && ../.venv/bin/python -m unittest discover -s test -v)
(cd minecraft-bot && node --test)
git diff --check
```

## 仍需实测

1. 在测试存档放置隔墙、台阶、封闭矿石和深坑掉落物。分别测试挖掉、自动入包、可见但不可达、拾取前被他人拿走。检查无循环挖填、无误报、可停止。
2. 真实模型分别执行「做工作台」「做石镐」「做熔炉」。再移走材料、堵住工作台或拿走产物，记录路由、终态、游戏背包和日志，统计多轮成功率与参数错误率。
3. 在等待站位、合成和投料时分别插话、停止、断线、重启。用 `GET /api/agent/memory/{player}` 检查未答复记录和剩余计划，确认不自动重放，不重复取物。明确要求继续时先重新检查物品数量。
4. 在原版 1.21.1 的同一个箱子中对照普通物品和喷溅型粗制药水，开箱、存取、重开计数。熔炉另测等待中取消、产品不足和整栈取出。
5. Windows 下分别使用两种虚拟环境路径启动，核实日志、子进程退出、HTTP 健康及 Bot 出生，并复查 `AGENT_TIMEOUT_MS >= TASK_TIMEOUT × 1000`。

## 变更文件

| 目录 | 文件 |
| --- | --- |
| 项目根目录 | `README.md`、`launcher.py`、`start-minemate.cmd` |
| `agent/app/execution` | `manager.py` |
| `agent/app` | `llm_client.py`、`main.py`、`message_handler.py` |
| `agent/app/memory` | `compaction.py`、`context.py`、`manager.py`、`session.py`、`store.py`、`types.py` |
| `agent/app/orchestration` | `checks.py`、`models.py`、`planner.py`、`prompts.py`、`runtime.py`、`tools.py` |
| `agent/skills/gather_resource` | `SKILL.md`、`SOP.md`、`skill.py` |
| `agent/skills` | `runtime.py` |
| `agent/test` | `test_gather_resource.py`、`test_launcher.py`、`test_reliability.py` |
| `docs` | `container-management.md`、`launcher.md`、`memory.md`、`midterm-demo.md`、`midterm-report.md`、`reliability.md`、`task-runtime.md`、`todo.md`、`tools-guide.md` |
| `docs/tasks` | `task0065-skills.md`、`task007-preparation.md` |
| `minecraft-bot/src` | `agentclient.js`、`bot.js`、`protocol.js` |
| `minecraft-bot/src/events` | `chat.js` |
| `minecraft-bot/src/tools/crafting` | `furnace.js` |
| `minecraft-bot/src/tools/inventory` | `collect.js` |
| `minecraft-bot/src/tools/mining` | `index.js`、`sources.js` |
| `minecraft-bot/src/tools/movement` | `standing.js` |
| `minecraft-bot/src/tools/perception` | `index.js` |
| `minecraft-bot/src/tools` | `registry.js` |
| `minecraft-bot/test` | `agentchat.test.js`、`agentclient.test.js`、`furnaceTools.test.js`、`perception.test.js`、`reliability.test.js` |
