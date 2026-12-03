# 容器登记执行顺序

命令“记住附近箱子分别存放什么” → Runtime选择`execute_skill(register_containers, {action:scan})`。

1. 通过共享TaskManager取得租约，读当前Bot/背包快照，固定本次世界命名空间、维度和起始范围。
2. `inspect_containers`发现已加载容器，双箱按规范坐标去重；返回截断信息，不把发现位置当作已读库存。
3. 对部分本次未发现的历史容器，用`inspect_containers(position)`直接复查：明确非容器才记missing，未加载记unavailable，结构变更记旧身份replaced。
4. 每个容器先`inspect_block`检查真实距离/名称/可见性；需要时`find_interaction_positions → goto_position(arrival_range=0) → get_movement_task`等待原移动任务，再次检查。
5. `open_container`使用已有窗口适配器，读实际槽位、容量、身份与分类摘要，结束即关闭。不调用存取/丢弃/挖掘/放置工具。
6. 复查租约/维度，按Node返回的分类写入结构化存储，记录观察进度。assign在此时覆盖用途，不改箱内物品。
7. 最终独立读Bot快照和存储：本次观察记录确已保存、背包数量未变且维度一致，才完成。本次观察可因参数截断，必须保留truncated/coverage_complete=false，不声称登记了整个世界。

`list`：共享执行槽中仅查询当前命名空间和维度的历史记录，输出inventory_current=false，不重新开箱。

## 失败与限制

- 不可达/遮挡可有界换站位，最多3个候选；不开启canDig或自行搭路。
- 已成功登记记录不因其它箱子失败而删除，整体返回CONTAINER_REGISTRATION_PARTIAL并附observed/errors/updates。
- 超时/取消/死亡/换维度/断线停止后续调用；未知窗口结果不重发。沿用原租约、账本、幂等，不创建第二执行队列。
- 重复request_id只查原执行；不同request_id的scan会重新开箱观察，不复用旧库存。
- 当前不实现出库、入库、重排、自动持续监控、箱子搬迁位置推断或模组容器适配。

## 游戏验收

准备四个附近容器：两槽矿物加一槽方块（矿物），一槽矿物加一槽食物（混合），空箱（未分类），相连双箱（只一条）。运行扫描，检查逐箱靠近/开关窗口，槽位/NBT和Bot背包保持不变。重启Python后list仍有记录；将一个箱子指定food再扫描，既定用途保留、当前推断更新。移除一个箱子再scan，确认原位置missing，未加载不能冒充消失。最后回归聊天、跟随、停止和现有采集Skill。
