# Feature 符合性核对：<feature-slug>（可选独立报告）

> 说明：标准流程已在 `/ai-review` 的 `feature-review.md` 中内嵌 `## 需求覆盖核对` 表一次性完成覆盖核对，**无需再单独产出本文件**。
> 仅当需要独立于代码评审额外生成 `conformance-feature.md` 时使用本模板。

```yaml
issue: feature
candidate: <candidate.json 的 candidate 完整 commit>
candidate_tree: <candidate.json 的 candidate_tree>
verdict: conform        # conform / deviate / missing
checker: main-session   # main-session / dispatched
checker_session: <实际宿主会话或 agent ID>
date: YYYY-MM-DD
coverage:
  issues: [issue-001, issue-002]       # 与 candidate 冻结票组精确一致
  specs:
    - {path: dev/features/<module>/<slug>/<spec>.md, sha256: <当前 spec SHA256>}
```

## Feature 级覆盖核对

先不看各票 impl-log，从 PRD / change-request 全部 AC 与 tech-spec 行为点反向枚举，再打开 candidate 代码、测试与 `verification-supervisor.json` 逐条判定：

| # | 需求点 | 来源（PRD AC / spec 锚点） | 票 | 判定（已实现 / 语义偏差 / 未实现） | 核对依据（candidate 代码:符号、测试、verification-supervisor.json#DoD） |
|---|---|---|---|---|---|

## 偏差与缺口详情

verdict ≠ conform 时逐条写需求要求、实现偏差与修复票；conform 时写「无」。

## 抽查记录

实际打开核对过的 candidate 代码位置与结论（至少覆盖关键主路径与跨票接缝）。
