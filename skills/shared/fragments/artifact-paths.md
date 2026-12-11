## Artifact 路径约定

统一文档根（`./docs/`）：

```text
./docs/
  GLOSSARY.md / PROJECT-INTENT.md / ARCHITECTURE.md / EXPERIENCE.md
  project-memos/project-memo-YYYY-MM-DD.md
  decisions/decision-card-YYYY-MM-DD.md
  features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/
    <feature-summary>-{feature-brief|prd|change-request|pd-review-report|retro}-YYYY-MM-DD.md
```

- `GLOSSARY.md`、`PROJECT-INTENT.md`、`EXPERIENCE.md`、`ARCHITECTURE.md` 原地更新不加日期后缀；阶段文档优先按 `upstream` 引用消费，命名清晰不用 `final-v2-latest`。
