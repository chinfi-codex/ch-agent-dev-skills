## 前置说明

- 开始前先定位当前 `feature-module` / `feature-slug` / `campaign-id` 与上游文档。按需读取（不存在跳过，本会话内磁盘未变更不重复全量读）：`./docs/GLOSSARY.md` → 最新 `project memo` → `./docs/EXPERIENCE.md`（仅读「需求阶段经验」节，按适用模块与触发场景筛行；不读「开发阶段经验」节，不读通用级文件）→ 当前 campaign 显式绑定的上游文档（已有定稿 PRD 时不再默认回读 `feature brief`）。
- 命中经验规则要落实到提问与检查点；与本次用户共识冲突时以共识为准并记入待确认项。
- 行为边界：产品阶段只做需求判断、澄清与规格写作，不输出技术实现细节、数据库/API 设计或代码文件变动树。

### `feature-module` / `feature-slug` / `feature-summary` 归档规则
- 需求文档统一两级归档至 `./docs/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/`。模块与 slug 一经确定保持稳定；`feature-summary`（4–12 汉字）仅作文件名摘要标识本次子范围。
- 先按用户指定路径、`GLOSSARY.md` 与 `./docs/features/` 目录匹配：唯一命中直接说明归属继续；多候选问人消歧；无匹配时 `/pd-plan` 与棕地小变更 `/issue` 均可在用户确认后新建模块或 `feature-slug` 并同步登记 `GLOSSARY.md`。存量平铺旧目录可读可用，不自动迁移。
