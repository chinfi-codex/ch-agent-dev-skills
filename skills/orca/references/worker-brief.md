# 派发模板

填写实际路径和身份，不发送占位符。附上 Orca 原生注入的 task/dispatch 通信契约；worker 不递归调用 /orca。

## 实现

执行本项目 /implement。输入：campaign、issue、冻结 ticket-context、指定工作区与分支、scope、DoD、配置路径、实际路由。不得修改他人工作、自行合并/push/清场或直接向用户提问。

完成返回提交、context、verification、process-check-ticket、impl-log、遗留事项和决策请求。按原生协议携带当前 taskId/dispatchId 报告成功或失败，不能把失败报成功。

## 独立评审

执行 /ai-review。首轮或 `review-handoff.json` 要求 `full` 时评审冻结 candidate 的完整 `review_base..candidate`；回修轮若 `review-handoff.json` 的 `review_scope_recommendation.mode == "incremental"`，默认执行受控增量复审（`incremental_base..candidate` + 上轮 BLOCKER 闭环 + 修复票覆盖，写 `feature-review-r<N>.md` 保留上轮报告供校验链核对，触及核心契约时可升级 `full`）。输入全部票、tech-spec、验收计划、候选、实现者身份和历史 review-handoff。报告与 receipt 按项目规则落盘；不得修代码。身份或候选核验失败时报告阻塞。

Orca 本地 structured 评审须按 native-review.md：派发前在 Task spec 固定 scope 标记（增量轮加 `--review-scope incremental`），报告完成后由 worker 将 result 标记放入 worker_done body；协调者不代写结果。
