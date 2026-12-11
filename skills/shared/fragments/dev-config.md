## Dev 配置（agents-config v2）

开工前运行 `python3 ../shared/scripts/agents_config.py validate --config ./dev/agents-config.md`；缺配置先跑 `/setup-dev`。A 类仓禁止 `/implement`（仅只读辅助）。

核心执行纪律：
- **票级内环固定 `DoD + fast`**：由 `verify_issue.py` 真实执行并落盘结构化证据；禁止票级跑 `scoped` / `full`。`full` 仅有远端 CI 入口，本机永不补跑 `full`。
- **拆票与范围**：`ticket-max-files`（默认 10）/ `ticket-max-loc`（默认 400）为超限预警（`WARN`），避免为凑上限把机械改动强拆成多票。`verify-policy.deny` 绝对禁止（命中即 `FAIL`）；`repo-level: C` 允许 ≤2 个相邻非 deny 支撑文件记 `WARN` 供评审确认，`B` 级仓保持严格 scope。
- **测试纪律（防膨胀语义分层）**：优先原地扩展既有领域测试（`append-only` 免映射，同走 `verify_issue.py red --selector` 见红）；退役/归并删除须在 `tech-spec §3.1` 声明 `[删除]`/`[临时]` 并由 feature 评审核验覆盖守恒；严禁未声明删除或弱化既有测试；过渡/并行切片放 `transient-dir` 标 `[临时]` 并在 `freeze` 前归零；已知失败隔离清单格式见 `../shared/templates/quarantine-list.yaml`。`generated-refresh` 按配置核验生成物。
- **单源合并与并行**：`ticket-context.json` 只冻结门②静态契约；提交并验证后直接 `delivery.py merge`，**无需无意义 `rebase`**。并行票改动文件不相交且 `merge-tree` 无冲突时直接三方合入集成分支，仅真实冲突/文件重叠才需 `delivery.rebase` 重验。
- **候选级统一审验与分级**：独立评审（含 `## 需求覆盖核对`）、去重 `run-candidate`（整候选 `fast` 只跑 1 遍）与业务 AC 在冻结候选执行一次；`repo-level: C` 单票小改走轻量覆盖核对通道。各 closeout 模式细则按当前配置仅按需读 `../shared/references/closeout-modes.md`，产物结构见 `../shared/templates/feature-closeout.md`。
- **派发与信任**：`supervisor-review` 用于监督/独立评审，`development.default / escalated` 用于实现。先用 `dispatch_config.py validate/resolve` 校验当前宿主路由（Codex 可选配 `supervisor` 路由；Orca 按 `skills/orca/` 原生结构化派发）。独立评审强制写查分离（`reviewer.session != implementer.session`）。
