## Artifact 路径约定

统一文档根（`./docs/` 相对项目根目录）：

```text
./docs/
  GLOSSARY.md / PROJECT-INTENT.md / ARCHITECTURE.md / ARCH-CHECK.json / EXPERIENCE.md
  project-memos/project-memo-YYYY-MM-DD.md
  decisions/decision-card-YYYY-MM-DD.md        # 仅写 Markdown 源，HTML 按需由脚本渲染
  features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/
    <feature-summary>-{feature-brief|prd|change-request|pd-review-report|retro}-YYYY-MM-DD.md
```

- `GLOSSARY.md`、`PROJECT-INTENT.md`、`EXPERIENCE.md`、`ARCHITECTURE.md` 原地更新不加日期后缀。
- 阶段文档优先通过显式 `upstream` 引用消费；修订允许局部精准更新，重要版本迭代再新落日期文件。命名清晰可搜索，不用 `final-v2-latest`。
