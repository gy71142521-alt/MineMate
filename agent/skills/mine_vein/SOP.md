# 矿脉采集作业流程

[地表探路](../../../docs/tools-guide.md)使用本轮预算。每次技能最多 16 个路点。原导航确认受阻后允许一次避开受阻方向的绕行，两个位置都计入预算。取消、结果不确定或仍受阻时停止。

## 定量探采

雪地入口可以踩过无碰撞的单层积雪。只有开挖路线中明确要移除的岩土或目标矿物上的单层雪才可空手清掉，每层占一次清障预算。指定工具时排除需要空手清雪的路线。岩土上方的厚雪、细雪或未加载方块仍会阻止开挖。回程保留原地面上的薄雪，不授权额外清障。

下行开梯允许清除头部一格干燥的非持久树叶，须确认其下方净空。没有可用路线且受低树冠围困时，`inspect_prospect` 可以在未指定工具、已找到矿源且预算充足时返回 `canopy`。仅允许一次，逐片调用 `mine_block(canopy_exit=出口)` 检查直线、支撑、可见性和第一片树叶。末端与脚部同高或低一格。核验每次移除位置和结果，记入 `canopy_cleared` 和清障总量，至多 3 格。之后重新勘察。任何未确认的清障不重发。

1. `prospect.py` 复用库存、维度和运行时来源查询。若数量不足，对来源执行 `inspect_prospect`。在已有直梯里可先沿可通行的台阶走出。在入口复查脚边的下行楼梯，可沿原路进入并向已定位的煤、铁等开最多 5 格的同层支路。优先考虑清障少且入口可达的路线。找不到时用 `inspect_scout_route` → `goto_position` 换视野再勘察。已明确受阻且未开挖时可以换一次入口。
2. 走到入口，预留回程步数。单段最多下降 12 格，另可平移两步采相邻矿。使用 `terrain_step` 直行或斜下一格，逐次检查脚部坐标、预算、液体、落沙、支撑和实际挖掘清单。沙与红沙只允许在本步内自上而下清理，不在落沙下挖洞。保留回程需要的头顶空间。用 `inspect_block` 复查目标确实消失。必要时在本段实际开采范围复查掉落并拾取。
3. 反向逐格返回，挖掘和放置预算均为零。仅当 `TERRAIN_MOVE_FAILED` 明确失败、复读仍在原格或目标格且剩余步数足够时，全技能可改用一次普通 `goto_position` 到本级台阶，额外消耗一步，记录 `return_recovery` 并复查位置。复查入口与库存，未达标则按剩余预算继续。障碍变化或结果不确定时不得盲目重放或从旧路线继续。不挖脚下，不回填阶梯。入口是沿地面选择的落脚点，局部净空检查不证明直通天空。
4. 在 agent 目录执行 `PYTHONPATH=test python -m unittest test_prospect`，在 minecraft-bot 目录执行 `node --test test/prospect.test.js`。验证换点、危险拦截、库存、原路返回与失败停手。另见[实机记录](../../../docs/survival.md)。

## 区域及邻接流程

接近交互站位使用 `goto_position(arrival_range=0,wait_seconds=3)`。未在三秒内完成时只等待原导航任务，沿用执行器的有界轮询。

后续回程由玩家另行要求。过长的已验证矿脉回执在会话中尽量保留 `historical_shafts`，仅包括进入阶段实际挖出的连续竖列（至少 3 格，最多 8 列）。这些历史坐标只用来定位。回程须复查维度、现有通道、支撑和可用垫块，禁止把历史记录当作当前可通行的证据。

1. 复用SkillManager/TaskManager的参数校验、执行槽、租约、心跳及调用账本。读取起点、维度、背包；运行时解析resource。quantity已有库存达标立即独立核验，不挖矿。
2. inspect_mining_sources读取实际来源；find_block找已加载矿石，region不要求种子可见或暴露。指定种子也经区域工具复查名称。block_name/tool_name通过运行时解析，Node负责采集资格。adjacent仍复用原inspect_vein筛选。
3. region默认流程用inspect_excavation_region按外壳扩张识别包围盒（包括已加载埋藏方块）。保存bounds、目标数、体积、complete。complete=false停止；whole_vein还预检矿石/填充清障预算。
4. 选包围盒内距离Bot脚部方块最近的一格，或使用明确entry_position。先调用excavate_region_batch(phase=enter)：按直角路径清障走到目标XZ，再通过升降补齐Y，居中站稳；仅挖通路，不提前执行区域队列。分批续接共享清障/矿石/垫块和步骤预算，记录实际挖/放。
5. 工具entryReached=true后再读快照，核对脚部坐标、水平≤0.2、高度<0.15。存entry_evidence，只有核验通过才调用phase=excavate。该模式Node也拒绝Bot从盒外直接开挖；默认省略phase的旧单工具接口继续兼容。
6. 盒内用固定切片蛇形队列分批清理，传剩余预算给Node，目标矿石不越出识别区域。先记录dugBlocks/placedBlocks/sequence/error，再判结果；completed仅表示结算。BATCH_BLOCK_LIMIT/BATCH_STEP_LIMIT可有界续接，其它error保留进度后停止。区域挖掘复用vein.js的多表面射线检测和官方raycast挖掘，实际遮挡仍须先清理。
7. whole_vein按原思路先清空，最后统一拾取；quantity进入/分批挖后核对背包与掉落。nearby_entities读取真实同名ID，必要时原局部路线清障、导航，再collect_item并核对实际增量。合并/延迟有界刷新，失败不伪报成功；拾取走出盒外后需重新进入原入口再继续挖。
8. 高处掉落需要先下降时，优先回收实际记账的自身垫块；脚下terrain_step(down)验证下一格支撑，其它垫块用原导航/mine_block，先查材质再复查空气。改变或不可达保留记录失败；回收不等同垫块物品入包。
9. quantity达标或batch.done后结束挖掘；正常终态回收垫块、统一检查目标掉落、固定bounds重新读实际区域。已挖位置为空，whole_vein区域整体为空且库存净增至少等于已挖矿石数；quantity核验库存总数。最终verify还检查真实入口证据、前后快照维度与回收证据。
10. 不确定/取消/断线后不继续副作用；保留入口、区域、进度、垫块与错误，清理按键/租约。等待TaskManager释放完成再让Runtime继续。批数、步骤、调用与时间上限始终有界。

兼容流程：strategy=adjacent保留原六邻接前沿、单步通道、逐矿拾取，不搭块；只支持quantity。原接口参数继续可用，但不填strategy时已升级为上述region流程。
