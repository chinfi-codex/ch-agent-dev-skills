## 票状态与进度事件（progress.jsonl）

### 精简票状态流
- `proposed`（`/issue-split` 草稿）→ `[门②人审]` → `confirmed`
- `confirmed` → `in-progress`（`delivery.py start` + `/implement`）
- `in-progress` → `merged`（`delivery.py merge` 入集成分支并自动释放 worktree，解锁下游 `blocked-by`）
- `merged` → `done`（`feature_closeout.py finalize` 验收合 `main` 后统一切换）
- 异常态：`needs-human`（存在活动 `human-decision` 包的等待态）、`deferred`、`cancelled`。

### 事件记录原则
- 票文件 frontmatter 的 `status` 是权威状态；`progress.jsonl` 由 `delivery.py` 与 `feature_closeout.py` 自动追加关键里程碑事件（`merged` / `feature-verified` / `feature-merged` / `accepted`），不要求手工补写繁琐的中间事件或微秒级 phase 计时埋点。
- 续跑或查看全景优先用：
  - `python3 ../shared/scripts/progress.py resume-pack --repo <项目根> [--feature-dir <campaign>]`（冷启动紧凑上下文包）
  - `python3 ../shared/scripts/progress.py status --repo <项目根>`
