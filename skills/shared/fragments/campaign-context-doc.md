## Campaign 身份与产物连接

- `feature-module / feature-slug` 是稳定业务归属；`campaign-id` 标识本次独立交付（不同交付不共用 campaign）。
- 产品产物根：`docs/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/`，按需创建，不补造未经历阶段的文档；历史无 `campaigns/` 子目录的老需求兼容读写，不自动搬迁。
- 优先按用户路径或上游 `upstream` 引用定位 campaign（多候选无法消歧再问人），文档记录 `feature_module`、`feature_slug`、`campaign_id` 与 `upstream`。
