# Feature Closeout 模式参考（按仓库 `feature-closeout.mode` 仅读对应一节）

所有模式共享同一原则：票级只跑 `DoD + fast` 并合入集成分支；整需求独立评审（含反向需求覆盖核对）、去重候选复跑（`verify_issue.py run-candidate`）、关联测试与业务验收集中在冻结候选执行一次；`merge-main` / `push` / Prod 部署始终由人独立显式授权。

## 1. `local-human`（默认本机集成分支）
1. 全票 `merged` 后同步 `main` 到集成分支，执行 `feature_closeout.py freeze`（生成 `candidate.json` / `acceptance-plan.json` / `review-handoff.json`）。
2. 先执行 `verify_issue.py run-candidate`（全票冻结 DoD + 同候选 `fast` 自动去重只跑 1 遍，支持跨会话 `--resume`，全通过产出 `candidate-verification.json` 与每票 `verification-supervisor.json`；任一失败直接回修，不在红候选上浪费评审 token）。
3. 确认 `candidate-verification.json` 全通过后，派发独立会话 `/ai-review`（产出含 `## 需求覆盖核对` 的 `feature-review[-rN].md` 与 `feature-review-receipt.json`；回修轮同样严格按 `freeze → run-candidate → /ai-review` 顺序推进）。
4. 按需执行 `scoped_select.py --repo <集成worktree> --config ./dev/agents-config.md --run`（或显式传 `--test-dir` / `--scan`，包 `test_slots.py run`）与 `command` / `browser-agent` AC，记录 `business-results.json` 与 `evidence.md`。
5. 生成 `feature_closeout.py report` 并过 `check --phase verify --record`；完成人工 AC 实测/复核/豁免后更新最终报告。
6. 取得用户明确 `merge-main` 原话确认写入 `confirmation.md`，运行 `delivery.py promote` 合入 `main`，再 `feature_closeout.py finalize` 转 `done` 并清理。

## 2. `pr`（Gitea 人工 PR 合并）
- 候选门（`freeze → run-candidate → 独立评审含覆盖核对` / 业务 AC / report / `check --phase verify`）与 `local-human` 完全一致；不写 `confirmation.md`。
- 经 campaign 授权推送集成分支 → 用户在 Gitea 建并合并 PR → 填写 `integration/pr.json` → `delivery.py promote` 核验登记 → `finalize`。

## 3. `server-enforced` / `cooperative-ci`（远端 CI full 门）
- 候选门与上述一致，额外要求登记分支 push 触发 CI full。
- `delivery.py promote --run-id <id>` 通过 `ci_proof.py` 在线核验 CI run、artifact 与候选 tree；`cooperative-ci` 报告须注明“无服务端强制”，不得从 `server-enforced` 自动降级。
