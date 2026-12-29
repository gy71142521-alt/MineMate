# 基础生存玩法与 Minecraft Java 1.21.4 验收

## 从聊天开始

先打开 Minecraft 世界并开放局域网。按 [Bot 配置](../minecraft-bot/README.md) 填写两端本地 `.env`。保留存档自己的认证方式，端口以本次开服显示为准。

- `agent/.env` 中配置模型和密钥，开启 `TOOL_CALLING_ENABLED=true`、`AGENT_EXECUTION_MODE=planned`、`TASK_PLANNER_ENABLED=true`。需要跨轮记忆时开启 `MEMORY_ENABLED=true`。更换存档时请同步更改容器世界标识。
- `minecraft-bot/.env` 中设置 `MC_HOST`、`MC_PORT`、`MC_AUTH`、`BOT_USERNAME` 和 `OWNER_USERNAME`，开启 `AGENT_CHAT_ENABLED=true`。使 `AGENT_TIMEOUT_MS` 大于 Python 的 `TASK_TIMEOUT` 换算出的毫秒数，给最后的回执留出时间。
- 依赖已安装时，分别从 `agent/` 运行 `python -m app.main`（激活 Python 3.12 虚拟环境），从 `minecraft-bot/` 运行 `npm start`（本次使用 Node 24）。等 Bot 进入世界后，由指定玩家在游戏聊天栏发消息。真实自然语言请求会调用配置的模型。

| 可以直接发的消息 | 怎样判断完成 |
| --- | --- |
| 从零开始，砍一棵树做把木镐，再帮我做6个橡木台阶，缺的材料自己采。 | 找到可达的单列橡树，砍完回到树根，制作木板、工作台、木棍和目标产物。核对最终木镐和 6 个台阶。 |
| 再挖3个铁矿和2个煤，缺工具就自己采材料制作。 | 按需先采石、合成石镐。核对粗铁和煤炭的实际增量，矿石方块被挖开本身不能证明已捡到。 |
| 去附近打草，收集1个小麦种子。 | 可能连续多株没有掉落。以种子实际入包为准，默认避开农田里的小麦。 |
| 帮我用橡木板盖个小房子，木板不够可以拿背包的原木合成。 | 在附近的平地选址。核对 30 块墙、25 块屋顶，北面两格高的门洞可进出，同材质库存减少 55 块。 |
| 请按刚才挖煤的路线，回到原来矿井的入口，用挖到的泥土垫回地面，不要挖新通道。 | 根据历史井口定位，重新查看当前通道，核对回到的高度、消耗的泥土和是否额外挖掘。需要有实际通路和足够垫块。 |

“凑齐”按目标库存算，“再采”需要在现有库存基础上增加。直接调用技能时，`gather_resource.count` 和 `mine_vein.count` 是目标库存总数，`craft_item.count` 是本次期望新增量，每次 1～16，整批配方可能多出。中间产物允许被后续步骤消耗。任务进行中可以发送“停止”，已放置、已合成或已挖出的物品不会自动回滚。

## 实际运行记录

在本机回环地址的官方 Java 1.21.4 服务端上，依次使用临时测试世界和自然生成世界，均为和平难度、生存模式。用另一名 Mineflayer 玩家发送游戏聊天并接收反馈，Python Agent 使用真实 DeepSeek Flash，Node Bot 通过正常游戏操作执行。服务端命令仅用于准备场地、调整起点、提供部分测试材料和核查结果。服务及数据库使用临时配置，未改动日常存档和两份本地配置。未使用 HMCL 图形客户端录制或做视觉流畅度评分。

### 布置好的资源场地

- 空背包的角色收到第一条复合指令后，约 48 秒完成六步计划。现场有一棵 5 格高直干橡树和附近石料。最后背包有木镐 1、橡木台阶 6、橡木原木 2、木棍 2。
- 接着要求 3 铁、2 煤。Bot 自行采石、合成石镐、挖矿和拾取，约 50 秒后有粗铁 3、煤炭 2。其它轮次也测过单独打草收集 2 个种子。
- 建房测试预先给了 13 根原木，加上已有的 1 根原木和 4 块木板。14 根原木制成 56 块木板，建完消耗 55 块，剩下 5 块。

### 自然地形

世界种子为 `314159265`。以下是多次调试后的分段观察，期间有重连、起点调整和补给。

1. 森林出生点在树叶上，最初接近树根时返回 NO_SUPPORT。修复下坡落脚判断、增加树冠下降检查后，从约 `(4.5,76,29.5)` 走到 `(10,69,30)` 的树根，砍得 5 根橡木并做出木斧。
2. 同一轮的连续合成曾出现本地显示 7 块、重连后为 11 块的偏差。工具停在 uncertain。修复后另给 6 根原木，复测连续合成新增 24 块，Bot 与服务端均读到 35 块。
3. 森林里打了 15 株草得到 1 个小麦种子。换到天然平原并补给 5 根原木，Bot 把原木做成 20 块木板，连同已有 35 块一起建房。约 34 秒内清理 3 株短草并完成建造，聊天中收到 16/55 和 40/55 等进度。中心为 `(-111,69,-75)`，木板剩余 0。要求出屋再收集 1 个种子后，Bot 从北门走出，种子达到 2 个。
4. 给一把石镐后，Bot 采得地下煤炭 2、粗铁 1。首次要求返回时长回执截断丢失了矿井位置。改为保留已验证的竖井坐标后，重新发出回程要求，Bot 回到 `(-110,63,-80)`，用 6 块泥土垫到 Y=69，回程额外挖掘 0 块。生命值 20，物品仍在。对房屋再次调用 `inspect_house_site`，参数为 `{"center":{"x":-111,"y":69,"z":-75},"block_name":"oak_planks","placed":55}`，返回 `valid=true`、`complete=true`。

## 流畅度、反馈与限制

- 普通寻路按脚部高度限制单步下降一格。砍树时只有从树叶接近低处才允许经过检查的最多三格下降。不会打开全局自动挖掘、搭路或跑酷。短程接近先等原导航几秒，仍在进行时只轮询该任务。
- 仅官方 `api.deepseek.com` 的 `deepseek-flash` 规划请求关闭[思考模式](https://api-docs.deepseek.com/api/create-chat-completion/)，避免短 JSON 计划耗尽输出预算。执行模型和其它服务沿用原配置。技能发给模型的观察保留步骤状态、错误、核验和库存，省去重复的逐步快照。完整账本仍供复查。
- 游戏聊天任务约 4.5 秒仍无进度时可以先回应。实际阶段提示来自同一玩家当前任务的工具回执，最短间隔 6 秒，每轮最多 5 条，去除重复阶段。单独 HTTP 调用不触发游戏聊天播报。
- 探索依赖已加载区块和有限预算。直树干技能不处理分叉、2×2 巨树。草掉落有随机性，矿物可能不可达。矿脉识别可使用已加载的埋藏方块数据。不会保证任意地形、指定数量或回程都成功。
- [简易小屋](../agent/skills/build_house/SKILL.md) 需要附近 5×5 的平地和畅通北出口，最多清理 10 株短草。地面用作地板，无门扇、家具或照明。中断后可能留下部分建筑，不会自动拆除或跨重启续建。未覆盖敌对生物、长期无人值守以及所有版本和模组。

## 回归与改动索引

本次最终回归使用独立临时副本，不加载个人配置、密钥或存档。运行回环 HTTP、模拟游戏物理和受控模型测试。Python 3.12.16 共 855 项通过，Node 24.24.0 共 298 项通过。真实游戏记录与离线测试分开统计。

```sh
# 在无个人 .env 的项目副本根目录执行，使用已安装依赖的 Python 环境
(cd agent && PYTHONPATH=test python -m unittest discover -s test -v)
(cd minecraft-bot && node --test)
```

- Python 执行与规划涉及 `agent/app/execution/manager.py`、`llm_client.py`、`memory/session.py` 及 `orchestration/{checks,planner,prompts,runtime,tools}.py`。
- `agent/skills/` 中新增 `build_house/{__init__.py,metadata.py,skill.py,SKILL.md,SOP.md}`，更新 `catalog.py`、`chop_tree/{metadata.py,skill.py,SOP.md}`、`craft_item/{skill.py,SOP.md}`、`gather_resource/{metadata.py,skill.py,SKILL.md,SOP.md}` 和 `mine_vein/{region.py,skill.py,SOP.md}`。
- `minecraft-bot/src/` 中更新 `events/{chat,progress}.js` 及 `tools/` 下的 `index.js`、`registry.js`、`building/{index,house}.js`、`crafting/index.js`、`mining/sources.js`、`movement/{index,navigation,standing}.js`。
- `agent/test/` 涉及 `test_{build_house,chop_tree,craft_item,explore_and_find,gather_resource,llm_client,memory,planner,runtime,skill_routing}.py`。 `minecraft-bot/test/` 涉及 `{agentchat,house,miningSources,movement,toolactions}.test.js`。
- 入口和工具边界见 [README](../README.md)、[工具指南](tools-guide.md) 和[可靠性记录](reliability.md)。
