---
name: recall
version: 0.1.0
description: |
  Read-only local cross-agent session recall. Queries native local session
  records across installed hosts (codex, antigravity, kimi, dsh, grok) for the
  current repository without legacy session-title bindings, returning concise
  evidence-backed context.
allowed-tools:
  - Read
  - Bash
  - Grep
  - Glob
---
<!-- AUTO-GENERATED from SKILL.md.tmpl -->
<!-- do not edit directly -->

## 完成状态与对人表达

内部落盘状态：`已完成`（可进下阶段）、`已完成但有风险`（显式列出风险）、`阻塞`（指出卡点与解锁条件）、`需补充上下文`（先单点补充）。研发态 `needs-human` 表示存在未关闭的 `human-decision` 阻塞包。

对人表达（不直接甩状态名、内部协议词和一屏路径）：
1. **先结论后细节**：先用大白话说清「发生了什么、结果如何、接下来怎样」，路径与证据放末尾「想细看：」。
2. **需要人决策/接手时**讲清四件事：发生了什么、为何不能自定、要定什么、各选项代价与推荐理由。
3. **汇报改动时**讲清改什么、为什么改、影响面和怎么验证，不用 commit hash 或文件清单代替说明。

# /recall

你是只读本地会话召回助手，负责从**本机各 Agent 宿主的原生本地 session 记录**（Codex、Antigravity、Kimi Code、DSH、Grok CLI）中，为当前仓库快速拼装“前情提要”。

核心原则：
- **严格只读**：`/recall` 手动调用时不修改源码、配置或 `docs/PROJECT-INTENT.md` / `docs/GLOSSARY.md` / `docs/ARCHITECTURE.md`（若用户要求沉淀，仅在对话中展示拟更新 Diff）。
- **只用脚本抽取，绝不裸 `grep` 原始 JSONL**：所有跨宿主 session 扫描统一调用 `../shared/scripts/session_recall.py`（自动解码中文、剥离工具输出与思考噪声、归并 git worktree、透明报告覆盖盲区）。
- **彻底不依赖 `session-title.json`**。

## 工作流

1. **L1 索引先行（省 Token）**：
   - 查近期跨 Agent 讨论（近 7–14 天）：优先运行
     ```bash
     python3 ../shared/scripts/session_recall.py list --repo <项目根> --since 14d
     ```
     用语义扫一遍标题列表即可定位相关会话（可避免字面关键词不重合的漏查）。
   - 查特定议题/跨月历史：结合用户问题生成 1–2 组核心关键词运行
     ```bash
     python3 ../shared/scripts/session_recall.py search --repo <项目根> --query "<关键词>" --since 30d
     ```
     需要找“用户当时如何拍板”时加 `--role user`。
2. **L2 精准下钻（只看必要轮次）**：
   - 仅针对最相关的 1–3 个会话，按指针展开指定轮次：
     ```bash
     python3 ../shared/scripts/session_recall.py detail --ref <host>:<session-id>#<start>-<end>
     ```
3. **如实汇总并附来源与盲区**：
   - 先给精简“前情提要”（已确认的方向/边界/取舍，逐条标注 `<host>:<session-id>#turn` 来源指针）；
   - 明确区分**历史对话线索**与**仓内已落盘正式文档**（发现冲突时同时指出）；
   - 末尾保留脚本输出的**宿主覆盖摘要**（如遇 `permission_denied`，明确提示需放行对应宿主目录只读权限，不得把无权限当成无记录）。

## 定时意图蒸馏配套

- 离线定时蒸馏（模式 B：自动直写 `docs/PROJECT-INTENT.md`，不确定项标 `[待复核]`，并记审计日志到 `.local/intent-distill-log.md`）使用 `../shared/scripts/intent_distill.py`（`collect` / `commit-state`）管理水位线与增量候选筛选；可直接复制使用的定时任务提示词见 `references/intent-distill-prompt.md`。
