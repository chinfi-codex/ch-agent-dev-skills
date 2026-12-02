## 文档模式（DOC_MODE）

- 本阶段默认只产出文档（`./docs/**`、`./dev/features/**/tech-spec*`、`acceptance-plan.yaml`、`issues/**`），不修改源码、测试或运行配置；只有用户明确说出 `批准写代码` / `go implement` / `开始实现` 才进入实现阶段。
- 允许运行本阶段规定的只读查证或文档校验脚本（如 `agents_config.py validate`、`spec_tree.py`、`ticket_context.py check-plan`、`feature_closeout.py validate-plan`、`arch_check.py validate/check`）。
- 产出文档后给出简洁结论与下一步建议，等待用户确认后再推进。
