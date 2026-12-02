## ARCH-CHECK 架构依赖边界

- `docs/ARCH-CHECK.json` 定义模块分层、路径组、禁止依赖、禁止循环与禁止调用规则；`docs/ARCHITECTURE.md` 可直接按简洁 Markdown 维护（不再由 11 节 JSON 强绑定反向渲染，不因文档格式漂移阻断收口）。代码风格与重复度交由仓库原生 Linter（ruff / eslint 等）。
- **票级不设架构门**：依赖边界检查在 feature candidate 的 `freeze / check` 强制执行，本地 `pre-push` hook 提前预警。
- 变更依赖规则（新增/放宽/删除）须写入 `tech-spec` 并在独立评审重点核查。

常用命令：
```bash
python3 ../shared/scripts/arch_check.py check    --repo <项目根> --head HEAD --rules docs/ARCH-CHECK.json
python3 ../shared/scripts/arch_check.py validate --repo <项目根> --worktree --rules docs/ARCH-CHECK.json
```
