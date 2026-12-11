========== 本次启动 ==========
[启动器] 已启动进程 PID=14876，请查看下方服务日志。
[MineMate] 正在连接服务器 127.0.0.1:25565（认证：offline）...
[HTTP] API 服务已启动：http://127.0.0.1:3000
[MineMate] 成功进入游戏
[Movement] 寻路已就绪：禁止挖掘、放置方块和搭柱
[MineMate] 已发送回复
[Chat] ArmothRain: 你看一下周围的箱子，是我们的仓库
[Tools] 开始 inspect_containers
[Tools] 结束 inspect_containers：completed
[Tools] 开始 inspect_block
[Tools] 结束 inspect_block：completed
[Movement] 已取消当前移动任务
[Tools] 开始 open_container
[Tools] open_container 失败 code=TIMEOUT request=b9549f3a494d46f9b0b68a6742b54c2f_3 detail=工具执行超时，结果需要重新查询。
[Movement] 已取消当前移动任务
[Tools] 开始 inspect_containers
[Tools] 结束 inspect_containers：completed
[Tools] 开始 inspect_block
[Tools] 结束 inspect_block：completed
[Movement] 已取消当前移动任务
[Tools] 开始 open_container
[Tools] open_container 失败 code=TIMEOUT request=cdcc5eebcfea4f09a97960232ea32266_3 detail=工具执行超时，结果需要重新查询。
[Movement] 已取消当前移动任务
[Movement] 已取消当前移动任务
[Tools] 开始 open_container
[启动器] 正在停止服务进程…

[启动器] PID=14876 已退出，退出码=1。


========== 本次启动 ==========
[启动器] 已启动进程 PID=18332，请查看下方服务日志。
INFO:     Started server process [29136]

INFO:     Waiting for application startup.

2026-12-11 15:15:04 INFO    minemate.http [rid=-] [Agent] 服务启动 host=127.0.0.1 port=8000 node=http://127.0.0.1:3000 tool_calling=True memory=True log_level=INFO

INFO:     Application startup complete.

INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)

2026-12-11 15:15:09 INFO    minemate.http [rid=e8dcfff7] [HTTP] /api/agent/message 开始 player=ArmothRain message_len=16 generation=None

2026-12-11 15:15:09 INFO    minemate.agent [rid=e8dcfff7] [Agent] 开始处理 player=ArmothRain message_len=16 tool_mode=True

2026-12-11 15:15:09 INFO    minemate.memory [rid=e8dcfff7] [Memory] 开始轮次 session=c2aa706de0d24080bacd516b59e53477 turn=0 events=4

2026-12-11 15:15:10 INFO    minemate.orchestration.planner [rid=e8dcfff7] [Planner] mode=direct steps=0 attempt=1

2026-12-11 15:15:11 INFO    minemate.orchestration [rid=e8dcfff7] [Skills] 模型选择 skill=register_containers arguments={"action": "scan", "max_containers": 16, "search_radius": 16} player=ArmothRain call_id=call_00_O6piVwPHJro5AIDnFXP34234

2026-12-11 15:15:11 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用开始 task=b9549f3a494d46f9b0b68a6742b54c2f tool=inspect_containers request_id=b9549f3a494d46f9b0b68a6742b54c2f_1 call=1

2026-12-11 15:15:11 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用完成 task=b9549f3a494d46f9b0b68a6742b54c2f tool=inspect_containers request_id=b9549f3a494d46f9b0b68a6742b54c2f_1 success=True status=completed error=TOOL_FAILED elapsed_ms=52

2026-12-11 15:15:11 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用开始 task=b9549f3a494d46f9b0b68a6742b54c2f tool=inspect_block request_id=b9549f3a494d46f9b0b68a6742b54c2f_2 call=2

2026-12-11 15:15:11 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用完成 task=b9549f3a494d46f9b0b68a6742b54c2f tool=inspect_block request_id=b9549f3a494d46f9b0b68a6742b54c2f_2 success=True status=completed error=TOOL_FAILED elapsed_ms=14

2026-12-11 15:15:11 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用开始 task=b9549f3a494d46f9b0b68a6742b54c2f tool=open_container request_id=b9549f3a494d46f9b0b68a6742b54c2f_3 call=3

2026-12-11 15:15:31 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用完成 task=b9549f3a494d46f9b0b68a6742b54c2f tool=open_container request_id=b9549f3a494d46f9b0b68a6742b54c2f_3 success=False status=None error=TIMEOUT elapsed_ms=20054

2026-12-11 15:15:32 WARNING minemate.execution [rid=e8dcfff7] [Execution] 任务失败 task=b9549f3a494d46f9b0b68a6742b54c2f code=TIMEOUT uncertain=True calls=3

2026-12-11 15:15:32 INFO    minemate.execution [rid=e8dcfff7] [Execution] task=b9549f3a494d46f9b0b68a6742b54c2f status=uncertain

2026-12-11 15:15:33 INFO    minemate.orchestration [rid=e8dcfff7] [Skills] 模型选择 skill=register_containers arguments={"action": "scan", "max_containers": 16, "search_radius": 16} player=ArmothRain call_id=call_00_EE3xzx4QzIfbQhL1RcYM9008

2026-12-11 15:15:33 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用开始 task=cdcc5eebcfea4f09a97960232ea32266 tool=inspect_containers request_id=cdcc5eebcfea4f09a97960232ea32266_1 call=1

2026-12-11 15:15:33 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用完成 task=cdcc5eebcfea4f09a97960232ea32266 tool=inspect_containers request_id=cdcc5eebcfea4f09a97960232ea32266_1 success=True status=completed error=TOOL_FAILED elapsed_ms=49

2026-12-11 15:15:33 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用开始 task=cdcc5eebcfea4f09a97960232ea32266 tool=inspect_block request_id=cdcc5eebcfea4f09a97960232ea32266_2 call=2

2026-12-11 15:15:33 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用完成 task=cdcc5eebcfea4f09a97960232ea32266 tool=inspect_block request_id=cdcc5eebcfea4f09a97960232ea32266_2 success=True status=completed error=TOOL_FAILED elapsed_ms=12

2026-12-11 15:15:33 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用开始 task=cdcc5eebcfea4f09a97960232ea32266 tool=open_container request_id=cdcc5eebcfea4f09a97960232ea32266_3 call=3

2026-12-11 15:15:53 INFO    minemate.execution [rid=e8dcfff7] [Execution] 工具调用完成 task=cdcc5eebcfea4f09a97960232ea32266 tool=open_container request_id=cdcc5eebcfea4f09a97960232ea32266_3 success=False status=None error=TIMEOUT elapsed_ms=20062

2026-12-11 15:15:53 WARNING minemate.execution [rid=e8dcfff7] [Execution] 任务失败 task=cdcc5eebcfea4f09a97960232ea32266 code=TIMEOUT uncertain=True calls=3

2026-12-11 15:15:53 INFO    minemate.execution [rid=e8dcfff7] [Execution] task=cdcc5eebcfea4f09a97960232ea32266 status=uncertain

[启动器] 正在停止服务进程…

[启动器] PID=18332 已退出，退出码=1。
