# Feature Brief 输出模板

> 本文件是 `/pd-plan` 的输出格式模板，修改即时生效。
> 仅填写本需求实际涉及的章节；不适用的小节可省略或一行写明「不适用」，无需填空壳。

```yaml
---
doc_type: feature-brief
feature_module: <feature-module>
feature_slug: <feature-slug>
campaign_id: <campaign-id>
feature_summary: <feature-summary>
version: YYYY-MM-DD
mode: MVP            # MVP | STABILITY | DECOMPOSE | COMPLETE
status: 待写PRD      # 待写PRD | 待验证 | 不进入 —— /prd 标准路径以 status = 待写PRD 为开工门禁
---
```

# Feature Brief：<需求名称>

## 1. 需求概述与意义
- **一句话描述 / 目标用户 / 项目阶段**：
- **真正要解决的问题 & 为什么现在值得做**：
- **不做代价 & 预期结果**：
- **成立性结论**：是 / 否 / 部分成立（依据区分 `[已知]` / `[推断]` / `[待确认]`）

## 2. 范围定义
- **本次纳入范围**：
- **本次明确不纳入**：

## 3. 模块拆解与主流程
（仅 DECOMPOSE 或复杂多模块流程时在此附 Mermaid `flowchart`，节点 ≤12、边 ≤20，未确认项用虚线标注。）
- **模块拆解**：各模块作用、核心能力与上下游关系
- **主流程 / 关键异常边界**：输入输出、关键规则、状态流转、权限差异、依赖与降级策略（按需填写）

## 4. 可行性、风险与衔接建议
- **可行性与主要风险**：
- **剩余假设 / 待确认项**：
- **新增术语或指标口径**（须同步 GLOSSARY，无则省略）：
- **衔接建议**：进入 `/prd` / 先做 `/prototype` 或 MVP 验证 / 拆解顺序
