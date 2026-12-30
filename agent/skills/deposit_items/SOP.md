# 分类入库 SOP

## 命令 → 工具 → 验证

“接收我丢给你的物品并分类入库” → `execute_skill(deposit_items, mode=receive)` → 记录背包基线 → `announce_item_receipt`以普通聊天说“好呀，丢给我吧！丢完跟我说‘结束’就行” → 原地有界等待并读取快照 → 同一玩家说“结束/丢完了/好了”等或到达最长等待时间 → 最后读取背包、计算新增量 → 分类与存入。提前结束只结束接收等待，不取消入库任务，也不再请求LLM。

“把背包中的20个铁锭入库” → `execute_skill(deposit_items, mode=inventory, items=...)` → `resolve_resource` → `classify_container_item` → 读取登记用途 → 逐个同类箱存入。

“把坐标10 64 8的箱子物品分类入库” → `execute_skill(deposit_items, mode=container, source_position=...)` → `inspect_containers` → 接近并 `open_container` 源箱 → 分类清单 → `transfer_item(withdraw, allow_partial=true)` 按来源及兼容容量尽量装满背包（多物品先装后送） → 分类存入目标箱 → 仍有待搬运量时下一趟。

“我新放了一个箱子在这，把里面的东西放入仓库” → `execute_skill(deposit_items, mode=container, source_selection=new)` → 读取开始时容器记忆 → `inspect_containers(radius, max_results=16)` → 排除同世界同维度已记录ID及任何重叠位置 → 唯一候选才按源箱流程复查、开箱、搬运。无候选/多个/扫描截断时返回依据，请玩家补坐标，不能改选最近的仓库箱。不要先scan登记新箱；没有仓库记忆时先明确源箱并登记目标仓库。

## 共用存入流程

1. 开始时读取快照、维度、背包与世界命名空间内的登记容器。
2. 直接查询 `inspect_containers(position)` 复查身份；已加载位置确认不存在才记 missing，区块不可用记 unavailable。不可达不误报消失，结构变化不使用旧用途继续存。
3. 用 `inspect_block` 检查距离/可见性；必要时 `find_interaction_positions → goto_position → get_movement_task` 等待原导航，最终复查实际站位。
4. `open_container` 获取实时内容，核对身份和维度。
5. `transfer_item(deposit, allow_partial=true, retain_count=...)` 按本趟货物和目标兼容空间尽量一次存入，逐次验证双方增减。目标已满则换下一个同类箱，源箱本身（含双箱另一半）不得当目标。
6. 每轮存入后独立 `open_container` 检查新增，并刷新分类观察记录，保留既定/手动用途。
7. 一个箱子本轮发生实际存取后，离开前调用一次 `sort_container(position, expected_container_id)`；同箱多物品集中整理，无转移跳过。确定性整理拒绝写入 `sorting.results`，不撤销搬运；uncertain/取消/断线停止后续副作用。
8. 最终独立快照验证背包保留量、所有请求数量、目标箱新增证据和维度，全部满足才 completed。

`transfers` 按物品/方向聚合数量和 calls，`transfer_count` 是实际转移调用数；`evidence` 按物品聚合多次独立检查，任何一次不满足就终止，不能用后续增量掩盖。完整坐标/容器ID与每次请求保留在共享执行账本 `steps`，不是另建队列。

失败保留 `requests` 的 requested/available/acquired/deposited/remaining/held 和 `issues`（最近32条）。NO_SPACE 可换箱；控制权失效、取消、超时、unknown/uncertain 不续发。部分成功不会回滚，也不得报全部完成。TRANSFER_LIMIT/CALL_LIMIT 保留进度并停止，不自动无限续批。

## 接收入库续做

自然语言 Runtime 续做接收入库时，接收窗口必须已经正常关闭且授权货物收齐。
Skill 在关闭时记录完整背包；Runtime 用原接收基线、实际新增量、转移终态和独立重开箱结果保存固定清单。
玩家腾出空间后说“继续”，先核对完整背包，再走 `deposit_items(mode=inventory)` 存剩余量；
不调用 `announce_item_receipt`，不重新等待、不把剩余货物算成新接收或原有库存。
多收及清单外的物品仍保留。脚本每次调用是独立任务，不自动继承自然语言续做记录。
详见 `docs/task-runtime.md` 的“接收入库窗口关闭后的续做”。

## 无模型费用脚本

在项目根目录分别执行：

```powershell
.\scripts\test-container-registration.ps1 -Player ArmothRain -Action scan
```

```powershell
.\scripts\test-container-deposit.ps1 -Player ArmothRain -Mode receive -ReceiveSeconds 15
```

```powershell
.\scripts\test-container-deposit.ps1 -Player ArmothRain -Mode inventory -Item 'iron_ingot=20;coal=8'
```

```powershell
.\scripts\test-container-deposit.ps1 -Player ArmothRain -Mode container -SourceX 10 -SourceY 64 -SourceZ 8
```

先登记仓库，再在新位置放一个独立源箱，测试基于记忆选箱：

```powershell
.\scripts\test-container-deposit.ps1 -Player ArmothRain -Mode container -NewSource
```

昵称、坐标替换为现场值，目标箱事先登记用途；空箱需 assign 明确用途。源箱模式可加 `-Item 'iron_ingot=20'`。脚本直接调用 Skill、不调用付费模型。

## Minecraft 验收

1. Bot 原有5铁锭，接收新丢10铁锭后应只入库10，原有5仍在；无新增时不存原物品。
2. 矿物目标箱只剩少量空间，另备同类箱；验证填满后换箱，混合/无用途箱不自动接收。
3. 指定背包物品清单，核对数量；源箱放多种物品/多于一背包的数量，验证先装满再分类搬运、多趟及最后不足一包、源箱扣减与原背包保留。
4. 全部同类箱满、无同类箱、源物品不足时核对部分结果和留在背包的货物；不能继续从源箱多拿。
5. 遮挡、拆除箱子、停止、断线时检查停止后不再搬运、窗口关闭；不确定状态先查现场，不盲目重试。
6. 回归登记/出库、聊天、跟随、停止及原采集/合成 Skill。Mock、回环 HTTP 与物理模拟不能代替以上真实游戏验收。
7. 仓库登记后放一个新源箱（距离可比仓库更远），用上述自然语言或-NewSource搬运，只应从新箱取出。再放两个未登记箱应询问坐标，不动任何物品；没有新箱、旧箱扩成双箱、扫描超16个候选时均不误搬。核对source_selection候选/排除证据及source_id。
