---
name: register-containers
description: 登记附近容器、观察分类并保存用途记忆；本阶段不存取或重排物品。
---

运行时名称为 `register_containers`，元数据和参数唯一来源是本目录 `metadata.py`。

- `action=scan`（默认）：查找已加载箱子、陷阱箱、木桶，靠近并逐个打开读取后关闭。默认16格、最多8个逻辑容器，可配1～16个，双箱仅登记一次。
- `action=list`：读取当前世界标识、维度的历史登记，不移动不开箱，不代表实时库存。
- `action=assign`：`position={x,y,z}`与`category`必填，重新开箱确认后设置用途。`category=auto`清除手动用途。
- `scan`也可指定`position`只观察一个容器；无法确定“这个箱子”坐标时应澄清。

分类键：minerals矿物、equipment装备、tools工具、brewing炼药、enchanting附魔书、food食物、biomass生物质、misc杂项、blocks方块。明确规则优先，其次运行时属性；同一非空槽位只计一次，与物品数量无关。严格超过50%才为主类，否则mixed；空箱unclassified。

记录保存容器身份、位置、既定用途、当前内容推断和观察时间，不保存一份可当作实时库存的物品清单。手动用途优先；自动既定用途不随取空反复变化，当前推断仍会更新。换用途可assign或auto。

配置与存储：`agent/.env`的`CONTAINER_WORLD_ID`默认local-lan，换存档必须更换（LAN端口变化不更换）；`CONTAINER_DB_PATH`默认项目根目录`data/minemate-containers.sqlite3`。它与对话Memory独立，SQLite文件已被Git忽略。

测试命令：

```powershell
.\scripts\test-container-registration.ps1 -Player ArmothRain -Action scan
```

实际流程与完成证据见[SOP.md](SOP.md)，详细配置、错误与Minecraft验收见[容器登记说明](../../../docs/container-management.md)。自动化不能替代实际游戏验收。
