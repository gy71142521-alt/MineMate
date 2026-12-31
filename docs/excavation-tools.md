# 区域挖掘与跳搭工具

本轮实现四个Node Tool。Python从原工具目录动态获取Schema，没有复制定义或新增依赖。
`mine_vein` Skill先识别区域，再清障准确进入盒内坐标，最后才开始区域挖掘。whole_vein清空后统一拾取，quantity按库存目标分段拾取；回收自身垫块。旧六邻接方式用strategy=adjacent保留。单列直树干现由[chop_tree Skill](../agent/skills/chop_tree/SKILL.md)复用进入、跳搭和下降工具完成，不把树干当矿脉包围盒清空。
明确要求区域挖空或跳搭时，Runtime仍可直接选择工具；按矿物目标优先Skill。单工具不负责自动拾取或回收，组合责任在Python Skill。

## 接口与执行顺序

| 工具 | 输入重点 | 执行与成功依据 |
| --- | --- | --- |
| inspect_excavation_region | position、block_name；radius默认8，max_volume默认256 | 从种子检查整个包围盒外壳并扩张，包含对角相邻。返回bounds、targetCount、volume、solidCount、complete和reason；只读 |
| terrain_step | direction；mode=auto/flat/ascend/descend；target_y可选 | 居中→清脚部/头部空间→平移/上台阶/下台阶→确认实际位置和落地→恢复原水平朝向和俯仰角。up清上方后跳搭；down挖脚下并落下一格 |
| excavate_region_batch | bounds={min,max}，含端点；max_blocks默认8，max_steps默认24；entry_side默认auto | 固定进入面，从前向后逐片，片内从上到下蛇形；接近过程中锁定目标，后续批次续接队列；清完一片进入其空通道，再处理下一片 |
| jump_place | block_name；place_delay_ms默认300，范围300～500 | 居中→装备垫块→低头→发出一次跳跃→延迟放一次方块→核验完整实体垫块和升高一格后落地 |

区域识别读取已加载区块，包括埋藏矿石，`discovery=loaded_bounding_shell`，不是视觉发现。外壳扩张可能合入邻近同类矿脉，这是本演示方案的取舍。
最多读取4096个不同方块，种子在16格内，体积最多512格，各轴搜索半径最多8；触及预算返回`complete=false`及原因，未知区块直接报错。

逐格推进不改变全局Pathfinder的`canDig=false`。普通`mine_block`依旧拒绝脚下支撑，只有专用下降内部允许该操作，并检查下一格地面。

自动模式按“N1/N2为空先前进”判断：前方头部和脚部都是空气时，不因最终目标较低而提前挖前方地面。同高度有地面就平走；一格深沟槽且再下一格有已加载支撑时，向前走并自然落低一格，不跳、不挖槽底、不放块。用实际落点高度核验，再由下一步根据新高度上台阶回到目标。显式mode=flat仍要求同高支撑；更深或未知落点仍须原支撑检查，不能把本修复理解为无条件走入任何坑。

2026-12-02沟槽修复回归：Node全量238/238、Python全量387/387，退出码0，git diff --check通过。新增三项Node物理测试覆盖N1/N2均空时不同目标Y的前进优先级、一格深槽不跳不挖的自然下落、temp.md负坐标树根进入；新增Python→Node HTTP/物理联动完成一格深三格宽槽后的白桦砍伐，原土壤保留。显式flat原拒绝缺同高支撑的断言继续保留。未连接真实Minecraft或付费LLM。
逐格到达要求水平误差不超过0.2格、高度误差小于0.15格并落地，同时等待水平速度收敛。容差内松开前进，由自然阻力消除残余惯性，不开启临时潜行。垂直下降先等待落地，再主动修正超出容差的水平偏移；失败信息包括mode、target、actual、horizontal_error和onGround，便于区分实际堵路与居中问题。
允许挖普通岩土、矿石、原木和树叶；设施、液体、基岩或未知材质使当前动作停止。不识别人工放置的普通石头，入口清障也可能发生在包围盒以外。

`jump_place`需要站稳、背包垫块和足够空间。为避免碰头后提前下落，需要脚部起连续四格空气。`terrain_step(up)`会先检查上方两格障碍，若最高一格需要挖开，还要确认它没有支撑工作台、容器、沙子等受保护方块，才开始清理。沿阶梯上行时先走到台阶前沿，原地起跳至脚超过台面才继续前进，防止服务器把半空中的玩家拉回。
300ms和400ms已通过实际物理模拟，当前默认300ms；500ms在普通无增益跳跃下可能已过窗口，返回`JUMP_WINDOW_MISSED`。延迟从发出跳跃控制开始计时，放置前仍检查真实高度。独立jump_place会低头；terrain_step（包括up）结束后恢复进入该步时的yaw和pitch，执行过程中仍会为挖掘/移动转头。已取消或断线时不发迟到的恢复操作。

四工具共享主人权限、租约、互斥、取消、去重和超时。逐格动作由现有movement控制器物理帧管理，没有第二套寻路器。
`TASK_MAX_TOOL_CALLS`接受1～192、默认32；只统计整轮直接Tool和Skill选择，一次Skill计1次，不累计Skill内部调用。自然语言每个Skill使用独立`SKILL_MAX_TOOL_CALLS`（默认192、范围1～192），脚本继续使用请求中的`max_tool_calls`；内部真实调用仍有限额与账本，详见[执行预算](task-runtime.md#6-兜底与质量属性)。一次批量工具内部的多块挖掘只占一次HTTP工具调用，受max_blocks/max_steps/工具总时限约束。
停止、死亡、换维度和断线清理按键及放置计时器。已发送的动作不回滚；取消后等待原API结算才释放互斥锁。

## 结果判读

HTTP外层`data`是工具结果，工具结果自己的`data`才是执行数据。

- 区域识别检查`complete`，不能只看HTTP 200或`status=completed`。
- 跳搭要求`status=completed`、`blockPlaced=true`、`landed=true`；`placedBlocks`记录垫块坐标，供后续回收。
- 批量挖掘的`completed`只表示本批结算。**done=true、remaining=0且error=null才表示区域清空。**未清完保留挖/放记录、当前位置和错误；正常达到本批数量上限时也可能`done=false,error=null`。
- `max_blocks`严格包含通道清障，1～16；`max_steps`为推进次数，1～32。整个区域须位于当前24格内。单批20秒超时，工具较慢时应缩小批次。
- 方块移除或跳搭不确定返回`uncertain`，不得当成功或盲重发。超时/取消后应查询原请求回执及最新游戏状态。
- 批量工具**不拾取**，`pickupVerified=false`。后续组合：nearby_entities→接近→collect_item→背包核验；区域清空不等于资源入包。

`inspect_excavation_region`新增兼容的固定区域复查：传`bounds`，可附`block_name`，返回实际`solidCount/remaining/targetCount`。不要求种子仍存在，不使用作业游标；不能混用position/radius/max_volume。
`terrain_step`和`excavate_region_batch`可传`target_block/max_target_blocks/max_clear_blocks/max_place_blocks`，在挖/放前检查预算。省略则保持旧单工具合同；max_target_blocks要求target_block，区域模式不挖bounds外同类矿石。Skill把全任务剩余额度逐批传入，0表示禁止对应副作用。

mine_vein每次Skill的清障总预算默认64、上限64块（max_clear_blocks），区域填充、接近和拾取通道共同消耗；测试脚本默认也是64。单批仍分批结算，不会一次连续挖64块。

`excavate_region_batch`新增兼容参数：`phase=enter`须给盒内`entry_position`，只按直角路线清障进入，不执行区域队列，检查`entryReached`；`phase=excavate`要求Bot已经在盒内，才运行原队列。省略phase保留旧单工具行为。Skill默认选最近脚部坐标，参数`entry_position`或脚本`-EntryX/-EntryY/-EntryZ`可指定；还会用快照独立复查准确位置。
日志先出现`进入区域 target=...`及`已进入区域 position=...`，然后才是`开始盒内区域挖掘`。进度包含entry_position、entry_reached、entry_evidence和entry_batches。

## 矿脉Skill组合验收

重启两端，给Bot可用镐和圆石，先测试少量裸露铁矿，再测试夹有石头的区域和高处矿石。详细参数见[Skill说明](../agent/skills/mine_vein/SKILL.md)。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-mine-vein.ps1 -Player ArmothRain -Resource raw_iron -Count 3
```

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-mine-vein.ps1 -Player ArmothRain -Resource raw_iron -Mode whole_vein -MaxClearBlocks 64
```

明确种子加-SeedX/-SeedY/-SeedZ；明确盒内脚部入口加-EntryX/-EntryY/-EntryZ。数量模式达到库存总数就停；整脉模式先清空后统一拾取，要求区域复查为空且矿物确实入包。检查先进入再开挖、高处作业后垫块移除；回收不保证垫块物品入包。预算不足、没有镐、设施挡路、掉落丢失、取消/断线均如实停止，保留进度和未回收记录。

temp.md本次矿石布局可用以下命令明确种子和入口（世界改变后须调整坐标）：

```powershell
.\scripts\test-mine-vein.ps1 -Player ArmothRain -Resource raw_iron -Mode whole_vein -SeedX 9 -SeedY -59 -SeedZ 87 -EntryX 9 -EntryY -60 -EntryZ 86
```

`[Excavation]`日志输出固定目标的片号slice、行号row、队列序号order、目标坐标，以及单步方向、实际挖掘坐标和批次剩余数量；`[Movement]`输出跳搭材料、延迟和放置位置。

## 固定切片蛇形顺序

首次批次选择最靠近Bot的水平外侧面作为入口，并选靠近Bot的一端开始首行。`entry_side`可以明确指定：

| 进入面 | 深度推进方向 | 每片宽度轴 |
| --- | --- | --- |
| north | 小Z到大Z | X |
| south | 大Z到小Z | X |
| west | 小X到大X | Z |
| east | 大X到小X | Z |

每片先挖最高行，再反向挖下一行，直到片的最底行。下一片首行从上一片末行结束的那一端开始；空气会跳过。一个目标在清障和接近期间保持不变，失败会报告当前批次错误，不自动跳向其它目标。必要通道清障仍可能先挖掉挡路的方块，不属于目标队列重新排序。
当前片完成后，Bot先进入上一片底层已清出的空通道，再开始后方片。普通平地、3格高区域可直接挖上层，不必先搭到区域顶端。

例如X=10～14、Y=64～66、Z=8～11，Bot站在Z=7一侧的中间，选择north：共有4片，每片5×3。第一片Z=8的示意顺序为：

```text
Y=66   01 → 02 → 03 → 04 → 05
                              ↓
Y=65   10 ← 09 ← 08 ← 07 ← 06
       ↓
Y=64   11 → 12 → 13 → 14 → 15
```

进入Z=8的空通道后挖Z=9，首行反向，再继续Z=10、Z=11，共60块。

```powershell
.\scripts\test-excavation-tool.ps1 -Player ArmothRain -Tool excavate_region_batch -Min @(10,64,8) -Max @(14,66,11) -EntrySide north -MaxBlocks 4 -MaxSteps 16
```

每次只处理一批。上批结算后用新request_id再次提交同一玩家、同一bounds，即使Bot位置已变化，也接着固定队列继续；脚本每次运行会生成新request_id。不要用相同request_id请求“下一批”，那只会获得原回执。
`sequence`返回pattern、entrySide、widthStart、cursor（已跳过/完成的格数）、total、slices和nextTarget；`targetHistory`记录本批选中的固定目标。`axis_order`仍只控制接近目标的直角路线，不改变挖掘队列。
队列保存在当前Node实例内，最多32项，闲置10分钟失效。停止、死亡、换维度、断线或Node重启后原顺序不自动续跑；同一区域改entry_side需先停止。新队列仍读取真实方块，已是空气的格子不会重复挖。
出现uncertain后应先核对现场，停止原作业后才重新开始。`REGION_CHANGED`只检测同一次调用内已确认清空的位置又出现方块：挖掘前、移动后和本批结束前都检查；本工具自己明确放置的垫块不误报外部变化。
**两批调用之间允许补放、重建区域。**每次新调用会按原固定队列重新读取当前方块，已处理位置补放后游标可回退，再按原入口和蛇形顺序挖掘；全部挖完后重新搭建同一区域也可以直接提交新批次，无需先停止。新批次仍须新request_id，相同ID只回放旧回执。批量工具仍不自动拾取或回收垫块。

## 四工具逐项测试

测试世界开放LAN，配置端口并启动Node。给Bot合适的镐和圆石。脚本直接调用Node，不需要Python/LLM；自然语言测试则重启两个服务。
在项目根目录PowerShell执行，昵称和坐标替换为实际值。如会话不允许脚本，先单独运行：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
```

1. 识别一小簇铁矿，包含对角邻接和内部石头：

```powershell
.\scripts\test-excavation-tool.ps1 -Player ArmothRain -Tool inspect_excavation_region -Position @(10,64,8) -BlockName iron_ore
```

核对包围盒、数量和complete=true，并确认世界没变化。此工具不会自动挖掘。

2. Bot东侧放两格高石头，保持完整地面，测试清障后前进一格：

```powershell
.\scripts\test-excavation-tool.ps1 -Player ArmothRain -Tool terrain_step -Direction east -Mode flat
```

分别以`-Mode ascend`、`-Mode descend`搭配真实台阶测试。垂直下降单独执行：

```powershell
.\scripts\test-excavation-tool.ps1 -Player ArmothRain -Tool terrain_step -Direction down
```

3. 平地、上方空旷处独立跳搭：

```powershell
.\scripts\test-excavation-tool.ps1 -Player ArmothRain -Tool jump_place -ScaffoldBlock cobblestone -DelayMs 400
```

需要300ms时将上述命令改为`-DelayMs 300`；terrain_step和excavate_region_batch使用相同参数范围。

核对高度增加1、圆石减少1、落地和placedBlocks坐标。`terrain_step -Direction up`可测试自动清上方障碍后跳搭。

4. 采用识别返回的bounds或明确指定的小区域：

```powershell
.\scripts\test-excavation-tool.ps1 -Player ArmothRain -Tool excavate_region_batch -Min @(10,64,8) -Max @(12,66,9) -MaxBlocks 4 -MaxSteps 16
```

`Min`与`Max`指定**要挖方块的整数世界坐标**，不是Bot坐标或相对偏移。按每个轴分别取最小值和最大值，两个端点都包含：

| 轴 | 本例范围 | 格数 |
| --- | --- | --- |
| X | 10～12 | 3 |
| Y | 64～66 | 3 |
| Z | 8～9 | 2 |

本例区域共`(12-10+1) × (66-64+1) × (9-8+1) = 18`格。`-MaxBlocks 4`只允许本批最多挖4块（包含必要通道清障），不是一次挖完整个18格区域；原本为空气的格子不用挖。`-MaxSteps 16`限制本批逐格推进次数。
在Minecraft按F3查看瞄准方块的整数坐标，记录区域两个对角的方块；即使角点方向相反，也按轴排序后填写。例如角点`(12,64,9)`与`(10,66,8)`仍应写本例的Min/Max。负数同样按数值大小排序，如-12小于-10。
也可直接采用inspect_excavation_region返回的bounds.min和bounds.max。测试单块时Min与Max写相同坐标；整个区域最多512格，须位于Bot周围24格范围内。

观察dugBlocks、remaining和error。仅在上批明确结算、status不是uncertain且没有错误时，再显式发下一批。脚本不自动循环。
最终检查done=true、实际区域空气及残留掉落物，不能把未拾取说成采集完成。

脚本每次打印request_id，只提交一次HTTP请求，不自动重试。执行中发送固定指令“停止”，检查不再继续挖/放。

## 测试与边界

Node：`npm.cmd test`。新增`test/excavation.test.js`使用实际Prismarine世界、方块、Pathfinder和物理模拟；服务器挖掘/放置回执用受控世界更新代替。覆盖四工具、升降、跳跃高度/放置窗口、超时、取消、迟到API互斥、去重、限额和部分结果。
Python：`.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s test -q`。实际Node工具目录契约测试额外校验四个新Schema。

没有连接真实Minecraft或付费LLM，自动化不能替代游戏验收。请验证默认300ms跳搭、显式延迟、清障升降、小型多层区域、停止及原有跟随/导航回归，并按上文验证Skill新组合。
当前直角路线不自行绕过不可破坏障碍，不跨越无支撑水平缺口。四个单工具不自动回收垫块；接通后的mine_vein Skill负责有界拾取和自身垫块回收，取消或不确定后不强行续清。

以下记录为先前工具版本的测试历史，当时的400ms默认值和“尚未集成Skill”不再代表当前行为。

2026-11-30本轮最终结果：Node全量211/211、Python全量340/340通过；新增区域/物理模拟测试14项通过，PowerShell脚本语法及git diff --check通过。首次Python回归被本地TASK_MAX_TOOL_CALLS=128超出旧64上限阻断；统一到1～192并补充边界测试后，使用原本地配置重新运行全部Python测试通过，真实.env未修改。

同日调整：跳搭延迟下限降至300ms，默认保持400ms；terrain_step结算恢复原yaw/pitch。新增300ms物理跳搭、五类逐格动作朝向恢复、失败恢复及取消不迟到转头测试。调整后Node全量214/214、Python全量340/340通过，脚本语法与git diff --check通过；仍未进行真实Minecraft验收。

固定切片蛇形调整后：Node全量218/218、Python全量340/340通过，脚本语法与git diff --check通过。新增真实物理模拟中的5×4×3完整60块、15批续接、位置变化不重排、目标锁定、入口冲突/停止重置及四方向/偶数高度顺序验证；未连接真实Minecraft，仍需按上面的命令在游戏验收。

temp.md反馈的区域X=-8～-7、Y=-60～-59、Z=84～86共有12格。日志已挖10格，下降后停在(-7.479569,-60,84.644746)，与所在方块中心(-7.5,-60,84.5)水平偏差约0.146格；旧drop只等待落地、不修正水平偏移，无法满足0.13格条件。已补落地后居中与近点减速，并增加同区域、原整数起点(-6,-60,85)、日志实际偏移位置的物理模拟回归；未修改temp.md或真实.env。
本次修复最终全量结果：Node221/221、Python340/340通过，git diff --check通过。原区域及整数起点的模拟均完成12块，保留0.13格水平位置要求，仍需重启Node后在真实游戏复测。

后续调整：按演示要求取消临时潜行，将水平容差改为0.2格，保留落地后纠偏与速度收敛；REGION_CHANGED仅约束单次调用，新批次允许补放并按原队列重新处理。新增不潜行、超容差纠偏、单次调用内补放检测、全部完成后重建和部分完成后补放回归。最新全量结果Node225/225、Python340/340通过，git diff --check通过；尚未进行真实Minecraft复测。

## 当前Skill集成版本（2026-11-30）

跳搭默认值统一改为300ms（Node实现、三个入口Schema、Python Skill与两个测试脚本），显式范围仍为300～500。
mine_vein默认region，新增quantity/whole_vein、逐批预算、拾取核验、实际垫块记录与回收、固定bounds独立复查；adjacent保留原六邻接回归。一次回收后在同一位置再次放置会重新记账并继续消耗总垫块预算。

最终全量：Node **228/228**、Python **364/364**，退出码均0；PowerShell两个脚本语法与git diff --check通过。新增Node3项覆盖固定区域复查和副作用前预算；新增Python24项覆盖区域Skill、拾取/回收/失败、取消/超时、最后批次边界及Python→真实Node HTTP工具联动。Node物理模拟使用受控服务器回执，HTTP联动的移动/库存受控；没有连接真实Minecraft或调用付费LLM，仍须进行上述游戏验收。

入盒流程修正后的全量结果：Node **232/232**、Python **370/370**，退出码0，脚本语法和git diff --check通过。区域模式不再复用旧可见种子筛选；phase=enter先准确进入，phase=excavate再开挖；whole_vein最后统一拾取。新增测试覆盖盒外开挖拒绝、入口分批续接、升降、错误入口、假到达拒绝、真实执行顺序；按temp.md起点及10个矿石坐标构造石头包围场景，通过物理模拟完成进入(9,-60,86)并清空区域。周围石头由测试构造，并非真实世界完整复刻。区域推进复用原矿脉多表面射线检测与官方raycast挖掘，未关闭视线检查。仍未连接真实Minecraft或调用付费LLM。
