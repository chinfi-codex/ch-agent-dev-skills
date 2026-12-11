## 监督循环（主会话协调协议）

主会话独占：正式票状态改写、`delivery.py merge/promote`、唯一对人发问与 `human_decision.py`、feature 冻结与收口。被派发子会话不直接问人、不改票状态、不自行合并。

### 1. 冷启动与票级推进循环
1. **冷启动先取摘要包**：新会话或续跑先运行 `python3 ../shared/scripts/progress.py resume-pack --repo <项目根> --feature-dir <campaign目录>`，直接定位在途票、可开工票、阻塞决策与未闭合 findings，不盲目全量重读目录或回放 `progress.jsonl`。
2. **并行派发**：按 `dispatch.parallel-max` 并行启动无未完成 `blocked-by` 且 `declared-scope` 不冲突的 `confirmed` 票（见 `dispatch-protocol.md`）。
3. **票级合入集成分支**：实现者返回并通过 `process_check.py --phase ticket` 后，主会话执行 `delivery.py merge --context <ticket-context.json>`：
   - 已解耦开工 `source_head`，正常提交验证后**直接合并，无需无意义 `delivery.rebase`**；
   - 并行票改动文件不相交且 `merge-tree` 无冲突时**直接三方合入**；仅文件重叠/冲突时再走 `delivery.rebase` → 重验；
   - `delivery.merge` 复用最新匹配的 `process-check-ticket.json`，写 `merged` 事件并自动释放 worktree（分支留到 finalize）；主会话须核对返回结果 `release.status` 为 `released`（或无 worktree 时 `skipped`），若出现 `blocked` / `failed` / `needs-attention` 则按 `stderr` 提示排障或执行 `progress.py reconcile --kind cleanup --apply`。
4. **失败与阻塞**：同一票实现验证连续失败 2 次或命中红线/需业务拍板，走 `human-decision.md` 建决策包问人；无人值守（`unattended.md` 存在）只落盘 `open` 决策包并推进其余无依赖票。

### 2. Feature 候选收口（全票 `merged` 后执行一次）
详细分模式步骤按仓库 `feature-closeout.mode` 仅读 `../shared/references/closeout-modes.md` 对应一节；收口产物结构与字段规则见 `../shared/templates/feature-closeout.md`（需要远端 MR/PR 描述时见 `../shared/templates/mr-description.md`）：
1. 在集成 worktree 同步 `main`，执行 `feature_closeout.py freeze --feature-dir <campaign> --repo <集成worktree>`（验证全票 `merged`、无活跃决策、`arch_check.py check` 依赖边界通过，生成 `candidate.json` / `acceptance-plan.json` / `review-handoff.json`）。
2. **先执行去重候选复跑（先于评审，避免在红候选上浪费评审 token，并产出真实 `verification-supervisor.json`）**：`verify_issue.py run-candidate --candidate <candidate.json> --repo <集成worktree>`（全候选 `quality-gate.fast` 自动去重只跑 1 次；跨会话支持 `--resume` 复用已通过票；全票通过产出 `integration/[round/]candidate-verification.json` 与每票 `verification-supervisor.json`）。若任一票失败，直接建修复票合入并重跑 `freeze → run-candidate`，不启动评审。
3. **再发起整需求独立评审（含反向需求覆盖核对）**：确认 `candidate-verification.json` 存在且 `all-passed == true` 后，派发独立 `supervisor-review` 会话执行 `/ai-review`，产出含 `## 需求覆盖核对` 的 `integration/[round/]feature-review.md` 与 `feature-review-receipt.json`（与原 `conformance-feature.md` 合二为一，不再重复独立跑第二轮反向枚举）。
4. 评审若出 BLOCKER：按 findings 建修复票（升级 `development.escalated`）合入集成分支，重新 `freeze` → **先执行 `verify_issue.py run-candidate` 全通过** → 再读取 `review-handoff.json` 的 `review_scope_recommendation` 触发新一轮 `/ai-review`（当 `mode == "incremental"` 时走增量复审，只审 `incremental_base..candidate` + 上轮 BLOCKER 闭环 + 新增修复票覆盖，产出 `feature-review-r<N>.md` 与 `--review-scope incremental` 回执；仅当 `mode == "full"`（`main_head` / `spec` / `plan` / `config` 变动）或改动触及核心契约/跨模块公共面时升级全量复审）。
5. 执行 `scoped_select.py --repo <集成worktree> --config ./dev/agents-config.md --run`（或在未配项时显式指定 `--test-dir <测试目录> --scan <源码根>`，经 `test_slots.py run` 限流）与 `command` / `browser-agent` AC，运行 `feature_closeout.py report` + `check --phase verify --record`。
6. 人工 AC 实测/复核/豁免 → 更新最终 `report` → 取得用户明确 `merge-main` 原话确认写 `confirmation.md`（`pr` 模式由人在 Gitea 建并合并 PR 后填 `pr.json`）→ `delivery.py promote` 合入 `main` → `feature_closeout.py finalize` 转 `done` 并清理。
7. `merge-main`、远端 `push`、Prod 部署/回滚永远由人独立显式授权，无人值守绝不越权。
