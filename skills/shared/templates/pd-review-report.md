# PD Review Report 输出模板

> 写作成本：保留本模板全部必需内容；事实用稳定 ID 与来源引用承接，不复述上游整段正文。完整行为、边界与断言不得省略。修订只编辑变化处，独立判断不可复用他人结论。

> 本文件是 `/pd-review` 评审报告的输出格式模板，由 agent 在产出报告前读取。
> 修改本文件即时生效，无需重新生成 SKILL.md。
> 产出时必须严格遵循章节结构，不自行增删一级章节。

```yaml
---
doc_type: pd-review-report
feature_module: <feature-module>
feature_slug: <feature-slug>
campaign_id: <campaign-id>
feature_summary: <feature-summary>
version: YYYY-MM-DD
verdict: 可交付     # 可交付 | 可交付但有风险 | 阻塞 —— 必须与正文「交付结论」一致；/tech-spec 的开工门禁字段
upstream:
  prd: <PRD 文件名>
  feature-brief: <feature brief 文件名>
---
```

# PD Review Report

## 交付结论
- 可交付 / 可交付但有风险 / 阻塞

## 完成状态
- 已完成 / 已完成但有风险 / 阻塞 / 需补充上下文

## 评审对象
- **feature-slug**：
- **PRD 文件**：
- **上游 feature brief**：

## 维度评分（0-10）

| 维度 | 评分 | 主要问题 | 已补 / 已删动作 |
| --- | --- | --- | --- |
| Goal Completeness | | | |
| Simplicity & Necessity | | | |
| Scope Completeness | | | |
| Rule Completeness | | | |
| State / Exception Completeness | | | |
| Handoff Readiness | | | |
| Acceptance Readiness | | | |
| Terminology & Metric Consistency | | | |

## 修订摘要
- 本次直接补进 PRD 的修改点清单（逐条列出，对应维度）：

## 剩余 concern
- 修订后仍未闭合的风险、依赖或待确认项：

## 术语与口径检查
- 与 GLOSSARY 不一致的用词及处理：
- 口径缺失或不一致的指标及处理：
