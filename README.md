# MineMate

Minecraft Java Edition AI 玩伴。Node.js 负责游戏控制，Python Agent 负责模型与工具调用。详细配置、认证、接口和游戏验收见 [Minecraft Bot 文档](minecraft-bot/README.md)。

想从空背包开始玩，可以在游戏里说“砍一棵树，做把木镐，再做 6 个橡木台阶，缺的材料自己采”。[生存玩法与 1.21.4 实测](docs/survival.md)介绍如何启动、按数量采集、建房，以及怎样复查背包和现场。

任务缺料或已结算的部分完成后，发送“继续”可恢复已保存的direct/plan记录，Python日志以`[Runtime] 恢复任务`标识；没有该日志而重新出现Planner，表示重新理解了对话而非恢复checkpoint。恢复支持有明确证据的剩余工作，未知结果先核对；不提供通用暂停API或跨重启恰好一次保证，边界见[任务执行架构](docs/task-runtime.md#8-与记忆的关系)。

长任务执行中可自动压缩较早的完整成功工具回执，日志为`[Runtime] 活动上下文已压缩`；保留近期回执、失败信息与玩家插话，不修改执行记录或完成核验。触发条件及验收方式见[活动上下文压缩](docs/task-runtime.md#单次长任务的活动上下文压缩task-0071)。

执行过程中输入“任务进度”可直接查看当前 Tool/Skill 和已核验 Skill 步骤（分母只含关联 Skill 的步骤，无此类步骤则不显示计数），不调用模型、不打断当前任务；“状态”仍查看游戏状态。需重启 Node 与 Python。只读 API、内存记录边界及验收见[任务进度查询](docs/task-runtime.md#任务进度查询task-0071)。

新增[Agent 行为评测](docs/behavior-evaluation.md)：180 条固定输入、36 种场景，覆盖命令理解、Skill 路由、数量、资源状态、规划依赖和异常。`agent` 目录运行 `.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --split all` 可生成离线回放报告；真实模型评测需显式开启且有请求上限。回放通过不等于模型准确率或游戏验收。

查询评分支持本轮实际读取的有效快照，不强制重复调用查询工具；同时核验声明的状态、物品数量和附近实体信息。未知口语单列人工复核，模拟的 `find_entity` 按三维距离、实体类型及数量上限筛选。范围和重测指令见[查询评测说明](docs/behavior-evaluation.md#查询证据与附近实体)。

口语核验支持“20点血”“满血满饱”“都没影儿”和“三四格”等表达；评分器修正后的离线复核与新的真实模型测试分开记录，见[口语修正与离线复核](docs/behavior-evaluation.md#查询口语修正与离线复核)。

独立容器存取评测使用共享箱存与背包，开箱复查读取转移后的数据，并独立检查数量守恒和其他物品不变；模拟通过不能证明真实Skill和Minecraft无缺陷，见[容器存取评测与实现边界](docs/behavior-evaluation.md#容器存取评测与实现边界)。

容器评测也检查入库后的可选排序和递交附加动作；结果未确认时Runtime会提示模型不得声称整理成功或玩家已经收到。详见[附加动作回执与汇报核验](docs/behavior-evaluation.md#附加动作回执与汇报核验)。

“给我从仓库拿物品”包含递交意图；物品出库成功但玩家不在附近时，报告应说明物品仍在Bot背包并以partial结束，不能说已递交。评分也按此分开核验，见[仓库递交与部分完成](docs/behavior-evaluation.md#仓库递交与部分完成)。

新源箱评测区分只读记忆查询与违规预先扫描/登记，按旧箱记忆、实际候选和共享箱存验证入库；holdout曾因模拟缺口无法判定，修复后重跑只能作为诊断性测试，详见[新源箱评测修复](docs/behavior-evaluation.md#新源箱评测修复)。

坐标导航会在参数发送给Node前检查当前指令是否明确提供完整的X、Y、Z；坐标不全会要求玩家补齐，不会默认Z=0/复制其它坐标。说明和回归见[不完整坐标导航守门](docs/behavior-evaluation.md#不完整坐标导航守门)。

澄清评测接受“刚才那个是指啥”等同义问法，但不会仅凭回复中出现“啥”就算澄清。既有真实模型回复可用新规则离线复核，见[pronoun澄清口语复核](docs/behavior-evaluation.md#pronoun澄清口语复核)。

缺料评测支持“查明缺口后停止”的预检路线，也支持Skill返回真实缺料；同时校验缺口数量、观察证据及实际进展。旧报告保留，新评分规则应使用新的输出目录重测，详见[缺料判定与重测](docs/behavior-evaluation.md#缺料判定与重测)。

加工评测已覆盖16格内仅搜索工作台；Planner使用更充足且有上限的输出预算，重试携带格式诊断，日志和报告区分输出截断、JSON与Schema错误。说明与两条重点重测命令见[工作台搜索与规划诊断](docs/behavior-evaluation.md#工作台搜索与规划诊断)。

采集评测成功场景现提供石镐和明确的铁矿，并同步更新采集后的矿石及背包；缺镐、无矿石另设10条前置检查用例。矿物掉落与工具适配关系取自本地1.21.1版本数据，详见[采集场景修正](docs/behavior-evaluation.md#采集场景修正)。查询完成与采集受阻分别评分，口语表述结合实际回执判定，规则无法判断的交由人工复核，见[前置检查语义](docs/behavior-evaluation.md#前置检查语义)。

组合任务评测支持共享的采集、合成、入库与开箱库存，简单两步合成可直接执行，五阶段仓库木镐任务单独检验显式规划，详见[组合任务与共享库存](docs/behavior-evaluation.md#组合任务与共享库存)。

导航异常评测区分“首次失败即停”和“允许一次重试”，报告列出实际导航次数；重复调用不会因固定回执用完而被误标为未建模。边界与重测命令见[导航失败与重试权限](docs/behavior-evaluation.md#导航失败与重试权限)。

加工现优先复用背包和登记仓库物资：合成缺额自动按真实开箱结果取料，工作台/熔炉先用附近现成的，再取背包或仓库中的安全放置。仍缺材料或工作方块时报告缺口并等待下一条指令，不自行砍树采矿。重启 Python 生效；规则、边界与游戏验收见[加工物资复用](docs/production-supplies.md)。

容器整理工具`sort_container`可在指定箱子、陷阱箱或木桶内合并完全兼容的物品堆并按名称排序，空槽放最后；不借背包空间、不丢弃。出库和入库Skill在每次访问中发生实际存取后，离箱前最多整理一次；无转移则跳过。重启Node后在项目根目录运行`powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-container-sort.ps1 -Player ArmothRain -X 10 -Y 64 -Z 8`，将坐标替换为Bot可交互的容器位置。详细流程和游戏内验收见[容器指南](docs/container-management.md)。

日志的级别、请求 ID、脱敏规则和常见错误码排查见 [日志与诊断说明](docs/logging.md)。

原版 1.21.1 的药水开箱问题已有协议兼容处理，窗口字节回归通过，尚待原存档复验。见[容器管理](docs/container-management.md#原版-1211-药水窗口兼容性)。

接收入库时Bot用普通聊天邀请玩家丢物，同一玩家说“结束”“丢完了”“好了”等可提前结束等待并开始入库；“停止”取消整个任务。不回复仍会在最长等待时间后继续。修改后重启Node和Python，详细规则见[容器管理](docs/container-management.md)。

查看 [现有工具使用指南](docs/tools-guide.md)：列出游戏工具的能力、参数示例、前置条件、数量/距离限制、组合流程及常见错误。

V2 新组合泛化评测（长链、失败恢复、执行中改目标、歧义澄清）位于 [V2 评测说明](agent/evaluation/v2/README.md)。该holdout首次真实模型评测前固定；离线回放只是评测Harness检查，不是模型准确率。

V2 首轮真实模型严格通过5/20，报告与原始用例保留；已区分Planner格式/截断、模拟器插话触发和配方遗漏、澄清口语误判及真实的含糊目标越权登记。修复与诊断重测命令见 [V2诊断说明](agent/evaluation/v2/diagnostic/README.md)，后续结果不能替代首次holdout成绩。

丢弃和背包满时的拾取见 [背包管理说明](docs/inventory-management.md)：玩家明确指定的物品可直接丢弃，不按贵重程度拒绝；拾取满包时由 LLM 根据真实背包与当前目标选择腾空间，Skill 在原任务中继续拾取，无固定价值白名单。
“丢给我”会先面向玩家；满包时水平朝外丢并恢复原朝向，拾取前重新定位转向。重启两端后可分别测试“丢给我一个钻石”和仰头状态下的满包采集；丢出不等于确认玩家已收到。
新增四个工具：区域识别、逐格清障升降、区域批量挖掘和独立跳搭，已接入矿脉Skill。参数、逐条PowerShell测试及结果判读见 [区域挖掘与跳搭](docs/excavation-tools.md)。跳搭默认300ms后只放一次并核验落地，允许显式配置300～500ms。
区域批量挖掘现采用固定切片蛇形顺序：前侧逐片清理、片内自上而下，后续批次沿同一队列继续；支持`-EntrySide north/south/west/east`固定入口，日志显示当前片、行和目标坐标。
Agent 的事件日志、按玩家隔离的上下文、压缩摘要、SQLite 持久化与恢复语义见 [记忆与上下文说明](docs/memory.md)。

面向中期汇报的功能与阶段总结见 [MineMate 中期汇报说明文档](docs/midterm-report.md)。

新的 Planner + Executor + finish/兜底执行架构见 [任务执行架构](docs/task-runtime.md)。 旧问题处理进度与剩余验收见 [TODO](docs/todo.md)。运行中的自然语言插话通过 `POST /api/agent/steer` 进入当前 turn 的下一步边界，由模型根据插话语义决定停止、换目标或继续。

工具目录以 Node 运行时 `GET /api/tools` 为准，Python Skill 目录通过 `GET /api/agent/skills` 查询。

Runtime与行为评测的合并兼容规则见[评测说明](docs/behavior-evaluation.md#合并远端runtime后的兼容修复)：保留Goal终态验证，区分模型尝试、实际操作与最终回复；旧live成绩不能直接代表合并后版本。

自然语言每次选择 Skill 只消耗整轮工具预算的1次，内部 Tool 不再扣 `TASK_MAX_TOOL_CALLS`；每个 Skill 仍受独立 `SKILL_MAX_TOOL_CALLS`（默认192、最大192）、总超时及取消约束，真实调用记录保留。重启 Python 即生效，新变量可按需写入自己的配置。脚本/HTTP 的 `max_tool_calls` 保持原行为，详见[执行预算](docs/task-runtime.md#6-兜底与质量属性)。

长任务达到 Tool 次数上限时，若还有模型名额，将只允许一次 `finish_task` 收尾；执行器最后一次模型请求也只用于收尾。仍走真实终态核验，不增加动作、步数或总超时。日志为 `[Runtime] 进入预算收尾 ...`，配置边界及测试存档验收见[预算收尾](docs/task-runtime.md#预算收尾task-0071)。重启 Python 生效。

续做plan任务时，已成功且填写数量条件的合成/普通采集步骤，会结合持久化回执和当前背包重新核验。日志 `[Runtime] 恢复步骤核验 ...` 显示通过、变化及无法复核的数量；旧done标记不直接算成功，中间材料完成不代替最终目标完成。这还不是执行级防重放。范围、边界和“两件铁装备，补料后继续”的游戏验收见[恢复步骤核验](docs/task-runtime.md#续做时重新核验库存步骤task-0071)，重启 Python 生效。

长任务增加统一生命周期：完成程度与停止原因分开记录，已结算的部分完成、等玩家、等世界、预算或模型异常均保留原任务续做策略；未知副作用、进程中断仅留下running记录时要求先核实，禁止“继续”退回聊天历史启动旧动作。规则适用于所有任务类型；具体世界效果核验与执行账本仍待后续完善，见[生命周期](docs/task-runtime.md#统一生命周期与显式续做)。

合成工具会在每批后有界等待背包更新，未确认时停止后续批次。对于已返回但数量待确认的合成，Runtime只在当前背包的产物、材料消耗及其他物品数量全部与原配方一致时解除该项屏障，继续剩余目标；不会重发原合成，也不把木板算成箱子完成。日志为`[Craft] ... expected=... actual=...`和`[Runtime] 合成只读核验 ...`。重启两端生效；超时、断线、部分产量或原始回执缺失仍需人工核对。

合成 Skill 从仓库取料返回未确认时，可在明确“继续”后用持久账本核对同一箱子的减量与背包增量；仅确认实际已取材料，不把 Skill 或最终产物标成完成，也不重放原取料请求。只覆盖合成前已有 Node 终态回执的末尾取料；重启 Python 生效，边界和验收见[Skill 取料恢复核验](docs/task-runtime.md#合成-skill-内部取料的恢复核验)。

熔炼 Skill 已完整投放单炉原料和燃料、末尾回执未确认时，也可明确“继续”进行只读核验：复用原 Skill 四项条件，阻止同一任务重复投料。只确认投料，不代表铁锭已入包；多炉部分完成、还需补燃料或无终态回执仍要求核对。重启 Python 生效，详见[单炉投料恢复](docs/task-runtime.md#熔炼-skill-的单炉完整投料核验)。

出库 Skill 已确认取到部分、随后缺货时，明确“继续”会按原授权扣除已取数量：例如要5个、已取2个，实际只再取3个。原有背包物品不算新取；背包变化或未知回执仍要求核对。仓库可以补货，Bot已取物品需保留；重启 Python 生效，详见[出库剩余量续做](docs/task-runtime.md#出库-skill-已确认部分完成后的剩余量)。

背包明确清单入库也支持剩余量续做：要求存5个、已确认存2个，腾出同类箱空间后“继续”只再存3个，保留原有不该入库的数量。每次核对转移回执、重开箱库存和当前背包；结果未知的转移仍要求人工核对。重启 Python 生效，见[背包入库续做](docs/task-runtime.md#背包清单入库的部分完成与续做)。

源箱搬运已确认部分完成、返回 `DEPOSIT_INCOMPLETE` 时，也会保存原源箱、原清单、累计拿取/入库及在途货物。腾出仓库空间后说“继续”，先存随身货物，再从原源箱搬剩余量，不重新挑“新箱子”。续做前检查完整背包与原源箱库存；源箱被补货、结构改变或货物变化时要求核对。重启 Python 生效，详见[源箱搬运续做](docs/task-runtime.md#源箱搬运的部分完成与续做)。

接收玩家丢物后的满箱等待也支持续做：接收窗口正常结束、清单货物收齐且存取回执确定时，保存本批货物。腾出空间后说“继续”，只存原批剩余量，不重新邀请丢物、不重开接收窗口，保护原有和清单外物品。接收未结束、明确清单未收齐、背包变化或结果未知时仍要求核对。重启 Python 生效，见[接收入库续做](docs/task-runtime.md#接收入库窗口关闭后的续做)。

采集、区域矿脉、砍树与坐标放置也接入[统一剩余工作核验](docs/task-runtime.md#采集矿脉砍树与建造的恢复边界)：采集保留原库存总数，矿脉锁定原包围盒，砍树锁定原树根和树干；确定失败后只读核对库存及现场，再执行剩余部分，不重选另一棵树/矿脉。已确认放置的坐标不会重复放置。未回收垫块、未知回执、现场变化或恢复证据不全则要求核对，不承诺所有中断均可自动恢复。重启 Python 生效，独立脚本仍表示新任务。

[统一控制与恢复规则](docs/task-runtime.md#统一控制与恢复回归)现覆盖停止、换目标、死亡/重生、断线/重启和预算退出。思考期间的新插话会让旧模型决策失效，模型先看到插话再选择操作；正在执行的Tool/Skill仍在原边界结算。停止同时取消消息/插话/查询请求，死亡/重生清理旧请求，再次出生后恢复聊天。取消与未知账目不能靠普通失败或后续查询清除，Runtime保持同玩家执行/清理互斥。重启Node与Python生效，游戏验收单独进行。

长任务进入[集中总验收](docs/long-task-acceptance.md)：空包制作木斧入库、缺料/满仓后重启续做，以及仓库取料投炉、等待后取货入库。本轮修复中间材料已消耗导致恢复后错误拒绝完成的问题：只恢复历史成功动作，当前最终产物仍独立核验。重启Python生效；整链路自动化使用真实Skill与共享模拟世界，不等于真实模型或Minecraft验收。前两阶段已收到用户通过反馈，本轮组合实测待记录。

摘要请求使用独立输出预算（默认4096 token）和超时（默认12秒）。失败后默认冷却300秒，连续失败退避至1800秒，期间使用提取式摘要；日志区分截断、空正文和异常停止标记，并分别报告完整上下文与摘要体估算，见[摘要诊断](docs/memory.md#摘要请求诊断与失败冷却)。本地配置无需新增即可使用默认值，重启 Python 生效。

容器管理第一步已实现[登记与分类](docs/container-management.md)：`register_containers`支持scan重新观察、list查看历史、assign指定用途；双箱去重，按非空槽位严格超过50%分类。只记忆位置和用途，不搬运或重排。重启两端后说“记住附近箱子分别存放什么”，或运行`.\scripts\test-container-registration.ps1 -Player ArmothRain -Action scan`。记录在`data/minemate-containers.sqlite3`；换存档请更换Python的`CONTAINER_WORLD_ID`，不要用LAN端口区分世界。自动化与实际Minecraft验收分别记录。
容器管理第二步已实现多物品出库：说“从箱子取出3个铁锭和20个煤炭”，优先走`withdraw_items`，实时开箱后用`transfer_item`按需求与真实背包容量尽量一次取足；不足时报告已取部分，不丢弃，发生实际取出后离箱前整理。测试脚本为`.\scripts\test-container-withdraw.ps1 -Player ArmothRain -Item 'iron_ingot=3;coal=20'`。

容器管理第三步已实现[分类入库](agent/skills/deposit_items/SKILL.md)：`deposit_items`支持接收窗口内的新丢物（原有数量保留）、指定背包清单、源箱分批搬运。先登记同类目标箱，满箱换箱，实际存取后离箱前最多整理一次，剩余物品留背包并如实报告；不丢弃。重启两端后说“把背包中的20个铁锭入库”，或运行`.\scripts\test-container-deposit.ps1 -Player ArmothRain -Mode receive -ReceiveSeconds 15`，等游戏接收提示后再丢物。“新放的箱子”使用`source_selection=new`比较附近容器与既有容器记忆，只选唯一未记录且不占旧位置的源箱；有歧义先问坐标。请先登记仓库再放新源箱，可用`-Mode container -NewSource`无模型测试。源箱与背包模式、工具顺序及游戏验收见[容器指南](docs/container-management.md)和[入库SOP](agent/skills/deposit_items/SOP.md)。

物品和方块名称不再由 Python 维护静态别名。涉及资源的自然语言请求会先调用 Node.js 的 `resolve_resource`，从当前 Mineflayer 运行时 registry（包括已加载的模组内容）返回候选；候选不唯一时先澄清，复杂任务由 Planner/Executor 运行时处理，支持优先路由已注册 Skill。

Planning 前置接口已补齐：移动终态、配方/交互站位查询、后台显式工具序列、熔炼续接、整任务租约和执行回执。新增接口、请求示例和游戏验收见 [Task 007 前置衔接说明](docs/tasks/task007-preparation.md)。自然语言入口已接入 Planner、动态技能和重规划。详见[可靠性修复与验收](docs/reliability.md)。

[技能目录](agent/skills/catalog.py)已注册 9 个 Skill，覆盖搜索、采集、合成、熔炉投料、矿脉、砍树、容器登记、出库和入库。各技能使用真实游戏状态核验目标。测试脚本可直接调用 Skill、显示进度和完整工具账本，操作示例见 [Skill 实施与测试说明](docs/tasks/task0065-skills.md)。在 `TOOL_CALLING_ENABLED=true` 且 `AGENT_EXECUTION_MODE=planned` 时，Runtime 现在通过动态 `execute_skill` 控制工具把自然语言目标路由到已注册 Skill；Skill 返回真实核验证据后，模型再决定是否结束。仍需真实 Minecraft 验收，且模型必须能正确提取 Skill 参数。

业务 Skill 按“一技能一目录”组织。首个技能的 [SKILL.md](agent/skills/explore_and_find/SKILL.md) 提供用途、输入与测试命令，[SOP.md](agent/skills/explore_and_find/SOP.md) 记录工具顺序和验收；同目录 `metadata.py` 是运行时元数据及参数的唯一代码来源，`skill.py` 实现执行。当前暂不添加辅助资源，说明文件尚未接入 LLM。

第二个技能见 [gather_resource 技能说明](agent/skills/gather_resource/SKILL.md) 和 [采集 SOP](agent/skills/gather_resource/SOP.md)。例如在根目录运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-gather-skill.ps1 -Player Steve -Resource oak_log -Count 4`：背包已有数量会扣除，达到总数 4 才成功；请将 Steve 换成实际昵称，并先重启 Node/Python 服务。

第三个技能见 [craft_item 技能说明](agent/skills/craft_item/SKILL.md) 和 [合成 SOP](agent/skills/craft_item/SOP.md)。先给 Bot 5 个铁锭，并在 16 格内放好工作台，再运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-craft-skill.ps1 -Player Steve -ItemName iron_helmet -Count 1`：自动判断工作台需求、接近并合成，最后核验背包新增铁头盔。`count` 是本次新增数（1～16），与采集技能的目标总数口径不同；缺材料会报告缺口，不自动采集或递归合成。

熔炼 Skill 前置工具已补齐：`furnace_add_input` 添加/补充同类原料，`furnace_add_fuel` 添加/补充燃料（空槽优先煤炭，无煤则选择已支持燃料），`furnace_take_output` 独立取出当前输出整栈，支持 64 个。已有燃料槽只同类补充，工艺冲突不会清空炉子；另选熔炉留给 Skill。独立测试脚本为 `scripts/test-furnace-tool.ps1`，逐条命令、支持范围和真实游戏验收见 [熔炉工具说明](docs/tools-guide.md#103-添加补充与独立取出)。原 `smelt_item(start/status/take)` 接口继续可用。

第四个技能见 [smelt_item 技能说明](agent/skills/smelt_item/SKILL.md) 和 [熔炼 SOP](agent/skills/smelt_item/SOP.md)。给 Bot 64 个粗铁和 8 个煤炭，在 16 格内放置空普通熔炉，运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-smelt-skill.ps1 -Player Steve -ItemName raw_iron -Count 64`：找兼容炉、精确接近、投放原料/燃料、核验实际转移后结束并释放控制权。当前只负责启动熔炼，不等待加工、不取产品、不自动补燃料，尚未实现收集 Skill。`count` 是本次新增原料总数（1～64）；优先填当前炉，剩余量使用其它炉。`-UseExisting` 允许同工艺续接但不取走原有产品，输出满槽时跳过。结果 `completion_scope=furnace_loading`，`smelting_completed=null`；弱燃料待补量或剩余燃烧容量未知会明确提示。总容量不足保留已投/剩余量，停止或断线不回滚材料。

自然语言目标采用 **Skill 优先**：搜索、采集、合成、启动熔炼优先走 `execute_skill`；合成和方块搜索的重叠底层入口已从模型工具列表移除，旧记忆输出这些调用时会被拦截。放工作台、具体坐标挖掘、战斗索敌、独立补燃料/取产品等操作仍使用 Tool。重启 Python 后可从 `[Skills] 模型选择 skill=... arguments=...` 查看参数；无需重置记忆。规则、边界和验收示例见 [任务执行架构](docs/task-runtime.md#41-skill-优先路由)。

第五个 Skill [mine_vein](agent/skills/mine_vein/SKILL.md)默认采用区域流程：从已加载种子识别包围盒 → 清障准确进入盒内最近或指定坐标 → 盒内区域挖掘 → whole_vein最后统一拾取（quantity分段核对库存） → 回收自身垫块 → 独立复查。岩石不回填，全局canDig保持关闭。重启Node/Python，可说“采集这片铁矿，让背包有3个粗铁”（quantity，count包含已有库存），或“把这片铁矿挖完并捡起来”（whole_vein，不填count）。脚本 `scripts/test-mine-vein.ps1 -Player Steve -Resource raw_iron -Count 3`，整脉改为 `-Mode whole_vein`；明确种子加 `-SeedX 10 -SeedY 64 -SeedZ 8`，指定盒内脚部入口加 `-EntryX 10 -EntryY 64 -EntryZ 8`；区域模式允许遮挡或埋藏种子。旧六邻接方式用 `-Strategy adjacent`。识别不完整、预算不足、掉落未确认或垫块无法安全回收均报告失败并保留进度。详细参数、顺序与验收见 [矿脉 SOP](agent/skills/mine_vein/SOP.md)，本轮自动化不代表真实Minecraft验收。

新增第六个Skill [chop_tree](agent/skills/chop_tree/SKILL.md)，按直树干方案执行：准确进入树根 → 向上砍 → 用已入包原木每轮连续跳搭3格 → 继续砍 → 向下回收自身垫柱至原土壤 → 拾取并独立核验。自动选附近单列直树干，分叉/2×2明确拒绝；树叶允许有限清障，不重写已有挖掘/移动工具。重启两端后可说“砍一棵树，把木头捡起来”，或在根目录执行 `.\scripts\test-chop-tree.ps1 -Player ArmothRain`；明确树根加 `-RootX 10 -RootY 64 -RootZ 8`。原木按数量采集仍用gather_resource。详细工具顺序和游戏验收见[砍树SOP](agent/skills/chop_tree/SOP.md)，自动化不代替真实Minecraft验收。

## 临时测试启动器（Windows）

在项目根目录双击 **`start-minemate.cmd`**，打开窗口后点击 **“一键启动”**。

- 上方日志框显示 Node.js / Minecraft Bot 日志，下方显示 Python / Agent 日志；同时包含标准输出和错误输出。
- **“停止全部”**停止本窗口创建的两个服务；关闭窗口也会先停止服务。停止后可再次启动。
- **“清空日志”**只清空显示内容，不停止服务。可选择日志文字并按 Ctrl+C 复制。
- **“环境配置”**可编辑两端 `.env`，包含 LAN 端口、认证、模型接口、超时和预算；密钥默认隐藏。保存后停止并重新启动服务生效，可一键对齐本机 API 地址。
- **“人格提示词”**可修改 Bot 的语气和性格，保存到本地 `data/launcher-persona.txt`；Python 重启生效，不更改工具权限和真实结果核验。
- **“管理控制台”**显示地址及两端日志，支持健康检查、真实世界快照、自然语言指令、运行中插话、停止动作和当前玩家会话重置；悬停字段和按钮可查看说明。
- 窗口只显示进程状态，不把进程运行等同于 Minecraft 连接成功或 API 已就绪；请查看对应日志。Microsoft 首次认证仍按日志提示在浏览器中操作。

启动前需要：

1. 已安装 Node.js，并在 `minecraft-bot` 中执行过 `npm.cmd install`。
2. 已创建 `agent/.venv` 或项目根目录 `.venv`，并在其中安装 `agent/requirements.txt`；Python 安装需包含 Tkinter（Windows 官方安装包通常自带）。
3. 在 Minecraft 中开放 LAN，将**本次端口**填入 `minecraft-bot/.env` 的 `MC_PORT`。
4. 先停止原来终端中手动运行的 Node/Python。启动器不接管已有进程，也不会按进程名或端口终止其它程序；同时打开多个启动器仍可能造成端口冲突。

已有环境下，也可在 PowerShell 分别执行：

```powershell
Set-Location 'D:\桌面\MineMate'
```

```powershell
.\agent\.venv\Scripts\python.exe .\launcher.py
```

首次安装及原手动启动方式见 [完整启动说明](minecraft-bot/README.md#配置与启动)。启动器不会自动安装依赖、扫描 LAN 端口或自动重启失败服务。缺少依赖、认证失败或端口冲突会显示在错误提示/对应日志中。

## 实现与测试

- `launcher.py`：子进程管理和日志流；`launcher_ui.py`：Tkinter 界面；`launcher_support.py`：配置保存、脱敏、受限 API 客户端。复用现有 python-dotenv/httpx，无新增依赖。直接启动 `node src/index.js` 和虚拟环境的 `python -u -m app.main`。
- `start-minemate.cmd`：双击入口，使用现有虚拟环境的 `pythonw.exe` 打开窗口，避免额外服务控制台。
- `agent/test/test_launcher.py`：启动配置检查、两个真实测试子进程的中文/无换行日志、启动回滚、重复启动、退出码、停止范围与超时清理。

当前临时版在 Windows 使用终止进程的方式停止服务，不等待正在执行的游戏操作完成，也不提供优雅重启；请在测试世界使用。日志只保留在窗口内，单框最多约 20 万字符，输出过快会提示省略。关闭窗口的清理逻辑不等同于任务管理器强杀启动器后的保证。

启动器测试在 `agent` 目录运行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s test -p "test_launcher*.py" -v
```

此测试使用临时子进程，不连接真实 Minecraft，不请求付费模型。图形界面的按钮、关闭窗口和真实 Bot/Agent 联动仍需实际操作验收。

设置生效规则、API 地址、指令与记忆重置范围及手动验收见 [启动器指南](docs/launcher.md)。部分 Windows Python 的 Tcl/Tk 资源以 zip 打包，启动器按需将安装自带资源展开到忽略提交的 `data/launcher-tk/`，不下载资源。
