# 项目方向与架构意图（ch-agent-dev-skills）

> 现行态真源，原地更新，限 ≤200 行；只记录跨需求生效的共识，历史演进看 Git。
> 最近更新：2026-12-10

## 1. 当前阶段方向与优先级标尺

- **当前主线（Now）**：围绕长期演进开发仓，打通「本机多 Agent Session Recall + 定时蒸馏意图沉淀 + 确定性架构/模块生命周期门禁」的轻量闭环。
- **下一演进（Next）**：保持多宿主分发与验证稳定性，持续收口遗留高耦合机制。
- **取舍标尺（优先级顺序）**：零外部依赖与确定性门禁 > 多宿主兼容与低维护成本 > 扩展外围集成。

## 2. 明确不做与延后边界（Non-Goals）

| ID | 明确不做 / 延后项 | 原因与重开条件 |
| --- | --- | --- |
| DIR-01 | 不引入向量数据库、知识图谱或常驻后台守护进程 | 保持多宿主纯文本真源与 Python stdlib 零依赖；除非纯文本扫描出现实测性能瓶颈 |
| DIR-02 | Recall 不接入外部平台（飞书/Slack/Sentry/监控） | 权限杂、跨仓配置重；只召回本机各 Agent 原生 session 记录 |
| DIR-03 | 不在日常讨论型技能中嵌入实时意图回写或退场 Hook 嗅探 | 避免打断开发心流；统一由定时蒸馏任务自动直写更新 `docs/PROJECT-INTENT.md`（不确定项标 `[待复核]`） |

## 3. 架构演进意图（To-Be）与设计不变量（Invariants）

### 3.1 长期不变量（不可违背）

| ID | 不变量 / 禁止反模式 | 适用范围 | 检查落点 |
| --- | --- | --- | --- |
| ARCH-01 | 现状事实（`ARCHITECTURE.md`）、演进意图（`PROJECT-INTENT.md`）与对话线索（`session_recall`）严格分层，禁止混写 | 全局 | `/tech-spec`, `/ai-review` |
| ARCH-02 | 不新建 `.agent/` 目录树，项目真源统一归 `./docs/`，研发态过程物归 `./dev/`，本地定时状态与待审提案归 `.local/` | 全局 | `/tech-spec`, `/ai-review` |
| ARCH-03 | 跨宿主读取遇未安装或沙箱无权限必须显式上报（`not_installed` / `permission_denied`），禁止静默返回空结果 | `session_recall.py` | `test_session_recall.py` |

### 3.2 进行中的演进与渐进迁移护栏（落地后在 /review 建议剪枝）

（当前无进行中的临时迁移护栏；原 `session-title` 清理已完成并转入 `docs/ARCH-CHECK.json` 的 `removed` 墓碑门禁。）

## 4. 关键方向与架构取舍台账（ADR-lite）

| ID | 议题 | 最终选型 | 放弃选项与原因 | 状态(生效\|已替代) |
| --- | --- | --- | --- | --- |
| DEC-01 | Recall 召回范围 | 仅本机 5 宿主（Codex / Antigravity / Kimi / DSH / Grok）本地 session | 放弃外部平台聚合（接入重、权限杂） | 生效 |
| DEC-02 | 意图沉淀方式 | 仅定时任务离线蒸馏全自动直写 `docs/PROJECT-INTENT.md`（不确定项标 `[待复核]`，审计日志落 `.local/intent-distill-log.md`） | 放弃日常技能实时回写、退场 Hook 与每次手工审提案合并（零日常摩擦，Git 兜底可回退） | 生效 |
| DEC-03 | 原始 Session 检索方式 | 专用 Python 脚本清洗抽取（`session_recall.py`）+ 模型语义筛选 | 放弃直接对原始 JSONL `grep`（防单行爆炸、Unicode 转义漏查、工具日志淹没） | 生效 |
