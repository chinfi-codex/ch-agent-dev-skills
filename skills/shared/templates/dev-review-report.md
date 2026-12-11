# Feature Review Report：<feature-slug>

> 统一整需求独立评审报告：一次通读覆盖代码质量评审与反向需求覆盖核对，满足 feature 收口门（无需再单独产出 `conformance-feature.md`）。

| 项 | 内容 |
|---|---|
| feature | `<feature-module>/<feature-slug>` |
| 固定 base / merge base | `<review_base>` / `<candidate.merge_base>` |
| 候选 HEAD / tree | `<candidate.candidate>` / `<candidate.candidate_tree>` |
| diff / plan 哈希 | `<diff_sha256>` / `<candidate.acceptance_plan.sha256>` |
| 评审范围 | `full`（`review_base..candidate`） / `incremental`（`incremental_base..candidate`，未改文件 `carried-over` 继承自上轮） |
| 评审引擎与模式 | open-code-review（ocr），`delegate` / `local` / `ci` |
| 全部实现者 | `<issue → host:session/agent>` |
| 评审者与信任级别 | `<host:session/agent>`；`host-verified` / `session-isolated` / `operator-attested`；回执 `integration/[round/]feature-review-receipt.json` |
| 结论 | `pass` / `pass-with-notes` / `blocked` |

## 覆盖统计

```yaml
total_files: N
reviewed_files: N
skipped_files: N       # 每个附原因
carried_over_files: 0  # 仅 incremental 复审轮：未改动文件沿用上轮覆盖
coverage_rate: N%
```

## 需求覆盖核对（反向枚举）

> 先不看各票 impl-log，从 PRD / change-request 全部 AC 与 tech-spec 行为点独立列出，再对照 candidate 代码、测试与已完成 `run-candidate`（`candidate-verification.json` 绑定）产出的 `verification-supervisor.json#DoD` 逐条判定；必须覆盖全部候选票。`来源` 列**必须包含 `#` 节/AC 锚点**（如 `prd#AC-01`、`tech-spec#3.1`），`未实现` 或 `语义偏差` 直接计入 BLOCKER。

| # | 需求点 | 来源（须含 `#` 锚点，如 `prd#AC-01` / `tech-spec#3.1`） | 票 | 判定（已实现 / 语义偏差 / 未实现） | 核对依据（`代码:符号` / 测试路径 / `verification-supervisor.json#DoD-N`） |
|---|---|---|---|---|---|

## 评审发现（ocr findings 原样映射）

| # | 严重度 | 类别 | 位置 | 内容 |
|---|---|---|---|---|
| 1 | critical/high/medium/low | bug/security/performance/maintainability/test/... | `path:start-end` | `<finding 原文>` |

## 票级分区与语义复核

| 票 | merged commit | 主要改动 | 跨票接口 / 架构边界 / 测试与清理结论 |
|---|---|---|---|

- 架构与边界：`arch_check.py check` 无 error、`docs/ARCHITECTURE.md` 无明显失真、规则放宽有依据。
- 测试质量与防膨胀：对照 `review-handoff.json` 的 `test_delta` / `test_disposition` 核验——声明式删除覆盖守恒、既有测试修改无弱化、新增/纯追加见红有效、无票号/墓碑/未清零 `[临时]` 残留、旧实现已清理无双路径、生成器洁净。

| 测试路径 | 变更类别(`append-only`/`declared-retire`/`contract-evolve`/`new-persistent`) | 覆盖守恒与反弱化结论 |
|---|---|---|

## BLOCKER 清单（修复票依据）

| # | 来源 | 位置 | 问题 | 修复方向 |
|---|---|---|---|---|

（BLOCKER = critical / high + 覆盖缺失/偏差 + 语义违规；medium / low 记入遗留，不阻塞。）

## 评审员意见与复审记录（按需）

| 轮 | candidate | 相对上轮增量（见 `review-handoff.json`） | 复审结论 | 残留 BLOCKER |
|---|---|---|---|---|
