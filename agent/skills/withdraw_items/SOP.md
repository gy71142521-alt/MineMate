# 多物品出库 SOP

“从箱子取出3个铁锭和8个煤炭” → `execute_skill(withdraw_items)`。

1. 读取当前世界、背包、维度和容器登记记录。
2. 对每个目标调用 `resolve_resource` 与 `classify_container_item`。
3. 按登记用途排序：目标分类箱、混合箱、未分类箱、其他已登记箱。
4. 每个箱子重新检查并 `open_container`，确认实时槽位。
5. `transfer_item(direction=withdraw, allow_partial=true)` 按需求及真实背包容量尽量一次取足，核对实际 `inventoryDelta` 和反向 `containerDelta`；装不下仍保留已取部分。
6. 同一箱本轮发生实际转移后，在离开前调用一次 `sort_container(position, expected_container_id)`；同箱多个物品集中整理，不重复点击。无转移跳过；确定性整理失败只记录，不回滚已取物品。
7. 最终读取背包，核验每种物品实际增量和维度。

箱子消失、不可达、窗口不确定或数量不足时保留已取物品并报告，不重发副作用。
