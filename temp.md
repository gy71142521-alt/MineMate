

========== 本次启动 ==========
[启动器] 已启动进程 PID=25580，请查看下方服务日志。
[MineMate] 正在连接服务器 127.0.0.1:25565（认证：offline）...
[HTTP] API 服务已启动：http://127.0.0.1:3000
[MineMate] 连接失败：目标拒绝连接。请确认世界已开放 LAN，并更新 MC_PORT。
[MineMate] 连接已断开：socketClosed。不会自动重连。
[MineMate] 连接失败：目标拒绝连接。请确认世界已开放 LAN，并更新 MC_PORT。

[启动器] PID=25580 已退出，退出码=1。

========== 本次启动 ==========
[启动器] 已启动进程 PID=16436，请查看下方服务日志。
[MineMate] 正在连接服务器 127.0.0.1:25565（认证：offline）...
[HTTP] API 服务已启动：http://127.0.0.1:3000
[MineMate] 成功进入游戏
[Movement] 寻路已就绪：禁止挖掘、放置方块和搭柱
[MineMate] 已发送回复
[Chat] ArmothRain: 背包
[MineMate] 已发送回复
[Chat] ArmothRain: 做一个箱子
[Tools] 开始 inspect_recipe
[Tools] 结束 inspect_recipe：completed
[Tools] 开始 resolve_resource
[Tools] 结束 resolve_resource：completed
[Tools] 开始 inspect_recipe
[Tools] 结束 inspect_recipe：completed
[Tools] 开始 inspect_recipe
[Tools] 结束 inspect_recipe：completed
[Movement] 已取消当前移动任务
[Tools] 开始 craft_item
[Tools] 结束 craft_item：uncertain
[Movement] 已取消当前移动任务
[Tools] 开始 inspect_inventory
[Tools] 结束 inspect_inventory：completed
[MineMate] 已发送回复
[Chat] ArmothRain: 任务进度
[MineMate] 已发送回复
[Chat] ArmothRain: 继续
[Agent] 服务返回失败或无效响应。
[MineMate] 已发送回复
[Chat] ArmothRain: 继续
[Agent] 服务返回失败或无效响应。
[MineMate] 已发送回复
[Chat] ArmothRain: 继续
[Agent] 服务返回失败或无效响应。
[MineMate] 已发送回复



========== 本次启动 ==========
[启动器] 已启动进程 PID=10612，请查看下方服务日志。
INFO:     Started server process [13704]

INFO:     Waiting for application startup.

2026-12-29 15:49:39 INFO    minemate.http [rid=-] [Agent] 服务启动 host=127.0.0.1 port=8000 node=http://127.0.0.1:3000 tool_calling=True memory=True log_level=INFO

INFO:     Application startup complete.

INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)

[启动器] 正在停止服务进程…

[启动器] PID=10612 已退出，退出码=1。

========== 本次启动 ==========
[启动器] 已启动进程 PID=16752，请查看下方服务日志。
INFO:     Started server process [25624]

INFO:     Waiting for application startup.

2026-12-29 15:49:52 INFO    minemate.http [rid=-] [Agent] 服务启动 host=127.0.0.1 port=8000 node=http://127.0.0.1:3000 tool_calling=True memory=True log_level=INFO

INFO:     Application startup complete.

INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)

2026-12-29 15:50:42 INFO    minemate.http [rid=60f71446] [HTTP] /api/agent/message 开始 player=ArmothRain message_len=5 generation=0

2026-12-29 15:50:42 INFO    minemate.agent [rid=60f71446] [Agent] 开始处理 player=ArmothRain message_len=5 tool_mode=True

2026-12-29 15:50:42 INFO    minemate.memory [rid=60f71446] [Memory] 开始轮次 session=a8d6a6f5b1324fbcb8b9d5d9f6202bad turn=56 events=1661

2026-12-29 15:50:54 WARNING minemate.memory.compaction [rid=60f71446] [Memory] 模型摘要失败，使用提取式摘要 reason=SUMMARY_TIMEOUT retry_seconds=300 fallback=1 attempts=1

2026-12-29 15:50:54 INFO    minemate.memory.compaction [rid=60f71446] [Memory] 压缩完成 turns=[49] events=60 context_before_tokens=40924 summary_tokens=1705 summarizer=adaptive

2026-12-29 15:50:54 INFO    minemate.memory [rid=60f71446] [Memory] 上下文已压缩 turn=56 context_tokens=40924->38905 summary_tokens=1705

2026-12-29 15:50:54 INFO    minemate.orchestration [rid=60f71446] [Runtime] 进度 task_id=44f2a43b9a884bcab0c24c2ae6469aff phase=planning operation=-

2026-12-29 15:51:24 WARNING minemate.llm [rid=60f71446] [LLM] 请求超时 model=deepseek-flash tools=False timeout=30.0s elapsed_ms=30004 error=TimeoutError

2026-12-29 15:51:24 WARNING minemate.orchestration.planner [rid=60f71446] [Planner] 规划输出无效 attempt=1 error=LLMError diagnostic={"reason": "PLAN_REQUEST_ERROR"}

2026-12-29 15:51:55 WARNING minemate.llm [rid=60f71446] [LLM] 请求超时 model=deepseek-flash tools=False timeout=30.0s elapsed_ms=30015 error=TimeoutError

2026-12-29 15:51:55 WARNING minemate.orchestration.planner [rid=60f71446] [Planner] 规划输出无效 attempt=2 error=LLMError diagnostic={"reason": "PLAN_REQUEST_ERROR"}

2026-12-29 15:51:55 WARNING minemate.orchestration.planner [rid=60f71446] [Planner] 规划失败，回退直接执行。

2026-12-29 15:51:55 INFO    minemate.orchestration [rid=60f71446] [Runtime] 上下文仍超过压缩阈值 task_id=44f2a43b9a884bcab0c24c2ae6469aff tokens=42184 threshold=24576 window=32768 active_batches=0；保留近期回执及未确认结果

2026-12-29 15:51:55 INFO    minemate.orchestration [rid=60f71446] [Runtime] 进度 task_id=44f2a43b9a884bcab0c24c2ae6469aff phase=thinking operation=-

2026-12-29 15:51:57 INFO    minemate.orchestration [rid=60f71446] [Runtime] 进度 task_id=44f2a43b9a884bcab0c24c2ae6469aff phase=executing operation=inspect_recipe

2026-12-29 15:51:57 INFO    minemate.orchestration [rid=60f71446] [Runtime] 进度 task_id=44f2a43b9a884bcab0c24c2ae6469aff phase=thinking operation=-

2026-12-29 15:51:59 INFO    minemate.orchestration [rid=60f71446] [Skills] 模型选择 skill=craft_item arguments={"count": 8, "item_name": "oak_planks"} player=ArmothRain call_id=call_00_2PIOsUZujyDfmpu7BolE2511

2026-12-29 15:51:59 INFO    minemate.orchestration [rid=60f71446] [Runtime] 进度 task_id=44f2a43b9a884bcab0c24c2ae6469aff phase=executing operation=craft_item

2026-12-29 15:52:00 INFO    minemate.execution [rid=60f71446] [Execution] 工具调用开始 task=2380b9966536448397bf9cfe31a430c4 tool=resolve_resource request_id=2380b9966536448397bf9cfe31a430c4_1 call=1

2026-12-29 15:52:00 INFO    minemate.execution [rid=60f71446] [Execution] 工具调用完成 task=2380b9966536448397bf9cfe31a430c4 tool=resolve_resource request_id=2380b9966536448397bf9cfe31a430c4_1 success=True status=completed error=TOOL_FAILED elapsed_ms=14

2026-12-29 15:52:00 INFO    minemate.execution [rid=60f71446] [Execution] 工具调用开始 task=2380b9966536448397bf9cfe31a430c4 tool=inspect_recipe request_id=2380b9966536448397bf9cfe31a430c4_2 call=2

2026-12-29 15:52:00 INFO    minemate.execution [rid=60f71446] [Execution] 工具调用完成 task=2380b9966536448397bf9cfe31a430c4 tool=inspect_recipe request_id=2380b9966536448397bf9cfe31a430c4_2 success=True status=completed error=TOOL_FAILED elapsed_ms=11

2026-12-29 15:52:00 INFO    minemate.execution [rid=60f71446] [Execution] 工具调用开始 task=2380b9966536448397bf9cfe31a430c4 tool=inspect_recipe request_id=2380b9966536448397bf9cfe31a430c4_3 call=3

2026-12-29 15:52:00 INFO    minemate.execution [rid=60f71446] [Execution] 工具调用完成 task=2380b9966536448397bf9cfe31a430c4 tool=inspect_recipe request_id=2380b9966536448397bf9cfe31a430c4_3 success=True status=completed error=TOOL_FAILED elapsed_ms=11

2026-12-29 15:52:00 INFO    minemate.execution [rid=60f71446] [Execution] 工具调用开始 task=2380b9966536448397bf9cfe31a430c4 tool=craft_item request_id=2380b9966536448397bf9cfe31a430c4_4 call=4

2026-12-29 15:52:00 INFO    minemate.execution [rid=60f71446] [Execution] 工具调用完成 task=2380b9966536448397bf9cfe31a430c4 tool=craft_item request_id=2380b9966536448397bf9cfe31a430c4_4 success=True status=uncertain error=TOOL_FAILED elapsed_ms=55

2026-12-29 15:52:00 WARNING minemate.execution [rid=60f71446] [Execution] 任务失败 task=2380b9966536448397bf9cfe31a430c4 code=UNCONFIRMED_RESULT uncertain=True calls=4

2026-12-29 15:52:00 INFO    minemate.execution [rid=60f71446] [Execution] task=2380b9966536448397bf9cfe31a430c4 status=uncertain

2026-12-29 15:52:00 INFO    minemate.orchestration [rid=60f71446] [Skills] 执行结算 internal_calls=4 internal_limit=192 round_calls=2 round_limit=128

2026-12-29 15:52:00 INFO    minemate.orchestration [rid=60f71446] [Runtime] 进度 task_id=44f2a43b9a884bcab0c24c2ae6469aff phase=thinking operation=-

2026-12-29 15:52:03 INFO    minemate.orchestration [rid=60f71446] [Runtime] 进度 task_id=44f2a43b9a884bcab0c24c2ae6469aff phase=executing operation=inspect_inventory

2026-12-29 15:52:03 INFO    minemate.orchestration [rid=60f71446] [Runtime] 进度 task_id=44f2a43b9a884bcab0c24c2ae6469aff phase=thinking operation=-

2026-12-29 15:52:08 INFO    minemate.orchestration [rid=60f71446] [Runtime] 任务生命周期 task_id=44f2a43b9a884bcab0c24c2ae6469aff state=needs_inspection reason=unknown_result resume=inspect settled=False

2026-12-29 15:52:08 INFO    minemate.orchestration [rid=60f71446] [Runtime] 完成任务 status=partial steps=5 tools=4

2026-12-29 15:52:08 INFO    minemate.orchestration [rid=60f71446] [Runtime] 进度 task_id=44f2a43b9a884bcab0c24c2ae6469aff status=partial phase=finished

2026-12-29 15:52:08 INFO    minemate.http [rid=60f71446] [HTTP] /api/agent/message 完成 player=ArmothRain status=200 elapsed_ms=85856

INFO:     127.0.0.1:55103 - "POST /api/agent/message HTTP/1.1" 200 OK

INFO:     127.0.0.1:56787 - "GET /api/agent/runtime/ArmothRain HTTP/1.1" 200 OK

2026-12-29 15:54:55 INFO    minemate.http [rid=484ebea3] [HTTP] /api/agent/message 开始 player=ArmothRain message_len=2 generation=0

2026-12-29 15:54:55 INFO    minemate.agent [rid=484ebea3] [Agent] 开始处理 player=ArmothRain message_len=2 tool_mode=True

2026-12-29 15:54:55 INFO    minemate.memory [rid=484ebea3] [Memory] 开始轮次 session=a8d6a6f5b1324fbcb8b9d5d9f6202bad turn=57 events=1690

2026-12-29 15:54:55 INFO    minemate.memory.compaction [rid=484ebea3] [Memory] 使用提取式摘要 reason=cooldown skipped=1

2026-12-29 15:54:55 INFO    minemate.memory.compaction [rid=484ebea3] [Memory] 压缩完成 turns=[50] events=17 context_before_tokens=42013 summary_tokens=1940 summarizer=adaptive

2026-12-29 15:54:55 INFO    minemate.memory [rid=484ebea3] [Memory] 上下文已压缩 turn=57 context_tokens=42013->41768 summary_tokens=1940

2026-12-29 15:54:55 INFO    minemate.orchestration [rid=484ebea3] [Runtime] 未恢复任务 reason=not_resumable status=partial policy=inspect

2026-12-29 15:54:55 INFO    minemate.orchestration [rid=484ebea3] [Runtime] 任务生命周期 task_id=f0c8331c31434cf5a519b276fd252705 state=failed reason=model_error resume=none settled=True

2026-12-29 15:54:55 INFO    minemate.orchestration [rid=484ebea3] [Runtime] 进度 task_id=f0c8331c31434cf5a519b276fd252705 status=failed phase=finished

2026-12-29 15:54:55 WARNING minemate.agent [rid=484ebea3] [Agent] 消息处理失败 | player=ArmothRain code=RESUME_INSPECTION_REQUIRED status=409 message_len=2 active=1 elapsed_ms=100 | LLMError: 原任务不能直接续做：请先核实已执行的操作和剩余目标，再明确指定下一步。

2026-12-29 15:54:55 WARNING minemate.http [rid=484ebea3] [HTTP] /api/agent/message 失败 player=ArmothRain status=409 code=RESUME_INSPECTION_REQUIRED elapsed_ms=101

INFO:     127.0.0.1:56790 - "POST /api/agent/message HTTP/1.1" 409 Conflict

2026-12-29 15:55:10 INFO    minemate.http [rid=a9e198d6] [HTTP] /api/agent/message 开始 player=ArmothRain message_len=2 generation=0

2026-12-29 15:55:10 INFO    minemate.agent [rid=a9e198d6] [Agent] 开始处理 player=ArmothRain message_len=2 tool_mode=True

2026-12-29 15:55:10 INFO    minemate.memory [rid=a9e198d6] [Memory] 开始轮次 session=a8d6a6f5b1324fbcb8b9d5d9f6202bad turn=58 events=1696

2026-12-29 15:55:10 INFO    minemate.memory.compaction [rid=a9e198d6] [Memory] 使用提取式摘要 reason=cooldown skipped=2

2026-12-29 15:55:10 INFO    minemate.memory.compaction [rid=a9e198d6] [Memory] 压缩完成 turns=[51] events=20 context_before_tokens=41775 summary_tokens=2137 summarizer=adaptive

2026-12-29 15:55:10 INFO    minemate.memory [rid=a9e198d6] [Memory] 上下文已压缩 turn=58 context_tokens=41775->41236 summary_tokens=2137

2026-12-29 15:55:10 INFO    minemate.orchestration [rid=a9e198d6] [Runtime] 未恢复任务 reason=not_resumable status=partial policy=inspect

2026-12-29 15:55:10 INFO    minemate.orchestration [rid=a9e198d6] [Runtime] 任务生命周期 task_id=86f01eea3af64a898e06f621a865cfbe state=failed reason=model_error resume=none settled=True

2026-12-29 15:55:10 INFO    minemate.orchestration [rid=a9e198d6] [Runtime] 进度 task_id=86f01eea3af64a898e06f621a865cfbe status=failed phase=finished

2026-12-29 15:55:10 WARNING minemate.agent [rid=a9e198d6] [Agent] 消息处理失败 | player=ArmothRain code=RESUME_INSPECTION_REQUIRED status=409 message_len=2 active=1 elapsed_ms=89 | LLMError: 原任务不能直接续做：请先核实已执行的操作和剩余目标，再明确指定下一步。

2026-12-29 15:55:10 WARNING minemate.http [rid=a9e198d6] [HTTP] /api/agent/message 失败 player=ArmothRain status=409 code=RESUME_INSPECTION_REQUIRED elapsed_ms=89

INFO:     127.0.0.1:56793 - "POST /api/agent/message HTTP/1.1" 409 Conflict

2026-12-29 15:55:46 INFO    minemate.http [rid=743d87bb] [HTTP] /api/agent/message 开始 player=ArmothRain message_len=2 generation=0

2026-12-29 15:55:46 INFO    minemate.agent [rid=743d87bb] [Agent] 开始处理 player=ArmothRain message_len=2 tool_mode=True

2026-12-29 15:55:46 INFO    minemate.memory [rid=743d87bb] [Memory] 开始轮次 session=a8d6a6f5b1324fbcb8b9d5d9f6202bad turn=59 events=1702

2026-12-29 15:55:46 INFO    minemate.memory.compaction [rid=743d87bb] [Memory] 使用提取式摘要 reason=cooldown skipped=3

2026-12-29 15:55:46 INFO    minemate.memory.compaction [rid=743d87bb] [Memory] 压缩完成 turns=[52] events=21 context_before_tokens=41243 summary_tokens=2131 summarizer=adaptive

2026-12-29 15:55:46 INFO    minemate.memory [rid=743d87bb] [Memory] 上下文已压缩 turn=59 context_tokens=41243->40469 summary_tokens=2131

2026-12-29 15:55:46 INFO    minemate.orchestration [rid=743d87bb] [Runtime] 未恢复任务 reason=not_resumable status=partial policy=inspect

2026-12-29 15:55:46 INFO    minemate.orchestration [rid=743d87bb] [Runtime] 任务生命周期 task_id=f35fed2f02b84c6baba7e0676cd4ef46 state=failed reason=model_error resume=none settled=True

2026-12-29 15:55:46 INFO    minemate.orchestration [rid=743d87bb] [Runtime] 进度 task_id=f35fed2f02b84c6baba7e0676cd4ef46 status=failed phase=finished

2026-12-29 15:55:46 WARNING minemate.agent [rid=743d87bb] [Agent] 消息处理失败 | player=ArmothRain code=RESUME_INSPECTION_REQUIRED status=409 message_len=2 active=1 elapsed_ms=107 | LLMError: 原任务不能直接续做：请先核实已执行的操作和剩余目标，再明确指定下一步。

2026-12-29 15:55:46 WARNING minemate.http [rid=743d87bb] [HTTP] /api/agent/message 失败 player=ArmothRain status=409 code=RESUME_INSPECTION_REQUIRED elapsed_ms=107

INFO:     127.0.0.1:56798 - "POST /api/agent/message HTTP/1.1" 409 Conflict

