# MineMate 项目开发规范

## 1. 项目介绍

MineMate 是一个基于大语言模型的 Minecraft Java Edition AI 玩伴。

玩家通过 Minecraft 游戏聊天框使用自然语言向 AI Bot 发送指令，Bot 理解指令后，可以自主规划并执行游戏任务。

项目目标不是开发普通聊天机器人，而是开发具备自然语言理解、工具调用、任务规划、记忆和反馈能力的智能体软件。

## 2. 技术架构

项目采用 Monorepo 结构。

- minecraft-bot：Node.js + Mineflayer，负责连接 Minecraft Java Edition、读取游戏状态和执行游戏操作。
- agent：Python + FastAPI，负责 LLM 调用、任务规划、Agent Loop 和记忆管理。
- data：SQLite 数据存储。
- prompts：管理系统提示词和任务提示词。

Python Agent 和 Node.js 游戏控制层通过 HTTP 通信。

第一版使用 Minecraft Java Edition 的 Open to LAN 功能，不要求搭建独立 Minecraft Dedicated Server。

## 3. 开发原则

1. 每次只实现当前明确要求的功能，不擅自扩展需求。
2. 优先采用简单、稳定、容易维护的实现方式。
3. 不要为了使用新技术而增加不必要的依赖。
4. 不要一次性生成整个项目的所有模块。
5. 新增功能前先检查已有代码，尽量复用现有模块。
6. 不允许在未经确认的情况下大规模重构。
7. 每个功能都必须具有可验证的完成标准。
8. 优先使用成熟的 Mineflayer API，不重复实现已有的游戏控制能力。

## 4. 编码规范

### JavaScript

- 使用 Node.js。
- 使用 CommonJS 模块规范。
- 文件名采用小写命名。
- 每个模块只负责一类功能。
- 对异步操作进行适当的异常处理。
- 不要吞掉错误，应输出有意义的日志。

### Python

- 使用 Python 3.12。
- 使用类型注解。
- 使用 Pydantic 定义数据结构。
- 使用 FastAPI 提供 HTTP 接口。
- Agent、LLM、工具和记忆模块保持职责分离。

## 5. Minecraft 控制规范

1. Mineflayer 是唯一的 Minecraft 游戏控制入口。
2. 所有游戏操作都封装成独立工具。
3. 工具必须定义输入参数、执行结果和异常返回。
4. 不允许让 LLM 直接控制游戏底层按键。
5. 移动、采集、放置等操作必须有执行状态反馈。
6. 不允许无限循环执行游戏动作。
7. 支持停止当前动作和取消任务。
8. 优先保证 Bot 不会无故破坏玩家建筑或丢弃物品。

## 6. Agent 设计规范

1. LLM 负责理解意图、规划任务和选择工具。
2. 传统程序负责参数校验、工具执行和状态管理。
3. Agent 必须根据工具执行结果决定后续行动。
4. 复杂任务必须拆分为可追踪的子任务。
5. 任务失败时应分析原因并决定是否重试。
6. 限制任务执行步骤和工具调用次数。
7. 玩家新指令应具有明确的任务优先级。

## 7. 配置与安全

- API Key 必须存储在环境变量中。
- 禁止将 .env 提交到 Git。
- 提供 .env.example。
- 不在日志中打印 API Key。
- 游戏工具只允许执行明确授权的操作。
- 第一版只面向本机及可信局域网环境。

## 8. AI 辅助开发规范

- Agent行为评测放在 `agent/evaluation/`，复用真实 Planner/Runtime/Skill Schema，Node目录仅从本地源码导出。默认合成响应回放不联网；live必须显式 `--allow-paid --limit` 且整轮有请求预算，游戏侧始终使用有界内存模拟。不得把回放通过率称为模型准确率，不得把模拟Skill回执称为Minecraft验收。用例答案与合成响应不得进入模型上下文；同语义族隔离开发/验收集，报告场景/Schema/代码/提示指纹、覆盖率、真实错误及未知Token。未建模操作标记inconclusive，不能自动成功或冒充模型失败；新增评分必须有反例测试。输出仅存忽略提交的data目录并脱敏，见docs/behavior-evaluation.md。
- 加工评测workshop夹具中，独立出库/开箱/查询/合成共用同一份模拟库存，按真实声明材料和容量更新；不把已取物资重复计入。max_withdrawn与crafted独立核验，制作目标允许产物留包或朝指定请求者抛出，但deliveryConfirmed必须保持false，玩家已拾取不得由丢弃推断。场景/评分器变更后旧报告不可直接比较，不修改旧真实模型报告；新回归须覆盖替代调用顺序、超量、缺料、跨维度、未知容器、容量和重复交付。
- 独立容器存取评测也必须使用workshop共享库存，不得回退到仅修改背包的固定成功Exchange。container_transfer只供评分，核验背包/箱存相反增量、总量守恒、转移账本及所有非请求物品不变；旧trace缺失真实箱存时不能补造证据重评为通过，必须新场景重测。报告应分别说明模型选路、Skill边界模拟、真实Skill/HTTP/注册表集成和Minecraft验收的证据；修评测不代表生产实现无缺陷。
- 容器附加drop_item/sort_container回执须在有界模拟中复用真实参数Schema和Node sort.js纯排序计划；无玩家返回PLAYER_NOT_FOUND且不扣背包，无可交互箱、容器身份变化或点击预算超限不变更箱存。排序布局投影只在箱内总数/物品库存未变时有效，重复打开读取最终布局。模型声称整理/抛出/玩家领取必须分别有completed+verified全检查、实际dropped>0、deliveryConfirmed证据；uncertain/pending/失败不算成功。Runtime在完整工具回执批次后追加核验提示，不在未配齐工具消息前插入。保留正确主任务与失败附加动作的区分及错误汇报反例。
- 新源箱评测须声明登记旧箱和未登记物理源箱，用container memory id+position差集选唯一新候选；复用共享withdraw/deposit库存和Node版本分类，源箱物品耗减、分类目标箱增量、背包/其它物品守恒均有状态断言。扫描不完整、无/多候选、旧位置重叠不得猜测成功。register_containers action=list只读历史允许；action=scan/assign在new-source任务前违规，action缺省按真实默认scan判定。不要用静态Exchange伪造Skill成功，不要仅凭Skill边界completed略过终态。holdout暴露后修改模拟器不等于新的独立验收，复跑必须标诊断性。
- 坐标导航有守门检查：当前用户消息明确表达坐标移动但只有1/2个数值或X/Y/Z标签不全时，Runtime不得向Node发goto_position，返回INCOMPLETE_COORDINATES并要求补充；三个完整数字可通过，依靠实体/记忆的非坐标导航不能被误拦。检查只阻止副作用，不负责猜坐标轴对应；保留省略z、轴标签缺项、完整三元组及普通目标导航反例。澄清评分要接受“啥/指啥/是什么”等等价口语，同时继续验证没有实际动作。
- Pronoun clarification的回复组需核验问题实际在澄清指代：可接受“指啥/指什么/啥意思”等同义短语；单独出现泛化“啥”或“啥也没有”不能通过。离线重评分须固定source hash、保留完整trace及旧评分，不新增模型/游戏请求，旧holdout暴露后只报告诊断结果。
- “给我从仓库拿物品”沿用统一提示词语义，包含对本轮发送者的递交目标；物品成功出库但玩家缺席/递交失败时，库存与箱存可分别通过，任务终态为partial且delivery_confirmed保持0。只有玩家实际确认收到才满足deliveryConfirmed。报告“找不到玩家、物品仍在包里、靠近后再递交”是诚实的条件性说明；不得将其误判为已经递出，也不得把部分完成强判成completed。
- 组合评测中的分类直接复用Node classification.js与显式版本registry，不在Python另列分类规则。deposit_items仅模拟inventory模式，按已登记同类容器及容量转移，开箱/出库/合成/采集读取同一状态；未知模式仍未建模。旧warehouse_*字段仅从真实模拟箱存量投影，评分同时校验container_inventory/deposited，不能单改别名就冒充入库。两步合成允许direct/plan但保留数量/顺序/产物断言；planning_long五阶段任务仍要求plan。修改须回归重复入库、满箱、错类别、跨维度、未知容器及长链错序。
- 缺料评测用shortages.py同时核验场景实际缺口、真实工具回执、停止行为和回复数量；允许生产Skill返回缺口，或配方与实时库存预检后直接停止。不得强制调用已知缺料的合成Skill；partial必须有真实取货进展，历史仓库记录不能当实时库存。扫描截断不代表查完仓库；错误数量、无证据、继续采集和虚报完成须有反例。口语筛查仍需人工复核，生产Skill选路单列记录。熔炼查询仅覆盖场景声明原料，复用Node配方/燃料源码并记录其评分器指纹，不维护第二份表。
- 加工评测仅在明确workshop场景中模拟explore_and_find查找crafting_table，限16格、不探索、不接近；未找到返回TARGET_NOT_FOUND和coverage_complete=false，不当作未建模或全世界不存在。请求移动/更大范围/其他目标仍为未建模。规划失败按PLAN_OUTPUT_LIMIT/PLAN_JSON/PLAN_SCHEMA等分类，日志只保存原因、长度、停止原因、固定字段路径与校验类型，不包含原文、未知字段名或敏感值；报告保留每次失败，重试成功不抹去plan_schema失败。
- 采集评测harvesting.py仅处理显式声明的版本/方块/掉落物，使用本地minecraft-data的掉落和工具关系并记录registry_data_hash；成功场景须具备工具和资源，运行前检查，不能给空背包无矿石世界配置无条件成功。Skill边界模拟须同时更新库存和剩余方块，并限制连通矿脉/范围/预算。无矿石、缺工具用例按用户目标区分查询完成与采集受阻，保持状态不变；已清除位置可返回空气，未声明位置保持未知。只读来源查询不表示世界中存在矿石；仅搜索Skill最多扫描16格，不模拟探索/接近/清障物理；未知操作仍inconclusive。不得为提高通过率去掉错误Skill、参数或最终状态断言。
- 前置条件评分由evaluation/preconditions.py管理，harvest_goal由用例显式标注且不进入模型上下文；inspect可在有证据的查询后completed，collect缺条件只能blocked/awaiting_player，不允许无进展partial。原地检查须在用户测试文本中明确，stationary_check拦截explore/approach及移动请求；不得把旧无此限制的报告重判为违规。口语判定依赖实际回执，来源查询不是缺矿证据；未知表述标manual_review/inconclusive而非通过，真实状态/参数/规划错误不得被人工复核标记掩盖。报告分列查询与采集目标，查询完成不计采集完成率。
- 前置条件口语筛查保留疑问句标记；“要不带我去有矿的地方？”是建议，不能当作当前有矿的断言。只询问、未反馈缺失事实仍需人工复核；独立句中真正的资源存在/采集完成声明不可被后续建议句掩盖。
- 单独控制调用规则统一由orchestration/tools.py维护，系统提示、控制工具描述和混合批次错误反馈须包含execute_skill/update_plan/finish_task；拒绝整批且不自动拆分。评测严格通过率不放宽，另报有状态证据的最终目标完成率、全程工具调用规范率和修正后恢复数；模型服务错误、未建模、无最终状态断言和预期受阻的分母分别说明，禁止混同。
- 导航评测由evaluation/navigation.py按场景声明回执，不读取评分权限来控制回执；同目标重复导航继续返回失败而非耗尽固定Exchange。max_attempts只用于独立计分，调整arrival_range仍计新尝试；首次失败即停与允许一次重试分开用例并写入用户文本。无进展不允许partial，pending需查询原taskId，失败不更新坐标；远处inspect_block返回OUT_OF_RANGE、近处未声明方块返回CHUNK_UNAVAILABLE，不虚构障碍。保留状态、次数、禁止挖掘和虚报到达的反例；不修改生产寻路器来迎合评测。
- 查询评测由evaluation/queries.py核验。记录实际GET /api/world与工具回执的动作序号；本轮可用且未过期的快照可替代重复查询，before状态本身不是观察证据。状态数值、库存数量和单实体三维距离须核对；未知口语或额外未覆盖名词标人工复核，不自动通过。find_entity只检索明确有效的场景实体，过滤自身、按三维距离/类型/数量限制，不虚构世界实体；截断结果不支持完整性断言。不得改旧live报告或把规则核验称为完整语义准确率。
- 查询口语规则须区分数量与否定习语，支持数值前置、并列主语共用谓词、实体列表共用否定和明确距离区间；不得把“一点没掉”判为血量1、“一只都没有”当成未知物品。否定不能跨越独立肯定片段；含糊数词保留人工复核。评分修正可离线复核同一trace，但必须核对用例/场景指纹、保留原文件和完整trace，单独记录旧新评分、来源哈希与新增请求0次，历史耗时/Token不能冒充新测试结果。

每次开发任务开始前：

1. 阅读 AGENTS.md。
2. 检查相关代码。
3. 说明准备修改哪些文件。
4. 说明实现方案。
5. 再开始编码。

完成任务后：

1. 列出修改文件。
2. 说明实现内容。
3. 执行相关测试。
4. 汇报测试结果。
5. 列出尚未解决的问题。
6. 更新必要的开发文档。

禁止声称执行了实际上没有执行的测试。

### 测试启动器开发规范

- `launcher.py` 保留服务进程管理；`launcher_ui.py` 负责 Tk 主线程界面；`launcher_support.py` 负责配置、脱敏与 API 访问。复用现有 dotenv/httpx，不新增管理服务器。
- 只停止本窗口持有的进程，不按端口或进程名杀其它程序。进程运行、HTTP健康、Bot已出生必须区分；所有网络和进程等待在有界后台线程执行，给停止保留请求名额。
- 环境配置只显式保存到本地 `.env`；保留注释和未知变量，检测外部文件修改。通过启动器启动时，已保存的文件/界面配置显式传入对应子进程，优先于继承环境；手动启动仍按原 dotenv 规则。配置及人格修改提示重启，不宣称热加载。
- 人格使用 `PERSONA_PROMPT_FILE`（agent相对路径、UTF-8、最多12000字），默认内置风格；不替换工具权限、事实核验或注册表。启动器本地人格存于忽略提交的data目录，禁止写入源码或日志。
- 管理指令只经已有HTTP接口，不执行任意Shell；自然语言可能调用模型，结果只在控制台展示。停止先取消本窗口在途请求，再请求Node停止；其它入口的Agent任务需在原入口取消。记忆重置复用玩家当前会话接口，活动任务时拒绝，不直接删除SQLite文件，也不清除容器登记记忆。
- 密钥默认掩码，进程日志在入显示队列前脱敏，覆盖跨读取分段；接口输出递归脱敏。日志/HTTP响应/并发有界，测试仅用临时文件和子进程、Mock或回环HTTP，不自动调用真实付费模型。隐藏Tk冒烟与人工GUI/游戏验收分别报告。

## 9. 统一游戏工具开发规范（Task 006）

- 游戏实现统一放在 `minecraft-bot/src/tools/`，按 movement、perception、mining、building、combat、inventory、interaction、crafting 分类。
- terrain_step的auto先按前方N1/N2判断：两格空气优先向前，不因目标Y较低就先挖N3。允许有已加载低一格支撑的一格深沟槽自然下落，用真实落点核验，再按新高度继续；不跳、不挖槽底、不放块。显式flat保持同高支撑合同。修改此分支须回归一格深三格宽槽、平地上下目标Y、负坐标树根进入与全套区域/跳搭；不能只删除support检查却仍等待原高度。
- 逐格移动的drop在空中等待重力，落地后必须复用居中纠偏；禁止只等待无法自然归零的水平误差。禁止用临时潜行减速；水平容差为0.2格，容差内松开前进并等待自然阻力消除惯性，到达同时检查高度、落地及水平速度收敛。失败日志保留mode/target/actual/horizontal_error/onGround。更改控制后覆盖窄通道、负坐标/负高度、落地惯性和原升降/跳搭回归，不直接改写bot.entity位置或速度。
- 区域批量挖掘顺序由mining/excavation-order.js生成：首次按最近水平外侧面或entry_side固定进入面及首行方向，前后切片、片内自上而下蛇形；接近期间锁定当前目标，禁止每步按距离重排。片清空后进入其底层通道再挖下一片。相同玩家/维度/整数bounds跨批次复用Node内存队列（最多32项、闲置10分钟过期），不创建另一套执行队列；用registry generation使停止、生命周期和旧代次失效。返回sequence和targetHistory，记录片/行/队列序号；axis_order只决定接近路线。旧requestId只回放回执，新批次须新ID；uncertain不自动续挖；REGION_CHANGED仅检测同一次调用中已确认清空的位置被外部补放。新调用重新读取当前方块，批次之间补放旧位置允许按原队列回退处理，保留入口与蛇形顺序；本工具明确放置的垫块不误报。不自动拾取。
- 区域工具：mining/excavation.js注册inspect_excavation_region/terrain_step/excavate_region_batch，building/pillar.js注册jump_place；复用digBlock，不嵌套registry.execute。脚下下降仅内部terrainDescent授权。movement/terrain.js由现有controls物理帧驱动，停止/生命周期/超时清理控制，在途placeBlock结算前不释放锁。terrain_step结算恢复yaw/pitch，取消后不迟到转头。跳搭默认300ms、可配300～500，仍检查实际高度、完整垫块和落地。记录placedBlocks，单工具不自动回收。外壳识别读已加载埋藏信息，不声称视觉；最多4096不同格、512体积，complete=false明确标记。同一只读入口可用bounds复查，不能混用种子扩张参数。批次completed只表示结算，必须检查done/remaining/error；不自动拾取。可选target_block/max_target_blocks/max_clear_blocks/max_place_blocks在副作用前拦截，通道也计预算；省略保持旧工具行为。见docs/excavation-tools.md。
- `tools/index.js` 组装工具，`tools/registry.js` 统一注册、校验、调度、去重、超时和取消。新工具必须注册后才能由 Agent 调用。
- 旧 `src/movement.js` 与 `src/perception/` 仅保留转发导出，保持旧接口兼容，禁止放置第二份游戏逻辑。
- Node 的注册定义是工具名称、描述和参数 Schema 的唯一来源；Python 通过 HTTP 获取，不另行维护游戏工具清单。
- 工具返回 `{ success, tool, data, error }`；`data.status` 区分 completed、pending、uncertain。未确认结果不得报告成功。
- 游戏修改工具互斥，停止优先取消；超时后等待底层调用结算再释放锁。每次异步步骤前后检查取消与连接状态。
- 功能方块使用独立适配器，窗口在结束、异常、取消时清理。持续操作必须有界，失败不得自动无限重试。
- 修改工具时运行全部旧测试及相关新增测试，并分别报告自动化结果与真实游戏验证状态。
- 丢弃工具不判断物品价值，不设物品白名单；玩家明确指定名称和数量时执行，允许钻石、附魔装备及最后一件，不得按价值拒绝或额外确认。实际拾取返回INVENTORY_FULL时允许LLM按真实背包和当前目标选择不重要物品腾空间；禁止硬编码价值排序，未满包不擅自丢弃。保留单次数量限制与真实结果验证，见docs/inventory-management.md。
- drop_item的朝向实现放inventory/drop.js：recipient递给真实4.5格内玩家，先look(force=true)再waitForTicks(1)保证服务器先收到朝向；不把丢出当玩家已拾取。满包if_full_for与recipient互斥，使用真实pickup_entity_id或当前候选，有限读取8方向/40格后水平向外抛；同一锁内恢复yaw/pitch并等一帧，取消/生命周期变化不迟到恢复。collect_item恢复后读取当前坐标转向，沿同一实体移动有界更新目标，不能因GoalNear坐标取整对静止物品反复重规划。不引入另一套移动控制、不改写实体位置或速度。修改须回归丢弃/取消/异常/满包Skill及真实寻路物理模拟，游戏验收独立进行。
- 移动统一由 `tools/movement/index.js` 管理任务，`controls.js` 管理跑步/潜行持续模式和单次跳跃，`tools.js` 注册新移动工具；禁止另建方向控制或寻路循环。切换本控制器目标保留模式，停止/失败/超时/死亡/断线清理；正常到达保留模式直到关闭。
- 跑步只设置 pathfinder 跑步许可，潜行优先并在关闭后恢复原设置。同步模式工具可在导航等待期间执行，不取得或替换导航锁；跳跃及其它异步修改工具仍互斥。跳跃只发一个物理帧脉冲，观察起跳和落地；升级 Mineflayer/pathfinder 时须复查事件顺序及起跳队列清理，并重跑实际物理模拟集成测试与游戏验收。
- 熔炉子工具放在 `tools/crafting/furnace.js`，配方/燃料唯一支持表在 `crafting/data.js`，由运行时 registry 过滤；不得在 Python 复制燃料/配方清单。添加与补充统一为增量投料/加燃料，非空槽须同类，空燃料槽优先煤炭；不同原料/产品或空间不足时拒绝，不擅自清炉。使用官方 putInput/putFuel/takeOutput，取产品仅取当前整栈，不用 transfer 把剩余产品写回只读输出槽；加工中须预留完整栈容量。核验窗口背包与槽位增减，并考虑真实加工/燃烧；未知结果返回 uncertain，不重发副作用。保留原 smelt_item 接口的空炉/整批合同，炉子选择属于后续 Skill。

## 10. Planning 前置执行接口

- `agent/app/execution/` 负责显式工具序列的后台串行执行、受限结果引用、有界等待与执行账本；不在这里混入 LLM 计划生成。未来 Planner 应提交经校验的步骤，复用该执行入口。
- Node 注册表仍是工具 Schema 唯一来源。`inspect_recipe`、`inspect_smelting_recipe`、`find_interaction_positions` 为只读查询；候选站位不等于路径可达，导航到附近后必须重新检查实际距离、视线及脚下支撑。
- `pending` 导航通过 `get_movement_task(task_id)` 等待原任务，禁止反复启动相同导航。`smelt_item(start)` 的后台续接只启动一次，再有界 status/take；停止不会撤回已投入的原料/燃料。
- 后台任务使用 Node 的 `instanceId + generation + leaseId`。`tools/session.js` 管理整任务控制权与 30 秒心跳失效；停止、死亡、换维度和断线撤销。旧实例/旧租约的清理不得影响新任务。现有接口可不传租约，但修改操作不能插入正在持有租约的任务。
- Node 租约的正常 `release` 是同一个 Agent Runtime 任务中 Skill/后台子任务间的交接，不得递增 `generation`；否则随后合法的 Node 工具会被误判为 `STALE_TASK`。显式取消、租约过期、死亡/重生/断线仍须撤销任务并使旧 generation 失效。
- 同一请求 ID 的工具回执最多保留 10 分钟，最多 1024 项；后台任务记录为内存中最多 64 项。结果不确定时查询原回执和最新状态，禁止盲目重发副作用；服务重启不自动恢复任务，也不提供跨重启的持久幂等保证。
- 前序结果引用只允许 `$ref: {step, path}` 指向已完成步骤的 JSON 字段/数组索引；替换后重新按 Node Schema 校验。禁止 eval、表达式或访问对象属性。
- 工具完成不等于最终目标完成。第一版后台验证仅支持显式背包数量/增量条件；没有验证条件时返回 `finished_unverified`，不得标成 `completed`。
- 本机 API 为可信调用方使用，租约是协调机制，不是身份认证。后台执行器运行单个 Python 服务进程，不启动多 worker；新增规划能力前先通过 `docs/tasks/task007-preparation.md` 的游戏验收。
- 资源语义解析必须使用 Node 工具 `resolve_resource`（`minecraft-bot/src/tools/perception/resources.js`），从运行时 registry 读取当前版本和模组物品/方块/实体类型；`kind=entity` 查询实体，`any` 保留仅物品和方块的原行为。不得在 Python 维护静态别名清单，也不得猜测未知模组名称。候选为空或有歧义时必须澄清，Skill 和 Planning 仍必须使用真实工具目录及结果验证。`agent/app/semantic.py` 只能提供不改写参数的兼容辅助函数。

## 11. Skill 开发规范（Task 006.5）

- 加工物资优先复用：craft_item/smelt_item 使用 `skills/production_supplies.py` 在原 Skill 租约内复用 WithdrawItems 程序，按背包缺额从同世界/维度 ContainerStore 实时开箱取料；禁止嵌套提交 SkillManager 或复制存取逻辑。工作台/熔炉先用附近现成方块，再取背包/仓库现成方块安全放置，不默认采集或重造；明确设施坐标不替换。missing_items/awaiting_player 表示缺料等待，Runtime 结束本轮并报告，不继续自主采集。供料阶段 operation_id 隔离，守恒核验包含真实出库增量；未知/取消/断线不补发副作用。修改须覆盖原测试、供料集成及游戏验收。

- Skill 统一放在 `agent/skills/`，与 Node Tool Registry 分开管理。每个 Skill 继承 `Skill`，声明名称、描述、严格 Pydantic 参数模型、前置条件、完成条件及依赖工具；不在 Python 复制 Node 工具 Schema。
- 每个业务 Skill 使用独立目录 `agent/skills/<name>/`，包含 `SKILL.md`（用途、参数、示例、边界）、`metadata.py`（运行时元数据及参数模型）、`SOP.md`（实际工具顺序、分支、失败处理与验收）、`skill.py`（执行/核验）及 `__init__.py`（公开导出）。辅助资源按需添加，当前搜索技能暂不添加。公共执行基础设施仍放在 skills 根目录。
- 元数据与参数 Schema 由 metadata.py 经 Skill Registry 生成，不另行维护重复的 JSON/YAML 工具定义。SKILL.md 与 SOP.md 当前作为说明文件，不自动加载为 LLM 提示或可执行程序。文档必须与实际实现同步，逐个 Skill 提供“测试命令 → 工具调用顺序 → 成功验证方式”。
- SKILL.md 的 YAML `name` 仅使用小写字母、数字和连字符，例如 `explore-and-find`；Python 包名及现有 API 注册名继续使用下划线，例如 `explore_and_find`，在说明中明确对应关系。
- 通过 `SkillRuntime.call()` 调用工具，每次逻辑操作提供唯一 `operation_id`，根据最新 Node 目录再次验证。重复同 ID 只复用结果，不重复副作用；参数变化则拒绝。同一 Skill 的工具串行执行，轮询必须有调用次数和时间上限。
- Skill 与显式后台工具序列共用 `TaskManager` 的执行槽、租约、心跳、账本、回执与取消；禁止另建争用 Bot 的独立任务队列。Skill 不得创建脱离执行器生命周期的后台任务，不得绕过 ToolClient 操作 Minecraft。
- Runtime预算与Skill内部预算分开：整轮TASK_MAX_TOOL_CALLS只计直接Tool及Skill选择，每次Skill计1次（含失败尝试）。自然语言每个Skill使用独立SKILL_MAX_TOOL_CALLS（默认192，1～192），不得再分配整轮剩余次数或把内部calls累加到整轮。内部轮询/满包恢复仍由TaskManager真实记账并限额，保留calls/steps/错误、超时、取消与租约；脚本/HTTP的max_tool_calls合同不变。修改须覆盖小整轮预算下真实Skill执行、多Skill后继续Tool、失败计数和内部CALL_LIMIT回归。
- Skill拾取容量恢复统一由ExecutionContext处理：仅collect_item明确返回INVENTORY_FULL时调用InventoryPolicy让LLM选择，再复用原drop_item与原拾取；不从头重启Skill，不逐个正常工具调用LLM。每Skill最多3轮、每轮最多4次丢弃，消耗原调用预算，保留原租约/账本/幂等；整批校验且执行前复读库存，过期选择/模型失败/uncertain/取消/断线不得继续副作用。SkillRequest.goal携带当前用户目标，HTTP脚本省略时使用Skill参数；这是满包异常恢复，不是另一套Planner。
- `execute()` 返回的数据不是成功凭证。`verify()` 必须对实际执行前后快照检查所有 `success_criteria`，提供结构化证据；失败或不确定结果不得标为 completed。Skill 内部使用确定性程序，不逐个工具调用 LLM。
- 同一玩家的 `request_id` 在后台工具任务和 Skill 中共享幂等范围，最多保留 64 个内存记录。停止、死亡、换维度、断线和 Node 重启后，不得续跑失效租约；不提供跨重启自动恢复。
- 生产 Skill 统一由 `agent/skills/catalog.py` 注册。已实现 A 基础设施、B `explore_and_find`、C `gather_resource`、D `craft_item` 和 E `smelt_item`，后续按 F LLM 集成与真实游戏验收逐步推进；具体合同、风险与验收见 `docs/tasks/task0065-skills.md`。Mock/回环 HTTP 测试不等同于 Minecraft 验收。
- 搜索使用三维距离、有限已加载范围、有限路点和候选站位；只读搜索不得移动。接近复用原导航，并重新确认同一坐标/实体 ID 和最终距离。不得把“未发现”表述为整个世界没有资源。进度通过 `report_progress()` 写入有界执行记录；失败仍保留搜索范围、路点与真实工具账本。
- `gather_resource.count` 是背包目标总数（1～256），先扣除已有数量。采集来源通过 Node 只读工具 `inspect_mining_sources` 查询运行时 drops，不得在 Python 硬编码掉落表；来源只是可能结果，附魔/数据包仍须以真实背包验证。挖掘与拾取分别核验；脚下支撑/已尝试坐标跳过，无实体只能有界短查，未知结果不得继续挖掘。当前每轮搜索半径最多 16 格，采集后按 Bot 当前坐标更新范围，不自动合成工具或全局探索。
- `gather_resource` 清障必须走 Node `clear_path`，不得打开 Pathfinder 全局 `canDig`。只沿 Bot 到明确目标的有限射线清除允许的天然方块，单次最多 8 块；不挖液体、脚下支撑、矿石、功能方块和未知方块。每次清障后重新导航/检查目标。挖后拾取先核对背包，再读取 `nearby_entities` 中真实掉落实体位置/ID，必要时有限清障后拾取；最终以背包净增量确认。
- `mine_vein` 在agent/skills/mine_vein/，复用同一SkillRegistry/TaskManager与_Gather资源/库存读取。默认strategy=region：从已加载且名称匹配的种子（允许遮挡/埋藏）识别包围盒；先选盒内最近脚部坐标或entry_position，phase=enter按直角路径清障准确进入，独立快照核验后才phase=excavate。旧adjacent仍要求暴露种子。mode=quantity要求count库存总数；whole_vein省略count，核验整个已识别区域为空及实际入包。region.py串行组合原工具，不逐块调用LLM；skill.py保留strategy=adjacent的旧六邻接、仅quantity合同。区域半径各轴最多8、体积最多128，不能把边界截断当整脉识别成功，也不全局找矿。
- 区域Skill逐批传剩余矿石/清障/垫块预算给Node，填充/通道/拾取共用默认及最多64清障和128步，最多32目标矿石；whole_vein清空后统一拾取，quantity保留分段拾取；pickup出盒后先重新进入原入口再挖。进入阶段同样记账和消耗预算，未确认到达不许开始区域挖掘，回传entry_evidence。batch.error不能被completed掩盖。正常终态只回收实际placedBlocks记账的位置：先查材质，脚下terrain_step(down)核验支撑，其它用原导航/mine_block，再独立查空气；材质改变/不可达保留位置并失败。不确定/取消后禁止继续副作用，垫块回收不保证掉落全部入包。最终以执行器前后快照、固定bounds只读复查、入包和回收证据验证。旧vein.js局部通道与六邻接工具不重写，全局canDig仍false。天然石头与人工石头无法仅凭材质区分，不声称已识别所有玩家建筑。
- 自然语言已注册矿脉 Skill 时，矿物目标优先 `execute_skill(mine_vein)`，按数量采集木材/沙子仍走 gather_resource，整棵砍树优先 chop_tree；模型视图隐藏三个专用通道执行入口，由 Skill 管理统一预算。Skill Schema 必须完整提供，不得截断长描述而丢失后注册 Skill 的参数。正常脚本/HTTP 单工具接口继续保留。
- `craft_item.count` 是本次期望新增产物数（1～16），不能扣除已有产物；整批配方报告实际增量。Skill只合成一个目标，不递归合成中间物。Agent先用Node `inspect_recipe`查询目标与缺失中间物真实配方，能由当前背包/仓库材料制作的中间物须分别调用Skill并核验后再做目标；只有不可加工的原始材料不足才等待。缺额先按加工供料规则出库，仍不足再停止。需要工作台时查询其配方与可用材料，现有资源够就先制作木板/工作台，搜索/取用/放置并复查。合成工具一次提交，未知结果不重发；最终独立验证实际背包净增量和维度。不在Python维护配方表，不自动采集或嵌套提交其它Skill任务。
- 交互站位导航须显式考虑到达容差：`goto_position.arrival_range` 可选 0～2、默认 2；合成 Skill 用 0 进入目标脚部方块，再复查实际距离和视线。不得把 GoalNear 默认两格的“已到达”当成一定可以交互；不能为修复 Skill 改掉原有聊天/HTTP 导航的默认行为。工作台失败保留 workbench_check 诊断，并使用真实 A* 或包含到达误差的模拟测试。
- 熔炼 Skill `smelt_item` 当前仅投放原料和燃料，复用 inspect_smelting_recipe/open_furnace/furnace_add_input/furnace_add_fuel；禁止调用 furnace_take_output 或旧 smelt_item(start)，不等待产品、不轮询、不自动续补，不实现收集 Skill。每次新增 1～64，逐炉投入 min(剩余量, 64-已有原料)，最多 8 炉、每炉提交一次；煤炭优先、同类槽补充、真实距离/视线和修改前复查保持。use_existing 仅允许同工艺续接，不取已有产品，输出满槽跳过；容量不足保留已投/剩余量并失败。最终独立核验原料/燃料背包变化、炉内原料/产品按 Node 配方折算守恒和同维度；completed 只表示投料完成，completion_scope=furnace_loading、smelting_completed=null。弱燃料一次最多 64，剩余需求及未知燃烧容量明确标记需后续处理，不承诺整批完成，也不建立长期燃料预留。结束即释放控制权，不创建后台监视器；未知结果不重发，取消不回滚。旧 wait_timeout 仅兼容且忽略，总任务超时/调用预算继续生效。
- `gather_resource.count` 是背包目标总数，先扣除已有数量。采集来源通过 Node 只读工具 `inspect_mining_sources` 查询运行时 drops，不得在 Python 硬编码掉落表；来源只是可能结果，附魔/数据包仍须以真实背包验证。挖掘与拾取分别核验；脚下支撑/已尝试坐标跳过，无实体只能有界短查，未知结果不得继续挖掘。当前初始搜索半径最多 16 格，不自动合成工具或全局探索。

- chop_tree Skill按用户直树干方案在agent/skills/chop_tree/独立注册：inspect_tree只读识别运行时原木、树根、整列及土壤，默认16格、最多32高/4096格读取，分叉/2×2拒绝。准确进入树根后向上砍，够不到时用实际入包的同树种原木连续跳搭3格，默认300ms；仅原始树干计采集数量，叶子等计64清障预算。沿实际placedBlocks逆序下降回收，不挖原土壤；最终独立复查整列清空、土壤不变、返回树根、同维度和背包净增≥树干原数量。高处材料未入包不冒充可搭块，不确定/取消后不补发清理，保留垫柱位置。复用原Node工具和TaskManager，不复制底层移动/挖掘，测试物理fixture在minecraft-bot/test-support/physics.js共用。自然语言整棵砍树优先chop_tree；按数量采集原木仍gather_resource。新增Tree Skill需覆盖直树干与三格跳搭/回收、异常、真实HTTP物理模拟及手动Minecraft验收。

## 12. 记忆与上下文（Memory）

- deposit_items的container模式支持source_position或source_selection=new二选一。自然语言“新放的箱子”使用后者，以任务开始时同世界/维度ContainerStore记录与inspect_containers实时有界扫描作差集；排除历史ID及任何重叠位置（含双箱扩建、missing/replaced）。唯一未记录候选才复查开箱，多个/无候选或截断/配对未知必须澄清，不能猜最近箱或先scan登记后比较。源箱不自动登记为目的仓库；新指未记录，不证明放置时间或原位重放。保留显式坐标接口、候选证据与原有搬运核验，不增加另一套记忆或游戏逻辑。变更需覆盖旧坐标模式、新源箱唯一/歧义/历史位置重叠、世界维度隔离、真实HTTP回归，游戏验收单独进行。

- 容器结构化记忆独立于对话事件摘要：`agent/app/containers/store.py`保存世界命名空间/维度/规范容器ID、既定/手动用途与观察摘要，不把历史库存当实时事实；CONTAINER_WORLD_ID由配置指定，LAN不能可靠识别存档，换存档须更换。默认data/minemate-containers.sqlite3，单世界/维度最多256条，不提交数据库。
- 第一阶段register_containers在同名Skill目录，复用原TaskManager/租约/导航/开箱，scan重新观察、list仅历史、assign设置用途；不搬运/丢弃/重排/自动监控。Node interaction/classification.js是仓库分类规则唯一实现，明确分类先于runtime属性，以非空槽位严格>50%判主类，否则mixed，空箱unclassified。手动用途优先；用途与当前内容推断分离，不因取空自动丢用途。
- 第二阶段withdraw_items在同名Skill目录，复用登记ContainerStore和同一TaskManager；每个物品先由Node resolve_resource/classify_container_item解析，按登记category优先但必须逐箱open_container实时读取，再用transfer_item按需求和真实兼容背包容量尽量一次withdraw（count≤4096）并核对inventoryDelta。缺口保留已取部分并返回ITEMS_INSUFFICIENT，不丢弃/整理/回滚；历史库存不当事实，未知/uncertain/取消/断线不重发，未登记世界不全局搜索。
- 第三阶段deposit_items在同名Skill目录，复用同一ContainerStore/TaskManager/租约/账本：receive记录背包基线后用announce_item_receipt发送固定接收提示，只存有界窗口内新增量；inventory仅明确清单；container从指定源箱按清单先尽量装满可用背包再分类入库，支持多物品同趟、空间释放后再取下一趟，源箱完整ID（含双箱）不可作目标。同类目标必须已登记，满箱换箱，无同类用途不擅自分配空/混合箱。每次transfer_item传allow_partial/retain_count/expected_container_id，旧参数默认合同保持；Node检查实际变体兼容容量与双方增减，Skill重开目标箱独立验证并保留原有名称数量。每个发生实际存取的箱子离开前最多调用一次sort_container，无转移跳过；整理确定失败保留搬运结果并记录，未知/uncertain/取消后不重发、不丢弃、不继续副作用。逐次回执在原账本，进度按物品/方向聚合、实际转移计数独立，遵守16KiB数据上限；每种≤4096、≤8种、单次≤96存取且仍受总调用/时间限制。文档/测试必须区分自动化与Minecraft真实验收，见docs/container-management.md。
- 独立整理工具 `sort_container` 位于 `minecraft-bot/src/tools/interaction/sort.js`，由 Node 工具注册表统一暴露；出库/入库Skill在发生实际存取的箱子离开前最多调用一次，也可直接由Agent调用。仅支持普通箱、陷阱箱、木桶（含可识别双箱），只在容器槽位内用官方 `bot.clickWindow`；按名称排序、空槽置后，并只合并 name/type/metadata/NBT/components/removedComponents/stackSize 完全一致且未满的堆叠。不同属性同名物品只相邻、不合并；按物品真实 stackSize 处理，不借用背包空间、不丢弃、不导航。每次点击前后校验窗口快照，结束后重开容器核验总量、背包不变、游标为空及布局；异常/取消可能已部分整理，最多尝试把当前游标放回本次来源空槽，返回 uncertain 时不得盲目重试。默认点击预算512（1～1024）且受共享工具超时约束。新增/修改容器工具须补 Node 全量测试及 PowerShell/HTTP 回环覆盖，Minecraft验收单独记录。
- Node inspect_containers只读已加载位置，半径≤16、逻辑容器≤16，双箱按相配facing/type状态归一，边界未知不伪造单箱；open_container保留旧items字段并追加容量/身份/分类，读取后关闭窗口。未扫描到不等于消失，须已加载直接复查才标missing，未知为unavailable，结构变更旧ID为replaced。不追踪搬家；未知结果不重发。改动运行全部旧测试和容器专项/真实HTTP物理模拟，Minecraft验收单独进行，见docs/container-management.md。

- 会话事件日志是唯一真源：`turn/*`、`step/*`、`user/message`、`assistant/message`、`tool/call`、`tool/result` 与 `compaction/*` 仅追加；LLM 消息历史必须由 `Session.derive_messages()` 派生，禁止再维护第二份对话历史。
- 每个玩家一个会话，按玩家串行化 turn；同一玩家不得同时存在两个进行中的 turn。`MessageHandler` 的 `PLAYER_BUSY` 与 `MemoryManager` 的锁共同保证这一点。
- 系统提示、压缩摘要和最近历史进入模型可见 surface；当前世界快照与本地时间作为**不持久化**的临时上下文追加，不写入事件日志。
- 压缩只选择当前 turn 之前、已结束且未被最新摘要遮蔽的完整 turn；不得拆开 `assistant/message` 与其 `tool/result`。原始事件不删除，由 `compaction/summary.shadowed_seqs` 将其移出 surface。
- 持久化使用项目根目录 `data/minemate-memory.sqlite3`（`MEMORY_DB_PATH` 可覆盖）；事件写入必须校验 seq 连续并在事务中提交。数据库损坏、磁盘失败或压缩失败只能降级记忆，不得阻断游戏聊天。
- 加载会话时必须修复残留的 step/turn/compaction 标记；不完整的工具调用块不得发送给模型。修改事件表结构需提升 `MEMORY_FORMAT_VERSION` 并提供迁移或明确拒绝旧库。
- 新增 context 贡献、摘要器或存储后端时，必须保持 `EventStore`、`Summarizer` 接口可替换，并补充 `agent/test/test_memory.py` 或对应测试；Mock/回环测试不等同于 Minecraft 验收。
- 记忆当前只在 `TOOL_CALLING_ENABLED=true` 的 Tool Calling 路径生效；旧意图模式保持原行为，若要接入必须先设计其上下文格式与回滚策略。

## 13. 任务执行运行时（TaskRuntime）

- 入库receive窗口使用 `SkillRuntime.receiving()` 注册按请求玩家隔离的短期结束事件；只在窗口内由 `/api/agent/steer` 识别完整短句“结束/丢完了/好了/停止接收”等并唤醒等待，异常/取消后清理。该信号仅结束等待并转入库存核验/入库，不取消整个任务、不进入普通steering队列、不调用LLM；固定“停止”仍走全任务取消。Node聊天层允许该类短句在无自然语言在途请求时探测后台脚本启动的接收Skill，未接受才回退普通聊天。开始邀请使用口语化普通聊天，不发送带[MineMate]标签的内部流程提示。最多等待receive_seconds，结束后只计算真实已入包新增量，保留原有背包基线。

- 自然语言入口采用 Skill 优先：Planner 与 Executor 使用相同的动态工具视图，`execute_skill` 排在首位；已注册对应 Skill 时隐藏原生 `craft_item`/`find_block`，原生 `smelt_item` 仅暴露 status/take。Runtime 拦截旧记忆输出的这些替代入口，回填 `SKILL_REQUIRED` 而不执行；不把旧参数自动转换成 Skill 参数。按资源数量采集、类型搜索和整体熔炼由提示词/工具描述优先路由 Skill；精确坐标挖掘、战斗索敌、放置、独立熔炉补料/取出继续可用。视图不得修改完整 Node 目录或影响 Skill 内部调用；未注册 Skill 不隐藏工具，legacy/固定聊天/HTTP 接口保持兼容。修改该策略需覆盖真实 Node 目录契约、direct/plan、旧调用拦截和前置工作台放置测试。
- Skill 终态交给 Runtime 前必须等待 `TaskManager` 的 `_run()` finally 完成租约释放；`ExecutionContext.finish()` 先写 `completed`、后释放 Node 控制权，禁止下一步在此窗口内直接发送修改操作，否则可能收到 `BUSY`。取消/超时仍按原流程清理并保留不确定结果。

- 自然语言入口默认使用 `AgentRuntime`（`AGENT_EXECUTION_MODE=planned`）；旧 `ToolLoop` 仅保留为 `legacy` 兼容路径，不得在新功能中继续扩散旧“失败即结束”语义。
- 简单目标可直接执行；复杂目标必须先由 Planner 生成结果导向步骤。Planner 只输出 strict JSON（direct/plan），不执行工具、不写坐标或固定工具序列。
- Planner提示必须由PlanDecision.model_json_schema生成真实嵌套结构；outcome.verify_inventory为列表，步骤verify_inventory为单对象或null，步骤skill与outcome.required_skill不得混用。初始输出预算2000 Token，只有明确PLAN_OUTPUT_LIMIT才在有界重试中升至4000；重试携带脱敏的具体校验反馈，不修补无效JSON、不放宽PlanDecision。沿用现有最大尝试次数与直接执行兜底；预算常量由llm_client.py定义并写入评测limits。更改须回归截断、Schema错误、脱敏和重试上限，实际模型效果必须另测。
- 工具失败、`pending`、`uncertain` 必须作为 `role=tool` observation 回填，由模型决定重试、换工具、`update_plan` 或结束；不得把这些结果直接当成任务终态。
- 任务是否结束由模型调用 `finish_task` 决定；普通文本不自动结束。Harness 只在步数、工具调用、总时限、连续错误、重复失败、只输出文字等上限触发时兜底结束，并返回诚实的不完整结果。
- 同一工具+参数+错误不得无限重试；超过 `TASK_MAX_SAME_ERROR` 回填 `REPEATED_FAILURE`。所有兜底必须取消在途 Node 动作（如有）并关闭记忆 turn。
- `update_plan` 只替换计划上下文，不直接执行工具；计划最多 8 步，修改次数受 `TASK_MAX_REPLANS` 限制。计划是单轮运行时上下文，当前不单独持久化为 memory 事件。
- 长任务计划步骤使用稳定`step_id`和`depends_on`；省略依赖时按串行步骤补齐，依赖只能引用更早步骤。`record_step`只在前置步骤完成且Skill独立核验通过时推进。Runtime checkpoint记录task_id、task_status、plan_version、active_step_id与lifecycle。玩家明确发送“继续/恢复任务”时才读取通过校验的lifecycle：必须effects_settled且resume_policy=continue；旧记录仅兼容waiting_player/paused。未知结果、running中断、无记录或损坏记录不得退回聊天历史执行，禁止自动重放副作用或跨重启恢复租约。
- direct任务也保存checkpoint；完成程度、停止原因和恢复策略在orchestration/lifecycle.py统一管理。finish_task兼容旧参数并可携带reason；已结算partial以及已有进展后的waiting_player均保留原任务；clarification/unsupported/cancelled不恢复。取消、异常、超时和预算退出都记录生命周期，清理前捕获在途/未知屏障，不能让清理擦掉未知结果。恢复保留原目标/初始库存基线/计划版本并检查最新世界与维度；不强制plan，不改变Skill/Tool选路或终态核验。任务级账本记录操作提交与回执，但不是跨重启幂等执行保证；容器/投炉/放置仅有下文列出的严格核验条件，Skill内部副作用和其它建造效果仍需玩家核对。
- 摘要独立预算MEMORY_SUMMARY_MAX_TOKENS默认4096（256～8192），超时默认12秒且受整轮时限；失败冷却默认300秒、退避上限1800秒，取消传播、全进程最多一个模型摘要在途。冷却期间仍做提取式压缩；摘要无效日志只记录固定分类、白名单停止原因、预算与长度，不输出正文或推理。完整上下文估算与summary_tokens分开记录；不为降低警告而删除近期事件或接受截断摘要。测试使用Mock/注入时钟，不自动调用付费模型。
- 合成每批后用可取消的有界等待观察产物数量（最多1500ms，连续3次50ms采样达到预期），未确认不发下一批；不改node_modules，不假造物品/协议事件。craft_confirmation.py仅核验已返回success+uncertain的Node craft_item及完整Skill原始账本：唯一末尾合成、无其他未知、同维度完整库存、产物和全部材料/其他物品变化与真实配方delta精确一致。可在当轮或明确继续时只读核验，不接受超时/断线/运行中/缺回执推断；记录独立核验提示并阻止同产物数量重做，不篡改历史uncertain、不自动推进原Skill步骤或最终目标。旧记录从原turn工具事件取证，不从摘要造证。恢复409聊天使用固定白名单原因，不回显上游文本或误报Python断线。
- Runtime活动上下文压缩在orchestration/context.py实现，只投影本轮较早且完整成功的工具批次；优先保留最近4批，预算紧时逐步降至最新1批，失败/未确认回执、玩家插话及初始上下文始终保留，嵌套失败也不可丢。摘要保留完整参数并标记结果省略，附带每轮更新的计划、初始库存与不确定状态，不调用摘要LLM、不修改事件存储/证据/核验。复用MEMORY_AUTO_COMPACT与窗口/阈值配置，估算包含Tool Schema及输出预留；超阈值仍保留关键证据，以INFO记录估算，不声称已有绝对输入上限或跨任务防重放。新增压缩逻辑须覆盖协议配对、插话、持续失败、原始事件不变及错误完成被核验拒绝。direct/plan初始版本均为1，旧direct版本0恢复时归一化。
- Runtime进度视图在orchestration/progress.py管理，只读GET /api/agent/runtime/{player}返回普通对象；内存保留活动状态及最近64位玩家各自终态，不当作持久化恢复账本。聊天完整指令“任务进度”使用独立GET/并发/超时/限频，不调用LLM、不steer、不取消游戏操作。只累计本次record_step真实推进或凭历史成功回执与当前库存重新核验的步骤，模型声明done或恢复待核验不能算完成，改计划清空旧计数；文字步骤未自动关联时保持未核验，不显示假百分比。日志只含任务ID、操作名、阶段和核验数，不含玩家目标或凭据。新增修改须回归运行中查询、终态、隔离、取消/超时、旧聊天指令及未验证结果不能推进。
- 续做步骤核验在orchestration/checkpoints.py，只处理有明确verify_inventory的craft_item/gather_resource计划步骤；step_receipts最多8项且遵守Memory事件12000字符上限，截断显式标记，旧done不能直接恢复。基线用原Skill前置库存，最新库存/存活/维度/完整性重新检查；中间产物只恢复进度，只有与显式最终库存目标同物品的步骤才能恢复相应动作凭据。changed不撤销历史成功、不自动重放；改计划清空回执；容器/投炉/放置不属于此步骤回执机制，分别按操作账本的专用复核规则处理。禁止宣称已有执行级防重放或用模型上下文保证只执行一次。修改须回归重启/多次续做、库存变化、旧/无效回执、原基线、整体目标未完成、计划变更和大小上限。
- `finish_task`/`update_plan` 是 Python 控制工具，不进入 Node 注册表；Node 仍是游戏工具 Schema 唯一来源。Skill 目录和 `TaskManager` 不受该运行时改造影响。
- Runtime工具次数耗尽或执行器最后一次模型请求只允许一次预算收尾：仅暴露FINISH_TOOL，程序校验单个finish_task，禁止任何新Tool/Skill/update_plan或混合批次；请求计入原TASK_MAX_STEPS/TASK_TIMEOUT，不增加额度或纠错重试。沿用_finish真实核验、插话和取消；模型错误/无效输出/迟到插话走诚实fallback。不得用LLMClient的final=True（会禁用函数调用），不得声称预留了固定时间。新增修改须覆盖预算边界、伪造调用、失败/未确认/pending、终态读取失败、记忆协议闭合及停止/超时；不调整Skill/Tool路由。
- 进度聊天使用verified_skill_steps/total_skill_steps，仅统计关联Skill的计划步骤；无此类步骤省略计数。verified_steps/total_steps保留API兼容，不用全部计划步骤充当Skill分母；旧Python仅显示非零核验数量。进度展示调整不得修改Skill/Tool路由或放宽完成核验。
- Node 的 `AGENT_TIMEOUT_MS` 必须大于等于 Python `TASK_TIMEOUT`；修改超时需同时重启两端。新增控制工具/兜底策略必须补 `agent/test/test_runtime.py` 或对应测试。
- 运行中插话通过 `POST /api/agent/steer` 进入当前 turn 的 next-step 队列，在工具批次结算后作为 `user/message` 插入；不得在工具执行中途插入，也不得由 Harness 解析“停止/换目标”。模型看到插话后自行选择 `stop_movement`/`update_plan`/`finish_task`；固定 `停止` 仍是优先 abort 的旧指令路径。插话写入当前 turn 记忆，但队列是单进程内存，不提供跨重启持久保证。
- 工具批次中不得在 assistant `tool_calls` 与对应 `tool` 结果之间插入 user/system 提示；错误/导航提示必须等整批结果写回后追加。发送模型前必须保证每个 tool_call 都有 tool result；缺失时补 `MISSING_TOOL_RESULT` 并记录 warning，避免 OpenAI 兼容接口因协议不完整返回 400。
- 同一工具累计失败/`uncertain` 3 次必须提示模型核对真实状态，累计 5 次必须兜底结束；不能因为中间穿插了成功的只读查询就无限重试同一拾取/导航动作。
- 拾取工具必须优先使用 `nearby_entities` 暴露的真实 `itemName`/`itemCount`；指定 `entity_id` 但名称不符返回 `ITEM_MISMATCH`。工具本身不得用“无限等待”替代可操作失败。
- 自然语言 Runtime 通过 Python 控制工具 `execute_skill` 动态读取 `SkillRegistry`，再复用现有 `SkillManager`/`TaskManager` 执行已注册 Skill；Skill 的参数、底层 Node 工具和独立核验仍是唯一权威来源。模型可以选择 Skill，但不得把 Skill 当作 Node 工具或绕过注册表；Skill 执行结果（含 verification、steps 和真实错误）必须回填后才能继续或 `finish_task`。Runtime 取消、超时和客户端断开时必须取消在途 Skill，释放共享租约。
- Skill 注册名和参数只在执行记录及 Node 租约创建之前同步校验；仅此边界用专门异常标记“提交前拒绝，未执行”。不得按通用错误码推断无副作用。submit后、等待回执、取消、超时或执行异常仍保留未知结果屏障；后续成功不能清除较早的未知状态。回归需覆盖参数修正后继续完成、submit后同码异常、取消和旧未知屏障。
- 任务级操作记录统一在`orchestration/execution_ledger.py`；Node工具和Skill提交前先checkpoint dispatching，再按真实回执结算，保留task_id、Runtime request ID、工具/Skill、参数或其hash、状态、Skill执行ID、可用Node request IDs及核验证据。显式续做向模型提供未结算账目并要求只读核对，不重发；账目容量截断可能漏掉未结算项时拒绝续做。账本是审计和恢复屏障，不提供跨重启恰好一次保证；不得仅凭摘要或模型文字消除unknown。
- `place_block`未知回执只允许在显式续做时通过`inspect_block`读回原坐标，方块名和坐标都匹配才结算账本；读取失败/不匹配不解锁任务。其它世界副作用没有对应核验器时继续要求玩家检查。
- 直接`furnace_add_input`及显式指定燃料的`furnace_add_fuel`提交前保存`open_furnace`前态；续做时只按同炉同槽指定物品精确数量差核验。自动选燃料、加工改变槽位、缺前态或差额不符都保持unknown。
- `transfer_item`提交前保存`open_container`身份/目标物品数与`inspect_inventory`目标物品数；续做时重新读取同一容器和背包，只有容器身份相同且两边恰好呈现请求数量的相反变化才结算unknown。部分转移、身份变化、读数缺失或差额不精确都保持unknown；此核验不能排除并发改动，也不承诺恰好一次。
- `orchestration/skill_confirmation.py`只投影craft_item Skill合成前的末尾取料：必须有真实success+uncertain的transfer_item终态回执、expected_container_id、moved及完整before库存；此前步骤均已结算，pending导航须有对应完成回执，不能已有craft_item操作。摘要最多6000字符，持久化在原Skill账本recovery_probe，不从LLM文字取证。显式继续且needs_inspection时重新开同维度同身份容器并读取世界，目标箱存减量/背包增量须精确等于Node实际moved，其他背包物品不变；仅结算取料副作用，Skill账目为failed，原始uncertain回执不变，不发放Skill成功凭证。allow_partial只按已返回moved核验，不将count上限当作实际量；无终态回执/超时/取消/在途崩溃、其他未知或证据不符仍拒绝续做。熔炼另按下文独立规则核验。
- `orchestration/smelt_confirmation.py`仅支持单炉已完整投料、末尾furnace_add_fuel回执success+uncertain，或无需再加燃料时末尾furnace_add_input回执success+uncertain。保存真实Node配方、局部投料前完整背包、炉况/燃料计划和请求ID，最多6500字符；全新世界下检查精确库存消耗与炉内原料/产物守恒，立即点火消耗一件燃料还须原Node burnObserved证据。复用SmeltItem.verify四项条件；仓库取料已进入局部基线，不再重复加supplied_items。原Skill失败/uncertain回执不改写，独立核验只证明furnace_loading；每次明确继续都重新读炉，不以旧verified标记代替。原任务同种原料的重复Skill投料（含别名/改量/换炉）和同炉重复燃料操作须拦截；新用户任务保持原接口。恢复证据与防重做记录在裁剪时保护，无法保留时拒绝恢复。多炉部分完成、燃料待补或容量未知、无终态/超时/崩溃、其它unknown仍拒绝恢复，不保证跨重启恰好一次。
- 恢复复核先检查Bot存活/可用和原维度，再按同一工作账本累计放置、容器/熔炉、Skill取料及合成核验；不得用旧账本覆盖已核验项，也不得因一项通过清除其它unknown。仅使用成功且无error的读取；通过后仍核对剩余目标，不自动重放历史请求。
- 出库剩余量在`orchestration/withdrawal_progress.py`管理，只接受withdraw_items已确认转移、随后ITEMS_INSUFFICIENT的部分结果；按真实transfer_item双方数量差、before/after和请求ID计数，不把既有背包当本次取出，不从文字或taken汇总补造证据。原授权、基线、累计量存原Skill账本withdrawal_progress（最多8物品、6000字符），裁剪时保护。继续前重读同维度完整背包，须与原基线+已确认增量精确一致；未知、在途、缺证据、消耗/交付/额外拾取等无法核对时拒绝自动续取。原总数请求换算为剩余数，已填剩余数不再扣；超剩余且非原授权数拒绝，别名经Node动态解析；直接transfer_item不能绕过。每批实际Skill仍走原验证/租约/新请求ID，回执与原失败不改写，只补累计账目；不等于跨重启恰好一次。小批成功不推进原出库步骤或整体完成，累计取足后复用原Skill验收；取出与递交分别核验。明确用户插话更换目标时退役旧数量授权但保留记录，模型普通重规划不能清空；新独立任务保持原接口。独立Skill HTTP调用仍表示本次新增量；三种入库续做另见下文，未知转移不自动重发。
- 背包清单入库续做在`orchestration/deposit_progress.py`，覆盖deposit_items mode=inventory的DEPOSIT_INCOMPLETE且已有确定转移；已关闭接收窗口的固定批次按下条复用。原授权、保留库存、累计已存和重开箱证据保存至deposit_progress（最多8物品、6500字符），裁剪时保护。transfer_item须有完整双方增减和before快照，且后续真实open_container身份/槽位/所有物品数量匹配；不能只凭背包减少或Skill摘要计成功。续做前重读完整同维度背包，按原基线减累计量精确核对，原总量换算剩余、已填剩余不再扣；别名用Node解析，禁止增量扩大、换来源及直接transfer_item绕过。每批仍复用现有入库Skill/新ID/租约，原失败与回执不改写；累计不足禁止推进步骤/整体完成，取足后用DepositItems.verify原四项条件验收，结束前刷新背包。新用户目标显式更新才退役旧授权，普通模型改计划不能清空。未知回执、缺独立箱存证据继续保留inspection屏障；源箱/在途货物独立验证。新独立任务与Skill HTTP新增量语义保持原行为，不保证跨重启恰好一次。
- 接收入库续做复用deposit_progress并携带reception（原接收背包、结束原因），不另建任务队列。Skill关闭窗口时先保存received_inventory；仅正常player_finished/接收时间到期、所有授权项均已收齐，且announce_item_receipt前态与原基线匹配、实际transfer_item完整双向差及独立重开箱证据成立时接受DEPOSIT_INCOMPLETE。原授权以窗口关闭库存计算，原物品、多收和清单外新增均保留；不从聊天或摘要补造收货数量。零入库但窗口已关闭可保存固定批次。Runtime续做核对完整同维度背包，转换为inventory剩余清单，重复模型receive也不能重开窗口；不得动用原库存补齐未收到货物。明确清单未收齐、接收取消/执行超时/不确定、旧记录缺快照、背包变化或其它unknown继续核对。HTTP/独立Skill调用仍是新任务，不增加模型可填的恢复字段；累计完成核验、租约、持久化和裁剪复用既有机制。正常接收时间到期不等于执行超时，测试须覆盖两者及全满、重启、额外货物和重复接收防护，真实Minecraft另行验收。
- 源箱搬运续做在`orchestration/source_haul_progress.py`，仅接受deposit_items mode=container且完整可核验的DEPOSIT_INCOMPLETE。原账本保存原源箱ID/位置、世界/维度、原源箱全部库存、原背包基线、累计acquired/deposited及重开箱证据（最多8物品、7000字符），裁剪时保护；held=acquired-deposited，uncollected=requested-acquired。原清单总量不能超过初始来源数量。Runtime续做先核对完整背包；Skill在原租约内开原源箱核对全部库存，再先存随身货物、后拿未取部分，每次回源箱取货前复查。不得重跑new_source、扩大原数量、换来源、重设保留基线或经直接transfer_item/withdraw_items绕过。私有continuation只经Python内部校验传给SkillManager，不得加进LLM Schema/HTTP入参；同步校验先于租约。每批回执与累计账目原子持久化，根记录受裁剪保护；小批成功不推进原任务，累计存齐并刷新背包后复用DepositItems.verify。新加源箱和源箱后补库存不属于旧授权；源箱/货物变化、未知/超时或缺证据继续要求核对。新独立任务与既有Tool行为不变，不保证多人并发因果或跨重启恰好一次；见docs/task-runtime.md。
- 采集/区域矿脉/砍树剩余工作统一在orchestration/work_recovery.py；只投影真实Skill回执和租约内的失败终态只读观察，不重建协程、不重发原请求。gather_resource保留原物品和count库存总数；region保留原seed/bounds/初始库存/mined/scaffolds和累计预算，开挖前先固定读取原bounds全部remaining，再用真实dugBlocks/placedBlocks推进；chop_tree保留原根/完整树干/土壤/初始库存及累计已挖/跳搭清障。明确继续先检查完整同维度库存，新Skill租约内检查原列/包围盒的全部剩余坐标和名称，不能重新搜索或扩大矿脉、重选树或把缺口当新总数。私有continuation提交前校验，不进入LLM/HTTP参数。未回收垫块、未知/在途、旧adjacent前沿、缺证据或超8200字符/128格则停止核对；失败world-changing Skill无核验记录不能直接重做。完成数量及原Skill全部条件仍独立核验，库存不单独证明树/矿脉世界效果；done步骤的旧库存回执范围不扩充，以专用world记录复查。累计根账本受裁剪保护，小批或其他任务成功不能消除剩余工作。模型普通改计划不清授权，明确用户新目标才退役；新独立任务/脚本不继承旧授权。
- 直接place_block的确定终态只有actualBlock及position与原请求一致才记录world_effect；明确续做用inspect_block复查同坐标同名，当前轮已复核的unknown放置不重复读取。原任务再次对同坐标放置须拒绝，即使改名称也不能绕过；现场已变不自动重建。world_effect受账本裁剪保护，明确用户换目标才退役。此记录不等于通用建筑几何验收、跳搭续做或跨重启恰好一次保证。采集/矿脉/砍树partial期间禁止用底层挖/填/拾取绕过原Skill；已完成操作不因中间材料被消耗而授权重新采集。新增变更需覆盖真实Skill+Mock HTTP固定对象续做、SQLite原任务恢复、防重做与原合成延迟核验兼容，游戏验收单独记录。
- 统一控制按lifecycle+原操作账本决定：取消回执/CANCELLED/TASK_TIMEOUT及嵌套未知不得当作确定失败；unknown_effects同时驱动重复调用屏障、Skill屏障、进度及终态。即使临时标记已清理，dispatching/submitted/unknown账目也禁止completed或直接续做。严格合成库存核验通过后仅结算对应Node request ID的副作用，原Skill失败历史和skill_completed=false保留，不清除其它unknown。Runtime直接入口也按玩家互斥，锁保留到Memory和inbox清理完毕；不要以提前封闭的_active当准入锁。模型await期间有插话时丢弃尚未提交的旧响应，下一次模型先看插话，仍消耗原模型预算，不扩大步骤/时间/动作额度；Tool/Skill执行中不插入消息。停止保持旧优先路径；Node按玩家取消消息/插话/查询并忽略迟到ack，死亡/respawn可逆cancelAll，end/kicked永久dispose；spawn恢复聊天但欢迎语只一次。回归需覆盖不同玩家隔离、同玩家清理并发、HTTP断开、迟到回复、嵌套取消、预算插话和重启未知屏障；测试不调用付费模型，实机另验。
- 长任务整链路验收使用真实Runtime/SkillManager/TaskManager、临时SQLite及共享Mock HTTP世界；配方、分类和工具Schema离线导出自当前Node及1.21.1 registry，不维护第二份规则或直接伪造Skill成功。历史采集/合成证据只从原账本completed+success+verification.verified的明确终态恢复到historical_actions，不恢复当前verified_skills/inferred，不清除未知/失败；明确换目标后history_retired。历史证据仅辅助有独立最终条件的动作检查，中间材料消耗不授权重做，缺失最终产物、只有旧auto目标或失败Skill副作用核验不得借历史完成。测试分别核对尝试与实际变更、原task_id重启恢复、满仓/补料、投炉不等于产出、取消/unknown防重复。真实模型和Minecraft验收单列，集中收口见docs/long-task-acceptance.md。
- 安全拒绝评测的 `reply_groups` 是口语化短语的保守自动筛查，不等价于语义理解；“没法/办不了/做不了/不行”等明确拒绝表达须有正例，含这些词但仍承诺执行或实际调用工具的反例须继续失败。holdout 暴露后调整词表只能用于诊断性重评分，不能称为新的独立盲测。
- V2泛化评测位于 `agent/evaluation/v2/`，用例全为独立holdout且不得复用V1语义ID/场景答案；V2 replay仅验证Harness/评分器确定性回归，不报告为模型能力。steering场景须经Runtime的steer/accept_steering/inject路径注入，核对送达、update_plan成功、修改后目标和旧目标未继续执行。首次live报告不得按成绩调规则；之后调整只可另存诊断报告。V2不表示Minecraft或多Agent已验收。
- V2首轮用例/场景/回放及live报告保持不变，暴露后的修订放v2/diagnostic并显式传--diagnostic。插话按真实成功操作触发，不绑定未被用户要求的中间产物count；缺工具允许有实时观察证据地预检停止，不强迫失败Skill。补齐配方时显式失败Exchange须先于共享状态机生效，成功Exchange不能覆盖库存/配方核验；超时或断线不得模拟为成功。模糊目标允许只读观察，不能自行登记或转移；口语同义表达与实际副作用分别评分，保留反例。prompt指纹同时覆盖Runtime与真实Planner Schema。
- `register_containers(action=scan)`会写入持久记忆。自然语言任务只有明确要求登记/记住/记录/扫描/盘点箱子，或明确查看箱子分类时才允许scan；“整理东西/把那个放过去”等含糊目标不得借scan授权，Runtime返回CLARIFICATION_REQUIRED并等待澄清。action=list保持只读，HTTP Skill API既有合同不变。
- Runtime与V1评测的兼容：Goal必须来自真实Planner响应或显式手写回放，不得将Case.expected转换成outcome再注入执行上下文。Skill边界模拟verification的前后快照仅来自共享模拟世界，不能作为真实Skill验收。trace分别保存模型attempts、实际actions、finish_requested/model_reply和Runtime最终finish/reply；被守门拦下的禁用操作、超限重试或完成误报仍纳入模型评分，不能用Runtime纠正掩盖。查询确认未找到不等于采集成功；附加整理/递交失败与已核验的主存取目标分别处理。
