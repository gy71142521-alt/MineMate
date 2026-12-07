# 多物品出库 SOP

“从箱子取出3个铁锭和8个煤炭” → `execute_skill(withdraw_items)`。

1. 读取当前世界、背包、维度和容器登记记录。
2. 对每个目标调用 `resolve_resource` 与 `classify_container_item`。
3. 按登记用途排序：目标分类箱、混合箱、未分类箱、其他已登记箱。
4. 每个箱子重新检查并 `open_container`，确认实时槽位。
5. `transfer_item(direction=withdraw)` 每次最多16个，核对 `inventoryDelta`。
6. 最终读取背包，核验每种物品实际增量和维度。

箱子消失、不可达、窗口不确定或数量不足时保留已取物品并报告，不重发副作用。
