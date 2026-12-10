# 本机多 Agent Session Recall、定时意图蒸馏与模块生命周期门禁设计方案

> 日期：2026-12-09。状态：已确认，按三阶段实施。
> 适用范围：`ch-agent-dev-skills` 套件及接入本套件的长期演进开发仓。
> 关系说明：本方案收口并取代早期草稿 [session-recall-design.md](session-recall-design.md) 中依赖 `session-title.json` 绑定的部分；明确弃用 `session-title` 绑定体系；**意图沉淀收口为“仅定时任务离线蒸馏出待审提案”单一路径**，不侵入日常对话与各需求技能的写盘流程。

---

## 1. 背景与设计目标

长期演进的开发仓在多 Agent 协作下面临三个高频断点：

1. **跨 Agent / 跨会话失忆**：用户在 Codex、Antigravity、Kimi Code、DSH、Grok CLI 等本机宿主间切换，先前拍板的开发方向与架构取舍分散在各宿主本地 session 里。
2. **方向与架构意图无统一载体**：`docs/ARCHITECTURE.md` 只记录现状事实（As-Is），`docs/EXPERIENCE.md` 只在交付后沉淀踩坑规则，缺少一份精简的**现行方向与架构意图真源（To-Be）**。
3. **模块删减与废弃治理缺少物理防线**：仅靠口头嘱咐“不要再改旧模块”，Agent 仍会向冻结/废弃目录加代码，甚至看到历史文档后把已删除模块“重新发明”出来。

### 核心设计原则

- **零额外基础设施**：纯 Python 3.8+ 标准库 + 仓库内纯文本真源（Markdown / JSON），不引入向量库、知识图谱或常驻后台服务。
- **不新建 `.agent/` 目录树**：全部复用本仓既有的 `./docs/`（项目真源）与 `./dev/`（开发过程产物）约定；定时任务水位线与待审提案放在 `.local/`。
- **唯一沉淀路径（极简无打扰）**：**只通过定时蒸馏任务**定期调用 `session_recall.py` 跨本机 5 宿主提取高信号拍板，输出待审提案（`.local/intent-proposals/proposal-YYYY-MM-DD.md`），经用户确认后再更新 `docs/PROJECT-INTENT.md`。日常讨论型技能仅做**只读对齐消费**，不增加交互回写负担。
- **彻底解耦 `session-title`**：Recall 不读取、不依赖任何旧 `session-title.json` 绑定状态。

### 四层记忆与真源分工

```mermaid
flowchart TB
    R["对话线索层（只读动态召回）<br/>本机 5 宿主原生 Session 记录<br/>session_recall.py / /recall"]
    P["定时蒸馏提案层（本地待审）<br/>.local/intent-distill-state.json<br/>.local/intent-proposals/proposal-YYYY-MM-DD.md"]
    I["方向与架构意图层（To-Be，≤200行）<br/>docs/PROJECT-INTENT.md<br/>阶段方向 / Non-Goals / 演进护栏 / ADR-lite"]
    A["现状事实与硬门禁层（As-Is）<br/>docs/ARCHITECTURE.md + docs/ARCH-CHECK.json<br/>docs/GLOSSARY.md（含模块生死与墓碑）"]
    E["单战役契约与踩坑规则层<br/>docs/features/.../campaigns/...<br/>docs/EXPERIENCE.md"]

    R -- "定时任务离线蒸馏" --> P
    P -. "人类确认后合并" .-> I
    I -- "前置只读对齐 / 冲突提醒" --> E
    I -- "代码落地后毕业（Pruning）" --> A
    A -- "arch_check.py 确定性拦截" --> E
```

---

## 2. 支柱一：本机多 Agent Session Recall

### 2.1 召回边界与首批支持宿主

- **唯一数据范围**：仅只读扫描**本机各 Agent 宿主内的本地 session / transcript 记录**；不接外部平台（飞书、GitHub/GitLab、Sentry、监控等）。
- **首批 5 个目标宿主**（按目录存在性自动探测，未安装直接跳过；适配器可插件化扩展）：
  1. **Codex**：`~/.codex`
  2. **Antigravity**：`~/.gemini/antigravity`
  3. **Kimi Code**：`~/.kimi-code`
  4. **DeepSeek Harness（DSH）**：`${DSH_HOME:-~/.dsh}`
  5. **Grok CLI**：`~/.grok`

> **实证前置约束**：实现前必须在本机对上述 5 个宿主目录做只读探测，按真实存在的目录结构与文件格式编写适配器并沉淀匿名化单测 fixture；未安装、无权限或格式不识别的宿主显式上报状态，严禁静默吞错或猜测字段。

### 2.2 仓库归属判定与 Worktree 归一

1. 对 `--repo <path>` 执行 `git worktree list --porcelain`（非 Git 目录则退化为单个规范化绝对路径），得到 `{canonical_main_root, worktree_1, ...}`。
2. 两级归属匹配（每条命中显式标记 `match_level`）：
   - **`exact_cwd`（高置信）**：session 元数据中的 `cwd` / `workspace` 位于上述任一路径之下（含子目录）。
   - **`path_mention`（弱匹配，仅无 `cwd` 元数据的宿主启用）**：会话文本明确出现主仓路径或唯一仓库目录名，输出时显式标 `(weak-match)`。
3. 默认只返回归属当前 `--repo` 的会话；显式传 `--all-repos` 时才跨仓检索。

### 2.3 去噪与清洗管道（确定性、零 LLM 成本）

- **仅保留人机可见对话**：提取 `user` 原始消息与 `assistant` 面向用户的最终文本回复。
- **强制剥离噪声**：剔除 `tool_use`、`tool_result`、`thinking` / `reasoning`、`<system-reminder>` 等宿主注入标签与二进制/base64 载荷。
- **长代码块折叠**：超过 10 行的围栏代码块在 L1 索引与检索摘录中折叠为 `[code: N lines]`（L2 `detail` 可按 `--raw-code` 展开）。
- **标题提取**：直接取首条有效 `user` 消息的前 60 字符，不依赖外部标题表。

### 2.4 CLI 契约（两级渐进式披露）

新增纯 Python CLI：`skills/shared/scripts/session_recall.py`，配套只读技能 `skills/recall/SKILL.md.tmpl`。

```bash
# L1：按时间窗列出本仓在各本机 Agent 的近期会话（默认控在 ≤1000 tokens）
python3 skills/shared/scripts/session_recall.py list \
  --repo . [--since 7d|YYYY-MM-DD|ISO8601] [--hosts codex,antigravity,...] [--limit 20] [--json]

# L1：按关键词跨本机 Agent 检索命中片段（多词 AND、支持按角色过滤）
python3 skills/shared/scripts/session_recall.py search \
  --repo . --query "架构意图 废弃" [--since 30d] [--role user|assistant|all] [--hosts ...] [--json]

# L2：按指针精准下钻指定会话的指定轮次（已去噪纯对话）
python3 skills/shared/scripts/session_recall.py detail \
  --ref <host>:<session-id> [--turns 1-6] [--max-chars 4000] [--raw-code] [--json]
```

- L1 输出末尾固定打印**扫描覆盖摘要**：`覆盖：codex(4), antigravity(6) | 跳过：kimi(not_installed), grok(permission_denied)`。
- 沙箱权限红线：遇到 `PermissionError` 必须显式标为 `permission_denied`，绝不静默返回空结果。

---

## 3. 支柱二：定时意图蒸馏与 `docs/PROJECT-INTENT.md`

### 3.1 载体定位与体量红线

项目根唯一现行态意图文档：`./docs/PROJECT-INTENT.md`（模板位于 `skills/shared/templates/project-intent.md`）。

- 原地更新、不加日期后缀、硬控 **≤ 200 行（~1.5k tokens）**；
- 仅包含四块高密度内容：
  1. **当前阶段方向与优先级标尺（Now / Next）**
  2. **明确不做与延后边界（Non-Goals，`DIR-xx`）**
  3. **长期设计不变量（Invariants）与进行中的渐进迁移护栏（`ARCH-xx`）**
  4. **关键方向与架构取舍台账（ADR-lite，`DEC-xx`）**

### 3.2 唯一沉淀链路：定时离线蒸馏 → 待审提案 → 人确认合并

- **不嵌入日常技能回写、不做对话内实时提示、不做宿主退场 Hook 嗅探**，避免打断开发心流。
- 唯一更新入口为定时蒸馏任务（例如通过 `/schedule` 每日下班或每周运行）：
  1. 读取 `.local/intent-distill-state.json` 水位线，调用 `session_recall.py list --repo . --since <last_run_at>`；无新会话直接退出（0 Token 消耗）；
  2. 对新增高信号会话调用 `session_recall.py detail` 下钻，对比现行 `docs/PROJECT-INTENT.md` / `docs/GLOSSARY.md` / `docs/ARCHITECTURE.md`；
  3. **只写提案、绝不静默改写正式文档**：将 `+ 新增 / ~ 修订 / × 替代或剪枝` 建议及 `<host>:<session-id>#turn` 证据溯源写入 `.local/intent-proposals/proposal-YYYY-MM-DD.md`；
  4. 用户审阅确认后，再将提案内容合并到 `docs/PROJECT-INTENT.md`。

### 3.3 只读消费对齐与剪枝闭环

新增精简共享片段 `skills/shared/fragments/project-intent.md`（`PROJECT_INTENT` 占位符，约 8 行），仅声明**只读对齐与剪枝**：

- **前置只读对齐**（注入 `ceo-office`、`pd-plan`、`prd`、`issue`、`tech-spec`、`ai-review`）：`docs/PROJECT-INTENT.md` 存在即优先读；若当前需求或实现命中 `Non-Goals`、长期不变量或渐进迁移护栏，主动提醒用户裁决，**不在这些技能中直接改写该文件**。
- **交付后剪枝提示**（注入 `review` Step 3）：检查是否有已完成迁移的 `演进中` 护栏可毕业移出（事实转入 `ARCHITECTURE.md`，硬边界下沉到 `ARCH-CHECK.json`），把剪枝建议写入复盘报告。

---

## 4. 支柱三：模块生命周期治理与物理门禁

### 4.1 统一 4 态生命周期模型

| 状态 | 含义 | 门禁 / 提示动作 |
| --- | --- | --- |
| `active`（默认） | 正常演进 | 放行 |
| `frozen` | 冻结期（仅允许修严重 Bug） | 跨组外部新依赖或 `--base` 增量新增文件报 `error`；修改既有文件报 `warn` 提示确认 |
| `deprecated` | 已废弃、有替代实现 | 非白名单外部模块 import 报 `error`，输出 `replaced_by` 与 `tombstone_reason` |
| `removed` | 已物理删除（墓碑态） | 路径下存在任何源码文件即报 `error`（防历史文档诱导 Agent“重新发明”） |

### 4.2 业务域层：`docs/GLOSSARY.md` 扩展

在 [skills/shared/templates/glossary.md](file:///Users/chenhuizhang/Desktop/ch-agent-dev-skills/skills/shared/templates/glossary.md) 的「`feature-module` 归档」表中增加可选 `状态` 与 `替代去向 / 墓碑说明` 列（缺省视为 `active`，完全向后兼容）。

### 4.3 代码门禁层：`ARCH-CHECK.json` 与 `arch_check.py` 扩展

在 [arch-check.schema.json](file:///Users/chenhuizhang/Desktop/ch-agent-dev-skills/skills/shared/references/arch-check.schema.json) 的 `group` 定义增加 4 个可选字段（省略默认 `lifecycle: "active"`）：
- `lifecycle`：`active | frozen | deprecated | removed`
- `replaced_by`：替代组 ID 或模块说明
- `allow_importers`：过渡期允许继续依赖的组 ID 白名单
- `tombstone_reason`：废弃/删除原因说明

校验不变量与执行规则：
- `validate`：`deprecated` 须提供 `replaced_by` 或 `tombstone_reason`；`removed` 须提供 `tombstone_reason`。
- `check`：检查 `deprecated` 跨组 import、`frozen` 跨组 import 与 `--base <rev>` 增量新增文件、`removed` 路径文件复活（语言无关）。
- `render`：在 `docs/ARCHITECTURE.md` 附录 A「组与路径」表中同步渲染生命周期、替代去向与墓碑说明。

---

## 5. 三阶段实施计划

1. **Phase 1**：本机 5 宿主只读探测 + `skills/shared/scripts/session_recall.py` + `test_session_recall.py` + `skills/recall/SKILL.md.tmpl` + `sync.sh` / `sync.ps1` 更新。
2. **Phase 2**：`skills/shared/templates/project-intent.md` + `skills/shared/fragments/project-intent.md`（只读对齐与剪枝）+ `artifact-paths.md` + `gen-skill-docs.ts` 注册 + 注入相关技能模板并重建 `SKILL.md` + `test_skill_injections.py` 更新。
3. **Phase 3**：`skills/shared/templates/glossary.md` 生命周期列 + `arch-check.schema.json` / `arch-check.md` / `arch_check.py` 生命周期校验与门禁 + `test_arch_check.py` 扩充。
