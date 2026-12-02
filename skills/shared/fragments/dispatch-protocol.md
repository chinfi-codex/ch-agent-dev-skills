## 派发协议（主会话 → 实现 / 独立评审子会话）

### 1. 路由校验（开派前一次）
- `python3 ../shared/scripts/agents_config.py validate --config ./dev/agents-config.md`
- `python3 ../shared/scripts/dispatch_config.py validate --config ./dev/agents-config.md --host <当前宿主>`
- 路由必须显式命中配置（`development.default/escalated`、`supervisor-review`；Orca 按 `skills/orca/SKILL.md` 结构化派发）。仅 provider 限流/不可用故障才按显式 fallback 切换，测试失败/设计缺陷/越界绝不静默换模型。

### 2. 最小派发 Prompt（不粘贴大段原文）
派发只传 6 项，子会话按需直读源文件：
1. 身份与角色（`host` / `role` / `tier` / `model` / `effort`）
2. 任务目标（实现某票 `/implement` 或候选独立评审 `/ai-review`）
3. 工作目录（`delivery.py start` 返回的 worktree，或集成 worktree）
4. 冻结来源路径（票路径、`ticket-context.json` 或 `candidate.json` + `review-handoff.json`）
5. 预期输出路径（`impl/<id>/` 或 `integration/`）
6. 约束提醒：不直接问人（遇阻塞返回结构化 `human-decision` 草案）、不改票状态、不自行合并。

### 3. 写查分离与清理
- 独立评审必须使用独立于主会话及所有实现者的新会话（`reviewer.session != implementer.session`）。Orca 通过 `orca_review.py` 做实时原生证明；其余宿主按客观会话隔离与报告/diff 哈希校验（不再侵入宿主终端标题做 Base64 隐写）。
- 票合并后 `delivery.py merge` 自动释放票 worktree（自动跳过 `node_modules`/`.venv` 等可重生成缓存目录）；收口清理统一走 `progress.py close-and-clean`。
