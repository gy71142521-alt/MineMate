# V2 新组合泛化评测

基线代码提交：`cde9eb561f9bcd02e7a3beb89156f74d8133deb6`（V1 修复合并后的干净基线）。V2 的命令用例和模拟场景单独放在本目录，全部标为 `holdout`，不会混进 V1 的 180 条用例。

范围为四组各五条：多阶段生产、失败恢复、执行中改目标、信息不足时澄清。steering组由受控模拟器在一项真实运行时动作后送入 `AgentRuntime.accept_steering()`；评分检查消息送达、计划修订、后续目标和旧目标是否还被执行。它验证Runtime集成路径，不模拟Minecraft物理。

## 固定回归

在 `agent` 目录运行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s test -p test_evaluation_v2.py -v
```

不调用模型、也不连接游戏的完整手写回放：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --cases evaluation\v2\cases.jsonl --scenarios evaluation\v2\scenarios.json --replay evaluation\v2\replays.json --mode replay --split all --limit 20 --max-steps 16 --output ..\data\evaluation\v2-replay
```

首次真实模型评测会产生供应商费用，只调用真实模型，游戏侧仍为内存模拟：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m evaluation.runner --cases evaluation\v2\cases.jsonl --scenarios evaluation\v2\scenarios.json --mode live --allow-paid --split holdout --limit 20 --repeat 1 --max-steps 16 --timeout 90 --max-model-requests 120 --output ..\data\evaluation\v2-live-first
```

评测结果须保留模型版本、suite/source/evaluator/prompt/catalog指纹、coverage和真实请求数。评分规则遇到结果后若有修改，应保留首轮报告，修复后单独输出诊断复跑，不能把它说成独立盲测。V2不是Minecraft实际验收；它也不证明多Agent协作能力。

首轮真实模型结果已保存在 `data/evaluation/v2-live-first/`：20条中5通过、13失败、2待补场景。上述三个JSON文件保留首轮版本，不再用于调分；后续使用[diagnostic诊断副本](diagnostic/README.md)。
