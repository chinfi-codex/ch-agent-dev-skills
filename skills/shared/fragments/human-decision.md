## Human Decision 协议（3 态极简版）

需要人拍板的事项（业务口径、红线冲突、连续失败 2 次、合并/发布外授权）统一落盘到 `<campaign>/decisions/<id>.json`，由主会话唯一发问，防止子会话越权问人或静默放行。

### 3 状态流转：`open` → `answered` → `closed`
- 任何 `open` 或 `answered`（尚未应用关闭）的阻塞决策包都会自动阻止 `process_check`、`delivery.merge` 与 `feature_closeout`。
- 子会话遇阻塞：停止并向主会话返回决策要素（`question` / `reason` / `options` / `recommended`），不直接调用提问组件。
- 主会话处理仅需 3 条紧凑命令（默认单行摘要 JSON 输出，减少上下文消耗；`--verbose` 输出全文）：
```bash
# 1. 创建 open 决策包（可传 --input <json> 或内联参数）
python3 ../shared/scripts/human_decision.py ask --repo <项目根> --feature <scope键> [--issue issue-NNN] \
  --question "<核心决策>" --reason "<为何不能自定>" --option "opt1:动作1:代价" --option "opt2:动作2:代价" --recommended opt1
# 2. 用 AskUserQuestion 问人后记录回答（open -> answered）
python3 ../shared/scripts/human_decision.py answer --repo <项目根> --feature <scope键> --id <id> --selected <opt> [--note "<补充>"]
# 3. 执行对应处理后关闭决策包（answered -> closed，解除合并阻塞）
python3 ../shared/scripts/human_decision.py close --repo <项目根> --feature <scope键> --id <id> [--outcome applied|cancelled] [--note "<结果>"]
```
- 核对是否存在未关闭决策：`human_decision.py check --repo <项目根> --feature <scope键> [--issue issue-NNN]`。
- 无人值守时只执行 `ask` 落盘并继续其余无依赖票，绝不伪造回答。
