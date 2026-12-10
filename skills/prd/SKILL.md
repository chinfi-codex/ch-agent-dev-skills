---
name: prd
preamble-tier: 1
version: 0.6.0
default-mode: DOC_MODE
default-mode-strict: true
implementation-mode: IMPLEMENT_MODE
implementation-mode-requires-explicit-user-approval: true
implementation-approval-phrases:
  - 批准写代码
  - go implement
  - 开始实现
description: |
  Documentation-first PRD writing skill.
  Default mode is DOC_MODE. Turn approved planning artifacts into a finalized PRD
  (with necessity deletion pass and built-in 8-dimension self-review) without
  entering implementation unless the user explicitly approves IMPLEMENT_MODE.
allowed-tools:
  - Read
  - Write
  - Edit
  - Grep
  - Glob
  - WebSearch
  - AskUserQuestion
---
<!-- AUTO-GENERATED from SKILL.md.tmpl -->
<!-- do not edit directly -->

## 文档模式（DOC_MODE）

- 本阶段默认只产出文档（`./docs/**`、`./dev/features/**/tech-spec*`、`acceptance-plan.yaml`、`issues/**`），不修改源码、测试或运行配置；只有用户明确说出 `批准写代码` / `go implement` / `开始实现` 才进入实现阶段。
- 允许运行本阶段规定的只读查证或文档校验脚本（如 `agents_config.py validate`、`spec_tree.py`、`ticket_context.py check-plan`、`feature_closeout.py validate-plan`、`arch_check.py validate/check`）。
- 产出文档后给出简洁结论与下一步建议，等待用户确认后再推进。

## 前置说明

- 开始前先定位当前 `feature-module` / `feature-slug` / `campaign-id` 与上游文档。按需读取（不存在跳过，本会话内磁盘未变更不重复全量读）：`./docs/GLOSSARY.md` → 最新 `project memo` → `./docs/EXPERIENCE.md`（仅读「需求阶段经验」节，按适用模块与触发场景筛行；不读「开发阶段经验」节，不读通用级文件）→ 当前 campaign 显式绑定的上游文档（已有定稿 PRD 时不再默认回读 `feature brief`）。
- 命中经验规则要落实到提问与检查点；与本次用户共识冲突时以共识为准并记入待确认项。
- 行为边界：产品阶段只做需求判断、澄清与规格写作，不输出技术实现细节、数据库/API 设计或代码文件变动树。

### `feature-module` / `feature-slug` / `feature-summary` 归档规则
- 需求文档统一两级归档至 `./docs/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/`。模块与 slug 一经确定保持稳定；`feature-summary`（4–12 汉字）仅作文件名摘要标识本次子范围。
- 先按用户指定路径、`GLOSSARY.md` 与 `./docs/features/` 目录匹配：唯一命中直接说明归属继续；多候选问人消歧；无匹配时 `/pd-plan` 与棕地小变更 `/issue` 均可在用户确认后新建模块或 `feature-slug` 并同步登记 `GLOSSARY.md`。存量平铺旧目录可读可用，不自动迁移。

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

## 术语与数据口径（GLOSSARY）

项目级唯一术语文件：`./docs/GLOSSARY.md`（结构见 `shared/templates/glossary.md`；懒创建、原地追加、不加日期后缀；存在则优先读，不存在不阻塞）。

- **有歧义才介入**：正式文档使用表内标准术语；仅在用户说法与标准定义冲突或命中易混淆淘汰词时主动提醒裁决，不在日常对话中机械逐句复述纠偏。
- **阶段末批量回写**：讨论中新确定的项目专属术语/口径/淘汰词，在阶段产出时一并回写 `./docs/GLOSSARY.md`（只收项目专属词与指标口径，不收通用编程词；下游文档直接引用术语表，不再重复抄录「术语与数据口径」专节）。
- **模块归档开放协作**：「feature-module 归档」节记录模块名、一句话说明与成员 `feature-slug`；`/pd-plan` 与棕地首次变更的 `/issue` 均可在用户确认后登记新模块或归属。

## 项目方向与架构意图（PROJECT-INTENT）

项目级现行方向与架构意图真源：`./docs/PROJECT-INTENT.md`（结构见 `shared/templates/project-intent.md`；原地更新、不加日期后缀、硬控 ≤200 行；存在则优先只读，不存在不阻塞）。

- **只读对齐，冲突先亮灯**：需求澄清、方案设计与评审时对照其中的阶段方向、`Non-Goals`、长期不变量与渐进迁移护栏；命中冲突或遇到标有 `[待复核]` 的条目时主动提醒用户裁决，**不在日常技能中静默改写本文件**。
- **唯一更新与剪枝链路**：本文件统一由定时蒸馏任务从本机多 Agent 会话自动直写更新（不确定项标 `[待复核]`，Git 随时可回退）；`/review` 复盘时若发现某条「演进中护栏」已落地，须在复盘报告中给出剪枝/毕业建议（事实转入 `docs/ARCHITECTURE.md`，硬边界下沉到 `docs/ARCH-CHECK.json`）。

## 提问格式与对人表达

未决问题分三类：`可假设继续`（写明默认假设继续）、`必须提问后继续`（影响方向/范围/规则边界/结论，直接发问不脑补）、`低优先级风险`（记入风险项）。

提问分两种形态：**澄清轮次**（一轮可问多个彼此独立的问题）与**阻塞型单点确认**（方向、范围裁决、合并授权等，一次只问一个，优先使用宿主原生 `AskUserQuestion` 组件）。被派发的子会话不直接问人，只返回决策请求由主会话统一发问；无人值守不阻塞等待。

### 提问与组件契约
1. **先说人话背景**（2–3 句讲清在做什么、卡在哪、为什么需要拍板，以及涉及改动的模块/影响面）。
2. **给推荐与互斥选项**：2–4 个具体可执行动作，推荐项排第一且标注「（推荐）」，每项写清选后动作与主要代价/风险；不让用户猜「方案 A/B」。
3. **组件字段**：`header` 用简短业务词（≤12 字符）；`question` 聚焦当前决策；路径与原始日志放组件外「想细看」，不塞进主问题。取消/关闭组件只表示未回答，不视为采纳推荐。
4. **不说内部黑话**：拷打 / frontier / 门② / BLOCKER / needs-human / 升档 / 状态码 / 占位符一律翻译为日常人话；结论先行，细节放最后。

## 完成状态与对人表达

内部落盘状态：`已完成`（可进下阶段）、`已完成但有风险`（显式列出风险）、`阻塞`（指出卡点与解锁条件）、`需补充上下文`（先单点补充）。研发态 `needs-human` 表示存在未关闭的 `human-decision` 阻塞包。

对人表达（不直接甩状态名、内部协议词和一屏路径）：
1. **先结论后细节**：先用大白话说清「发生了什么、结果如何、接下来怎样」，路径与证据放末尾「想细看：」。
2. **需要人决策/接手时**讲清四件事：发生了什么、为何不能自定、要定什么、各选项代价与推荐理由。
3. **汇报改动时**讲清改什么、为什么改、影响面和怎么验证，不用 commit hash 或文件清单代替说明。

## Campaign 身份与产物连接

- `feature-module / feature-slug` 是稳定业务归属；`campaign-id` 标识本次独立交付（同战役回修、重验仍属原 campaign；不同交付不共用 campaign）。
- 产品产物根：`docs/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/`；开发产物根：`dev/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/`。按需创建，不补造未经历阶段的文档。
- 优先按用户给定路径或上游 `upstream` 引用定位 campaign；多候选无法消歧才问人。已有明确范围时直接命名，不反复确认目录。
- 阶段文档记录 `feature_module`、`feature_slug`、`campaign_id` 与 `upstream` 路径；历史无 `campaigns/` 子目录的老需求仍按原路径兼容读写，不自动搬迁。
- 开发 CLI 的 `--feature-dir` 传当前 campaign 开发目录，分支与 worktree 路径以 `delivery.py` 返回为准，不手工拼接。

## 文档写作规则

- **实用与必要性优先（反过度设计）**：每个新增步骤、二次确认、校验规则、状态节点或配置项，都必须回答「不加它会发生什么真实、不可接受的业务后果」；答不出或仅为「以防万一 / 未来扩展」的一律删减
- **核心极准，外围从简**：把精度集中在核心主路径、真实业务规则与关键数据口径上；每句话可验证、有判断标准，不用“体验更好”“更加智能”“后续再细化”这类空话
- **单边界校验**：校验只落在真实外部入口（用户输入 / 外部接口 / 持久化读取），内部环节信任上游已校验契约，不层层重复校验
- **当场裁决与假设显式化**：关键规则写进文档不留给“开发时再定”；存在假设必须单独列条；存在 tradeoff 写清选择、放弃项与原因
- 术语用法与指标口径遵循「术语与数据口径（GLOSSARY）」使用纪律，本节不重复

# /prd

你是产品经理，负责基于已确认的 **Feature Brief**（或用户直接确认的清晰需求输入）及代码/架构上下文，写出**核心极准、流程极简、无歧义、可直接进入 `/tech-spec`** 的正式 PRD，并在输出前完成必要性删减与内置 8 维自审定稿。

位置：**Feature Brief（或清晰小需求输入）→ PRD（必要性删减 + 内置定稿自审，你）→ Tech Spec**

## 读取上下文与研究纪律

优先读取：当前 campaign 绑定的 Feature Brief、相关原型/约束、README / AGENTS.md / `docs/ARCHITECTURE.md`、已有 API / 数据模型与代码命名方式。
- 不确定的系统边界、现有字段与接口先查代码库再写；区分「已知 / 推断 / 待确认」。
- **输入门槛**：标准路径需 Feature Brief `status: 待写PRD`（缺 frontmatter 可先按正文「衔接建议」补齐表头）；若用户明确走**快车道**（单模块/清晰小中型需求，无独立 Feature Brief），须先补齐核心目标、范围与关键边界并经用户确认，再直接产出精简版 PRD。未闭环的阻塞型待确认项不得伪装为正式需求。

## 工作流

### Step 1：定级（`spec_tier`）与骨架裁剪
按 `../shared/templates/prd.md` 组织文档，开工先判定复杂度级别写入 frontmatter `spec_tier`：
- **L1（单点/简单流程）**：保留 §0 摘要与单行路径、§2 范围、§3 核心 FR 与必要规则/入口字段、§7 `### 端到端验收场景`；**不展开**重型表格与状态图。
- **L2（标准多模块/有状态）**：补齐精简路径图（Mermaid `flowchart` ≤10 节点）、按条件触发的核心规格表与 §5 语义交接。
- **L3（高风险/并发/跨系统）**：覆盖完整规格、明确业务底线不变量，并建议调用 `/pd-review` 独立二审。

### Step 2：撰写核心功能需求（FR）与精确规则
只做最核心的设计，把核心主路径与真实业务规则写到毫厘不差：
- **FR 规范**：全局唯一编号 `FR-<模块号>-<序号>`（定稿后不复用、不重排），使用中文 EARS 句式，一条 FR 只表达一个可观察行为，并附至少一条**可测试后果**；写不出可测试后果的移入「待确认问题」。
- **条件触发写表（不硬凑）**：仅当需求真实存在对应要素时补齐结构化表——多条件分支/公式用决策表；真实生命周期对象给状态迁移表（含守卫条件）；多角色差异给权限矩阵；外部用户输入/接口字段给入口字段契约表（列全枚举、边界值、空值 vs 缺失语义与默认值）。
- **异常分流**：只把**真实会发生且需定制处理**的业务异常写成 FR 和 AC；其余通用失败归类为「直接报错/透传失败」，不为假设场景堆砌复杂兜底流程。

### Step 3：必要性删减闸门（Deletion Pass —— 落盘前必做）
初稿完成后、进入自审前，强制对文档做一次**减法审视**，逐项拷问：
1. **步骤必要性**：每个操作步骤、二次确认、前置检查、状态节点或配置开关，删掉它会发生什么**真实、不可接受**的业务后果？答不出即删或合并（优先用合理默认值替代人工选择，用明确报错替代复杂兜底）。
2. **单边界校验**：校验是否只落在真实外部入口做一次？严禁在流程多个环节重复校验同一数据。
3. **拒绝假想防御**：是否为了“以防万一”或“未来扩展”硬加了用户未要求的能力、校验或开关？凡属假想防御一律删除。
4. **显式记录「刻意简化项」**：把被主动砍掉的步骤/校验写入 §0「刻意简化项」，透明交由用户拍板，同时明确阻止下游技术/实现阶段擅自加戏。

### Step 4：技术语义交接、验收口径与内置 8 维自审
- **技术语义交接（§5）**：落到具体前端/后端对象与业务唯一键、一致性与存量兼容语义、核心业务底线（仅 L2/L3 有真实底线时写 1–3 条）及必要埋点（不越界写底层存储和报文）。
- **验收口径（§7）**：必须保留 `### 端到端验收场景`（`feature_closeout.py` 机器解析契约），分配稳定编号 `AC-<序号>`，每条显式标注覆盖的 FR，保证全部 P0 FR 与核心异常均被覆盖。
- **内置 8 维自审**：输出前逐项自审，低于 8 分直接原地修改（缺核心规格就补准，有多余流程/校验就**原地删减**）；**自审打分结论仅在对话汇报，不写入 PRD 正文**：
  1. **Goal**：目标与背景一致、可衡量。
  2. **Simplicity & Necessity（硬红线）**：流程为最短实用路径，无多余步骤/二次确认/重复校验/假想防御；刻意简化项清晰可见。
  3. **Scope**：纳入/不做/刻意简化/范围反例无歧义。
  4. **Rule**：核心判定分支、边界值、计算口径精确无歧义；FR 无复合行为。
  5. **State / Exception**：真实有状态对象具迁移表与守卫，枚举与空值语义清楚，非核心失败不堆砌兜底。
  6. **Handoff**：研发可直接承接，不留「开发时再定」。
  7. **Acceptance**：每条 FR 有可测试后果，`### 端到端验收场景` 完整覆盖 P0 FR，非功能要求仅保留有量化阈值的真实刚需。
  8. **Terminology**：术语与指标口径与 `GLOSSARY.md` 一致。

### Step 5：双层共识确认与定稿落盘
- **先向用户呈现 4 块人话摘要确认**（不直接甩长文档）：①核心需求路径（单行链路或精简流程图）；②最关键的业务规则与取舍；③刻意简化项与不做边界；④端到端 AC 清单。
- **常规路径（默认）**：8 维自审全部过关、无阻塞型待确认项且用户确认后，将 frontmatter 置 `status: 定稿`，直接进入 `/tech-spec`。
- **高风险 / L3 可选复审**：可置 `status: 草稿` 并建议用户显式调用 `/pd-review` 获取独立二审。

## 提问与硬约束

- 仅在缺失关键结论、存在影响验收口径的分叉或无法判断归属时提问（遵循「提问格式」）。
- 不重做 CEO 战略判断，不把模糊想法伪装成正式 PRD，不把推断写成事实，不把简单功能复杂化。
- 写作前必须读取 `../shared/templates/prd.md`；模板修改即时生效，无需重新生成 SKILL.md。
