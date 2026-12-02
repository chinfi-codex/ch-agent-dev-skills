## Dev Artifact 路径约定

开发产物根：`./dev/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/`（配置在 `./dev/agents-config.md`）。

```text
<campaign>/
  <feature-summary>-tech-spec-YYYY-MM-DD.md
  acceptance-plan.yaml            # 本 campaign 验收计划唯一真源
  research/<topic>-{how|why}-YYYY-MM-DD.md  # 按需归档
  issues/issue-NNN-<短名>.md       # 票本地真源
  impl/issue-NNN/
    ticket-context.json           # 门②静态契约
    impl-log-issue-NNN.md         # 精简实现决策与风险备忘
    verification-implementer.json # 真实执行证据 + raw/<gen>/ 原始日志
    process-check-ticket.json     # 票级核验结果（delivery.merge 复用）
  integration/                    # 候选收口（可选 integration/<round>/）
    candidate.json / review-handoff.json / acceptance-plan.json
    feature-review.md             # 独立评审 + 需求覆盖核对统一报告
    feature-review-receipt.json
    candidate-verification.json   # 去重 run-candidate 汇总
    evidence.md / business-results.json / acceptance-report.md
    confirmation.md (或 pr.json)
  decisions/<decision-id>.json    # 3 态 human-decision 真源
  unattended.md                   # 仅无人值守时创建
  prototypes/<短名>/               # 一次性原型与 verdict
```

关键规则：
- 所有 dev 产物写**主工作区** `./dev/`；票 worktree 建在 `.worktrees/<module>/<feature>/<campaign>/<issue-id>/`，并将 `<worktree>/dev` 软链指向主工作区 `dev/`（严禁复制实体 `dev/`）。
- 票合入集成分支后 `delivery.merge` 自动释放 worktree；分支与过程物留至 feature `finalize` 后经 `progress_cleanup` 统一清理。
- 架构边界规则在 `docs/ARCH-CHECK.json`，`docs/ARCHITECTURE.md` 可直接维护简洁文本。
