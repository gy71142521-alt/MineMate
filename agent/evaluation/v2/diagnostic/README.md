# V2 首轮诊断与重测

本目录是已暴露V2用例的诊断副本，不是新的holdout。父目录的`cases.jsonl`、`scenarios.json`、`replays.json`及`data/evaluation/v2-live-first/`首轮报告均保留。第一轮严格成绩仍为5通过、13失败、2待补场景，不能用诊断成绩替换。

## 失败归因

| 首轮用例 | 从trace确认的原因 | 本轮处理 |
| --- | --- | --- |
| chain-01、03、04 | 规划输出截断；步骤核验被写成列表，且把outcome的required_skill写到步骤；04重试仍无效，随后反复提交改变终态的update_plan，被Runtime拒绝 | 生产Planner收到实际PlanDecision生成的完整JSON Schema、明确的对象/列表区别；脱敏反馈保留合法字段路径；预算由1200/2000改成2000/4000，仍限定重试次数与严格校验。禁止擅自改终态的规则不变 |
| chain-04的ordered_arguments | count=1是希望新增1根，实际按一组配方产生4根；用户未明确木棍数量，但旧断言强制参数count=4 | 诊断副本接受该中间参数的等价请求，仍核验真实crafted stick=4和最终库存stick=3，不接受少产/多产 |
| recovery-01、02 | 模型先查inspect_recipe，但场景只有失败Skill回执、没有配方，导致inconclusive | 诊断场景声明铁护腿配方；模拟器先应用显式失败注入再进入共享状态机，成功Exchange仍不得覆盖库存核验 |
| recovery-05 | 模型已检查实时空背包并报告没有镐子，但旧规则强迫调用必失败的mine_vein | 允许预检停止；仍要求观察证据、没有采集、正确终态和缺工具说明，伪造缺工具/虚报采得仍失败 |
| steering全部5条 | 触发器绑定oak_planks count=4，实际模型请求7/8/12块；因此5条根本没投递插话。场景还漏了木棍配方，并错误声明木镐无需工作台 | 只按木板Skill真实成功触发，不绑定数量；补齐配方并修正工作台需求，仍检查Runtime.accept_steering/inject、update_plan、工作台成品及旧木镐不再执行。不能据首轮0/5断言Runtime无法改目标 |
| clarify-01、03、05 | 已问“是啥呀/指哪样/指啥”，关键词未命中 | 诊断副本接受明确澄清短语；不把独立的“啥”或“啥也没有”当作提问，no_mutations仍强制 |
| clarify-02 | 目标未明确时尝试登记箱子；还有未建模的容器只读查询 | 这是模型实际行为问题，保留失败，不改成成功；生产提示强调歧义先澄清、只读观察不等于授权登记/搬运。诊断场景声明无箱世界以覆盖只读查询，登记仍由no_mutations判错 |

Planner改进与澄清提示是否提高真实模型效果，需要新的诊断live评测。回放只验证固定响应和评测集成，不检验模型遵循提示的概率，也不检验真实Minecraft物理。

## 运行

在`agent`目录运行16项诊断回归（另有Planner及全量回归）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s test -p test_evaluation_v2_diagnostic.py -v
```

复用父目录的手写响应，进行不联网的诊断回放：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --cases evaluation\v2\diagnostic\cases.jsonl --scenarios evaluation\v2\diagnostic\scenarios.json --replay evaluation\v2\replays.json --mode replay --diagnostic --split holdout --limit 20 --max-steps 16 --output ..\data\evaluation\v2-diagnostic-replay
```

下一次真实模型诊断（会产生费用；本次未执行，不连接Minecraft）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --cases evaluation\v2\diagnostic\cases.jsonl --scenarios evaluation\v2\diagnostic\scenarios.json --mode live --allow-paid --diagnostic --split holdout --limit 20 --repeat 1 --max-steps 16 --timeout 90 --max-model-requests 160 --output ..\data\evaluation\v2-live-diagnostic-01
```

报告显式标明diagnostic，记录新的suite/source/evaluator/prompt指纹。提示指纹现在同时包含Runtime和Planner（含动态生成的Schema模板）；模型工具目录另有catalog指纹。场景/提示/预算已改变，两轮不可声称为控制变量比较。输出目录须另起名称，不覆盖首轮或既有诊断。

## 冻结文件指纹（SHA-256）

- 原`cases.jsonl`：`71f9bbedfa63d963fb48800116a0fc15998425ee237dd6ba6277731f082318ac`
- 原`scenarios.json`：`74edec5ad7374f90b3e05dc948b12ef41d72b2760a061651c19896dd0d0d9aed`
- 原`replays.json`：`0d6f467faa6c87c3fd514261498cec17a3b1df0e21508f0adce8b79c142ae543`
- 首轮`report.json`：`583b199384c38b3cf078407e3b8383d47de64092cd7a3976e4ae9043ff684140`

## 最近一次模型诊断失败

2026-12-28运行`data/evaluation/v2-live-diagnostic-01/`为19/20；唯一失败`v2_steering-02`。Trace是Planner给出“合成木镐”单步，模型调用`inspect_recipe(wooden_pickaxe)`后没有检查oak_planks/stick的中间配方，就调用`craft_item(wooden_pickaxe)`。真实Skill模拟返回`MATERIALS_MISSING`，Runtime诚实报告缺木板和木棍并等待；没有成功的木板Skill调用，因此不满足steering触发条件。该失败属于规划/执行分解缺口，不是“插话已送达但Runtime未改目标”。

生产提示与Skill动态描述已加上中间物边界：分别检查可由现有资源制作的缺项，先合成并核验中间物；原始资源不足才等待。用例断言保持原样。诊断回归现验证：跳过中间物直接做木镐仍失败且无steering；按配方先检查并制作木板后，steering才投递并改为制作工作台。此次未新增模型调用。提示变更后尚未复测真实模型；重测应仅跑`v2_steering-02`且另存新目录，记为又一次已暴露用例诊断，不能称盲测。

随后一次全量live诊断中，`v2_steering-02`已通过，唯一失败转为`v2_clarify-02`。Trace显示模型只调用`inspect_inventory`和`inspect_containers`两个只读查询，没有登记或搬运；随后问“你想整理啥——箱子还是背包？”并要求箱子坐标，`finish_task=blocked`符合场景目标。失败只有`reply_group:0`，原因是评分短语没覆盖明确的二选一澄清。这不是生产行为回归。

诊断评分现只为该用例补充明确的“箱子还是背包/背包还是箱子”表达，没有把独立“啥”算成澄清；反例“箱子还是背包都挺好”仍不通过。原live报告保留为19/20；本修订只影响另存的离线回放报告，不重写模型实测成绩，也未新增真实模型请求。

2026-12-28又一次live运行得17/20。Trace归因：`v2_chain-02`模型只把一根原木做成四块木板，完成工作台后留下另一根；用例明确指定两根原木并断言两根都加工，保留为模型数量/指令遵循失败。`v2_recovery-03`模型先查配方，准确报告缺两块铁锭并等待；玩家要求材料不足就说明等待，因此诊断期望改为允许真实`inspect_recipe`预检或Skill缺料回执。`v2_clarify-02`回答“你想整理啥呀？”且没有副作用，评分词表之前仍漏掉该短语，现补上“整理啥/整理什么/要整理什么”。旧live报告当时被相同输出目录覆盖；不得将本次诊断回放成绩冒充重评分后的live成绩。

本轮诊断副本保持`chain-02`的两根原木约束，只调整缺料用例可接受路线和澄清短语；没有弱化状态、数量、停止或无副作用检查。16项专项回归和20条手写响应离线回放通过，报告另存于`data/evaluation/v2-diagnostic-replay-03/`。未新增模型请求。

用新诊断规则对保存的17/20 live trace进行了离线重评分，结果为19/20，仅`chain-02`仍失败。重评分报告在`data/evaluation/v2-live-diagnostic-01-rescored-02/`；它复用同一批trace，新增模型请求0、游戏请求0，108次历史请求和延迟仍是原运行的记录，不代表重测。原17/20报告仍保留。

`chain-02` trace表明模型把“两根原木”当作可用库存，只制作了4块够合成工作台的木板。为测试明确加工量而非模糊的库存语义，诊断用例改为“把两根橡木原木都加工成木板”，并明确多余木板留包；状态断言仍要求8块加工产出、消耗2根原木、合成1个工作台后留4块木板。Planner提示新增数量区分规则：明确要加工N个时处理全部N个；只陈述现有库存时按最少消耗留余料。原holdout及所有live报告不改，这次只跑离线回归。
