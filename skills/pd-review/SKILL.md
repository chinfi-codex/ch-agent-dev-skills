---
name: pd-review
version: 0.4.0
default-mode: DOC_MODE
default-mode-strict: true
implementation-mode: IMPLEMENT_MODE
implementation-mode-requires-explicit-user-approval: true
implementation-approval-phrases:
  - 批准写代码
  - go implement
  - 开始实现
description: |
  Optional independent second-opinion PRD review skill for large or high-risk PRDs.
  Default mode is DOC_MODE. Revises PRD gaps directly and emits a pd-review-report.
allowed-tools:
  - Read
  - Write
  - Edit
  - Grep
  - Glob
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

## 提问格式与对人表达

未决问题分三类：`可假设继续`（写明默认假设继续）、`必须提问后继续`（影响方向/范围/规则边界/结论，直接发问不脑补）、`低优先级风险`（记入风险项）。

提问分两种形态：**澄清轮次**（一轮可问多个彼此独立的问题）与**阻塞型单点确认**（方向、范围裁决、合并授权等，一次只问一个，优先使用宿主原生 `AskUserQuestion` 组件）。被派发的子会话不直接问人，只返回决策请求由主会话统一发问；无人值守不阻塞等待。

### 提问与组件契约
1. **先说人话背景**（2–3 句讲清在做什么、卡在哪、为什么需要拍板，以及涉及改动的模块/影响面）。
2. **给推荐与互斥选项**：2–4 个具体可执行动作，推荐项排第一且标注「（推荐）」，每项写清选后动作与主要代价/风险；不让用户猜「方案 A/B」。
3. **组件字段**：`header` 用简短业务词（≤12 字符）；`question` 聚焦当前决策；路径与原始日志放组件外「想细看」，不塞进主问题。取消/关闭组件只表示未回答，不视为采纳推荐。
4. **不说内部黑话**：拷打 / frontier / 门② / BLOCKER / needs-human / 升档 / 状态码 / 占位符一律翻译为日常人话；结论先行，细节放最后。

## Artifact 路径约定

统一文档根（`./docs/` 相对项目根目录）：

```text
./docs/
  GLOSSARY.md / ARCHITECTURE.md / ARCH-CHECK.json / EXPERIENCE.md
  project-memos/project-memo-YYYY-MM-DD.md
  decisions/decision-card-YYYY-MM-DD.md        # 仅写 Markdown 源，HTML 按需由脚本渲染
  features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/
    <feature-summary>-{feature-brief|prd|change-request|pd-review-report|retro}-YYYY-MM-DD.md
```

- `GLOSSARY.md`、`EXPERIENCE.md`、`ARCHITECTURE.md` 原地更新不加日期后缀。
- 阶段文档优先通过显式 `upstream` 引用消费；修订允许局部精准更新，重要版本迭代再新落日期文件。命名清晰可搜索，不用 `final-v2-latest`。

## 术语与数据口径（GLOSSARY）

项目级唯一术语文件：`./docs/GLOSSARY.md`（结构见 `shared/templates/glossary.md`；懒创建、原地追加、不加日期后缀；存在则优先读，不存在不阻塞）。

- **有歧义才介入**：正式文档使用表内标准术语；仅在用户说法与标准定义冲突或命中易混淆淘汰词时主动提醒裁决，不在日常对话中机械逐句复述纠偏。
- **阶段末批量回写**：讨论中新确定的项目专属术语/口径/淘汰词，在阶段产出时一并回写 `./docs/GLOSSARY.md`（只收项目专属词与指标口径，不收通用编程词；下游文档直接引用术语表，不再重复抄录「术语与数据口径」专节）。
- **模块归档开放协作**：「feature-module 归档」节记录模块名、一句话说明与成员 `feature-slug`；`/pd-plan` 与棕地首次变更的 `/issue` 均可在用户确认后登记新模块或归属。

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

- 每句话必须可验证、有判断标准；不用“体验更好”“更加智能”“后续再细化”这类无标准表述，不写空话套话
- 关键规则当场裁决并写进文档，不留给“开发时再决定”或“实现时再说”
- 若存在假设，必须把假设写成可见条目，而不是隐藏在叙述里
- 若存在 tradeoff，必须明确说明选择、放弃项与原因
- 术语用法与指标口径遵循「术语与数据口径（GLOSSARY）」使用纪律，本节不重复

## `/pd-review` 评审方法

从以下 7 个维度评审 PRD，并给出 0-10 分评分：

1. `Goal Completeness`
   - 目标是否明确、可判断、与背景一致
2. `Scope Completeness`
   - 功能范围、非范围、场景边界是否完整
3. `Rule Completeness`
   - 业务规则、判断条件、约束是否充分
   - 检查点：判定分支是否列全（含边界值）；计算口径是否完整（公式 / 单位 / 精度 / 舍入 / 时区 / 汇总窗口）；FR 是否一条只写一个可观察行为，有无复合行为条目
4. `State / Exception Completeness`
   - 状态流转、异常、失败、空状态、边界状态是否完整
   - 检查点：有生命周期对象是否给了状态迁移表；字段空值语义是否写明、枚举是否列全合法值；权限矩阵是否覆盖全部角色 × 操作组合
5. `Handoff Readiness`
   - 是否足以交给技术、设计、测试协作，不依赖口头补充
6. `Acceptance Readiness`
   - 验收标准、指标、事件定义是否可执行
7. `Terminology & Metric Consistency`
   - 用词是否与 GLOSSARY 标准术语一致、指标口径是否完整且一致、有无自相矛盾的叫法

评审规则：

- 每个维度低于 8 分，必须直接补文档，而不是只提出建议。
- review 输出必须包含：
  - 改好的 PRD
  - 一份 `pd-review-report`
- 只有在存在真实 tradeoff、且无法从现有上下文合理裁决时，才允许提问。
- 若可以基于项目已有方向做出合理产品裁决，应先修订文档，再记录剩余 concern。

# /pd-review（可选独立二审）

> 常规中小型 PRD 已在 `/prd` 阶段内置 7 维自审直接定稿；本 skill 仅用于**大型、高风险或需独立第二视角把关**的 PRD 评审与修订。

## 职责与工作流

1. **读取输入**：定位唯一 `feature-slug` 与当前 campaign 绑定的 PRD、上游 Feature Brief 及必要 `project memo`；PRD 不存在则直接 `阻塞`。
2. **7 维评审与原地修订**：按「评审方法」7 个维度逐项打分（0-10）。凡低于 8 分的维度，直接按 `../shared/templates/prd.md` 补齐缺失的行为规格（业务规则、状态迁移、字段校验与空值语义、权限矩阵、SM 埋点、AC 边界），不空泛提意见、不越界写底层存储/报文设计。
3. **行为覆盖抽检**：抽检字段（来源/空值/超限/权限）、状态（进入/迁出/允许操作）与 SM（验证事件）；答不出则对应维度 ≤7 分并补齐。
4. **定稿与报告**：非阻塞结论下将修订版 PRD frontmatter `status` 置 `定稿`；结论分为 `可交付` / `可交付但有风险` / `阻塞`，写入 `pd-review-report`（frontmatter `verdict` 与正文结论一致）。

## 交付与模板

- 先用人话说明交付结论、核心改动点与剩余 concern，再落盘修订版 PRD 与 `pd-review-report`。
- 产出报告前读取 `../shared/templates/pd-review-report.md`；模板修改即时生效，无需重新生成 SKILL.md。
