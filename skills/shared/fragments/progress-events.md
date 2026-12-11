## 票状态与进度事件（progress.jsonl）

### 精简票状态流
- `proposed`（`/issue-split` 草稿）→ `[门②人审]` → `confirmed`
- `confirmed` → `in-progress`（主会话派发时更新票 frontmatter `status`；`delivery.py start` 仅建票分支/worktree 并冻结 `ticket-context.json`，不修改票文件）
- `in-progress` → `merged`（`delivery.py merge` 入集成分支并自动释放 worktree，解锁下游 `blocked-by`）
- `merged` → `done`（`feature_closeout.py finalize` 验收合 `main` 后统一切换）
- 异常态：`needs-human`（存在活动 `human-decision` 包的等待态）、`deferred`、`cancelled`。

### 事件记录原则
- 票文件 frontmatter 的 `status` 是权威状态，仅由主会话或 `delivery.py merge` / `feature_closeout.py finalize` 改写（被派发的 `/implement` 会话不改票状态）；`progress.jsonl` 仅由 `delivery.py` 与 `feature_closeout.py` 自动追加关键里程碑事件（`merged` / `feature-verified` / `feature-merged` / `accepted`）。`progress.py` 仅为只读视图与对账工具、不提供手工写事件 CLI，不要求手写 `in-progress` / `in-review` / `mr-submitted` 等中间事件。
- 续跑或查看全景优先用：
  - `python3 ../shared/scripts/progress.py resume-pack --repo <项目根> [--feature-dir <campaign>]`（冷启动紧凑上下文包）
  - `python3 ../shared/scripts/progress.py status --repo <项目根>`
