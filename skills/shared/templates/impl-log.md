# Impl Log：<issue-id> <title>

> 精简施工备忘：只记录关键决策、放弃路径、假设、测试/红线说明、自修复轮次与遗留（≤ `artifact-budget.impl-log-max-lines` 行）。
> 无需手抄完整需求覆盖矩阵；完整反向需求覆盖核对由独立 `/ai-review` 在 feature 候选级完成。

| 项 | 内容 |
|---|---|
| feature-slug / issue | `<feature-slug>` / `<issue-id>` |
| 分支 / worktree | `feat/<module>/<feature>/<campaign>-<issue-id>` / `.worktrees/...` |
| ticket context | `impl/<issue-id>/ticket-context.json` |
| 状态 | `in-progress` / `mr-submitted` / `needs-human` |

## 做了什么 & 关键取舍
- 按提交列 `<commit> <一句话>`；简述放弃的方案与未覆盖假设（供 feature 评审核对）。

## 测试改动与红线说明（无则写「无」）
- **既有测试改动与退役去向**：纯追加（`append-only`）免写映射；契约演进修改旧断言简述对应 DoD / spec 理由；按 `spec §3.1` 声明 `[删除]`/`[临时]` 删除的测试须注明现役共享覆盖已转移至何处（严禁未声明删除或弱化既有测试）。
- **deny / 范围 / 生成物**：`repo-level: C` 若有 ≤2 个邻近告警文件或 `generated-refresh` 刷新，在此简述依据。

## 自修复轮次与遗留
| 轮 | 触发原因 | 处理与结果 |
|---|---|---|

- **遗留**（Medium / Low 建议或待确认事项）：
