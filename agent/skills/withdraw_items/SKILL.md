---
name: withdraw-items
description: 按登记用途从多个容器实时取出一个或多个物品。
---

运行时名称为 `withdraw_items`。`items` 是物品名称与总数量清单；`transfer_item(allow_partial=true)` 按请求、实时来源和兼容背包容量尽量取足，不按16件拆分；每种授权数量1～4096，不多拿。每个候选容器都会重新 `open_container`，历史登记只决定优先顺序，不提供实时库存。

数量不足时已经取出的物品不会回滚，返回 `ITEMS_INSUFFICIENT` 与已完成转移记录。某个箱子本轮实际取出后，离开该箱子前最多调用一次 `sort_container`；没有实际转移则跳过。整理的确定性拒绝会记录在 `data.sorting` 但保留已取物品；不确定、取消、断线或超时不会继续后续存取。
