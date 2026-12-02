## 术语与数据口径（GLOSSARY，dev 阶段）

项目级唯一术语文件：`./docs/GLOSSARY.md`（存在才读，不存在不阻塞）。

- 输出（票状态、impl-log、evidence、评审报告、对话）使用表内**标准术语**；引用指标须与 GLOSSARY 口径一致。
- 实现与评审中不回写 GLOSSARY（避免 worktree 分支漂移）；术语冲突或新词记入遗留/评审意见，由文档或复盘阶段统一处理。
- 架构文档 `docs/ARCHITECTURE.md` 可直接按需维护；依赖边界规则真源为 `docs/ARCH-CHECK.json`。
