---
name: withdraw-items
description: 按登记用途从多个容器实时取出一个或多个物品。
---

运行时名称为 `withdraw_items`。`items` 是物品名称与总数量清单；单次 `transfer_item` 上限16，Skill自动分批。每个候选容器都会重新 `open_container`，历史登记只决定优先顺序，不提供实时库存。

数量不足时已经取出的物品不会回滚，返回 `ITEMS_INSUFFICIENT` 与已完成转移记录。不会自动丢弃、整理或重排箱子。
