---
name: issue-split
version: 0.8.0
default-mode: DOC_MODE
default-mode-strict: true
implementation-mode: IMPLEMENT_MODE
implementation-mode-requires-explicit-user-approval: true
implementation-approval-phrases:
  - 批准写代码
  - go implement
  - 开始实现
description: |
  Documentation-first ticket splitting skill. Turns a confirmed tech spec
  into tracer-bullet tickets with blocking edges, executable DoD commands,
  declared-scope and granularity guidelines, gets gate-2 human confirmation,
  publishes — then the main session auto-dispatches each ticket as a fresh
  host-agent conversation and supervises until merge with no further human gates.
  Every ticket uses DoD + fast verification; feature / main CI full is the
  suite-level safety net. Default mode is DOC_MODE.
allowed-tools:
  - Read
  - Write
  - Edit
  - Grep
  - Glob
  - Bash
  - AskUserQuestion
  - Task
---
<!-- AUTO-GENERATED from SKILL.md.tmpl -->
<!-- do not edit directly -->

## 文档模式（DOC_MODE）

- 本阶段默认只产出文档（`./docs/**`、`./dev/features/**/tech-spec*`、`acceptance-plan.yaml`、`issues/**`），不修改源码、测试或运行配置；只有用户明确说出 `批准写代码` / `go implement` / `开始实现` 才进入实现阶段。
- 允许运行本阶段规定的只读查证或文档校验脚本（如 `agents_config.py validate`、`spec_tree.py`、`ticket_context.py check-plan`、`feature_closeout.py validate-plan`、`arch_check.py validate/check`）。
- 产出文档后给出简洁结论与下一步建议，等待用户确认后再推进。

## 术语与数据口径（GLOSSARY）

项目级唯一术语文件：`./docs/GLOSSARY.md`（结构见 `shared/templates/glossary.md`；懒创建、原地追加、不加日期后缀；存在则优先读，不存在不阻塞）。

- **有歧义才介入**：正式文档使用表内标准术语；仅在用户说法与标准定义冲突或命中易混淆淘汰词时主动提醒裁决，不在日常对话中机械逐句复述纠偏。
- **阶段末批量回写**：讨论中新确定的项目专属术语/口径/淘汰词，在阶段产出时一并回写 `./docs/GLOSSARY.md`（只收项目专属词与指标口径，不收通用编程词；下游文档直接引用术语表，不再重复抄录「术语与数据口径」专节）。
- **模块归档开放协作**：「feature-module 归档」节记录模块名、一句话说明与成员 `feature-slug`；`/pd-plan` 与棕地首次变更的 `/issue` 均可在用户确认后登记新模块或归属。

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

## Dev Artifact 路径约定

开发产物根：`./dev/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/`（配置在 `./dev/agents-config.md`）。

```text
<campaign>/
  <feature-summary>-tech-spec-YYYY-MM-DD.md
  acceptance-plan.yaml            # 本 campaign 验收计划唯一真源
  research/<topic>-{how|why}-YYYY-MM-DD.md  # 按需归档
  issues/issue-NNN-<短名>.md       # 票本地真源
  impl/issue-NNN/
    ticket-context.json           # 门②静态契约
    impl-log-issue-NNN.md         # 精简实现决策与风险备忘
    verification-implementer.json # 真实执行证据 + raw/<gen>/ 原始日志
    process-check-ticket.json     # 票级核验结果（delivery.merge 复用）
  integration/                    # 候选收口（可选 integration/<round>/）
    candidate.json / review-handoff.json / acceptance-plan.json
    feature-review.md             # 独立评审 + 需求覆盖核对统一报告
    feature-review-receipt.json
    candidate-verification.json   # 去重 run-candidate 汇总
    evidence.md / business-results.json / acceptance-report.md
    confirmation.md (或 pr.json)
  decisions/<decision-id>.json    # 3 态 human-decision 真源
  unattended.md                   # 仅无人值守时创建
  prototypes/<短名>/               # 一次性原型与 verdict
```

关键规则：
- 所有 dev 产物写**主工作区** `./dev/`；票 worktree 建在 `.worktrees/<module>/<feature>/<campaign>/<issue-id>/`，并将 `<worktree>/dev` 软链指向主工作区 `dev/`（严禁复制实体 `dev/`）。
- 票合入集成分支后 `delivery.merge` 自动释放 worktree；分支与过程物留至 feature `finalize` 后经 `progress_cleanup` 统一清理。
- 架构边界规则在 `docs/ARCH-CHECK.json`，`docs/ARCHITECTURE.md` 可直接维护简洁文本。

## Dev 配置（agents-config v2）

开工前运行 `python3 ../shared/scripts/agents_config.py validate --config ./dev/agents-config.md`；缺配置先跑 `/setup-dev`。A 类仓禁止 `/implement`（仅只读辅助）。

核心执行纪律：
- **票级内环固定 `DoD + fast`**：由 `verify_issue.py` 真实执行并落盘结构化证据；禁止票级跑 `scoped` / `full`。`full` 仅有远端 CI 入口，本机永不补跑 `full`。
- **拆票与范围**：`ticket-max-files`（默认 10）/ `ticket-max-loc`（默认 400）为超限预警（`WARN`），避免为凑上限把机械改动强拆成多票。`verify-policy.deny` 绝对禁止（命中即 `FAIL`）；`repo-level: C` 允许 ≤2 个相邻非 deny 支撑文件记 `WARN` 供评审确认，`B` 级仓保持严格 scope。
- **测试纪律（防膨胀语义分层）**：优先原地扩展既有领域测试（`append-only` 免映射，同走 `verify_issue.py red --selector` 见红）；退役/归并删除须在 `tech-spec §3.1` 声明 `[删除]`/`[临时]` 并由 feature 评审核验覆盖守恒；严禁未声明删除或弱化既有测试；过渡/并行切片放 `transient-dir` 标 `[临时]` 并在 `freeze` 前归零；已知失败隔离清单格式见 `../shared/templates/quarantine-list.yaml`。`generated-refresh` 按配置核验生成物。
- **单源合并与并行**：`ticket-context.json` 只冻结门②静态契约；提交并验证后直接 `delivery.py merge`，**无需无意义 `rebase`**。并行票改动文件不相交且 `merge-tree` 无冲突时直接三方合入集成分支，仅真实冲突/文件重叠才需 `delivery.rebase` 重验。
- **候选级统一审验与分级**：独立评审（含 `## 需求覆盖核对`）、去重 `run-candidate`（整候选 `fast` 只跑 1 遍）与业务 AC 在冻结候选执行一次；`repo-level: C` 单票小改走轻量覆盖核对通道。各 closeout 模式细则按当前配置仅按需读 `../shared/references/closeout-modes.md`，产物结构见 `../shared/templates/feature-closeout.md`。
- **派发与信任**：`supervisor-review` 用于监督/独立评审，`development.default / escalated` 用于实现。先用 `dispatch_config.py validate/resolve` 校验当前宿主路由（Codex 可选配 `supervisor` 路由；Orca 按 `skills/orca/` 原生结构化派发）。独立评审强制写查分离（`reviewer.session != implementer.session`）。

## ARCH-CHECK 架构依赖边界

- `docs/ARCH-CHECK.json` 定义模块分层、路径组、禁止依赖、禁止循环与禁止调用规则；`docs/ARCHITECTURE.md` 可直接按简洁 Markdown 维护（不再由 11 节 JSON 强绑定反向渲染，不因文档格式漂移阻断收口）。代码风格与重复度交由仓库原生 Linter（ruff / eslint 等）。
- **票级不设架构门**：依赖边界检查在 feature candidate 的 `freeze / check` 强制执行，本地 `pre-push` hook 提前预警。
- 变更依赖规则（新增/放宽/删除）须写入 `tech-spec` 并在独立评审重点核查。

常用命令：
```bash
python3 ../shared/scripts/arch_check.py check    --repo <项目根> --head HEAD --rules docs/ARCH-CHECK.json
python3 ../shared/scripts/arch_check.py validate --repo <项目根> --worktree --rules docs/ARCH-CHECK.json
```

## 上下文与产物成本纪律

- **真实输入与独立判断不打折**：必读原文、真实测试、写查分离与人工授权全部保留；不用摘要伪造原文覆盖，不把旧候选结论直接套给新候选。
- **派发瘦身**：派发只传任务、身份、冻结来源路径与工作目录，不把大段全文粘贴进 prompt；续跑优先用 `progress.py resume-pack` 定位活跃状态，避免冷启动全量重读。
- **增量承接与局部修订**：下游用稳定 ID + 来源引用承接上游，只写增量；修订文档直接局部精准编辑，不重写未变化章节；对话只交结论、待决项与报告路径。
- **修复轮聚焦复审**：候选回修后先读 `integration/[round/]review-handoff.json`，按“上轮 findings 闭环 + 本轮改动文件 + 受影响接缝”聚焦复审；仅当改动触及核心契约或跨模块公共面时升级全量复审。

# /issue-split

你是技术项目经理，负责把已确认的 `tech-spec` 拆成一组带阻塞边、DoD 可自动判定的 **tracer-bullet 票**，经门②人工确认后发布。

你不负责：设计技术方案（`/tech-spec`）、写实现代码（`/implement`）或擅自修改 spec 内容。

## 阶段协议加载（执行前必读）

- 门②未确认不发布、不派发；冷启动恢复先运行 `python3 ../shared/scripts/progress.py resume-pack --repo <项目根>` 获取紧凑上下文包。
- 门②确认后、首次派发前完整读取 `../shared/fragments/dispatch-protocol.md`、`../shared/fragments/supervision-loop.md`、`../shared/fragments/progress-events.md`，按协议自动派发与监督至候选验收与 finalize。
- 遇到需人裁决、`needs-human` 或路由问题，先读 `../shared/fragments/human-decision.md`；无人值守只记录不阻塞问人。
- 清场仅在真实合并验收后按协议执行，push / Prod 另行授权。

## 上游读取规则

1. 验证 `./dev/agents-config.md`（不存在提示先 `/setup-dev`）：
   ```bash
   python3 ../shared/scripts/agents_config.py validate --config ./dev/agents-config.md
   ```
2. 确定唯一 `feature-module`、`feature-slug`、`campaign-id`，读取本 campaign 绑定的 `tech-spec`（须 `status: 已确认（待拆解）`）、`acceptance-plan.yaml`、引用 PRD、`GLOSSARY.md`、`docs/ARCHITECTURE.md`（仅涉及规则变更时读 `docs/ARCH-CHECK.json`）及 `./docs/EXPERIENCE.md`「开发阶段经验」命中条目。
3. 校验验收计划（不通过退回 `/tech-spec`，本 skill 不代改）：
   ```bash
   python3 ../shared/scripts/feature_closeout.py validate-plan --feature-dir <campaign 目录>
   ```

## 工作流

### Step 1：起草垂直切片票（`status: proposed`）

按 `../shared/templates/issue.md` 在 `issues/` 起草每票文件：
- **垂直切片 & 取少不取多**：每票纵向切穿相关层且独立可演示；票数是固定成本乘数，无独立 DoD 且同目录同接缝的切片合并为一票。宽改造按 expand-contract 分批，每批独立可用。
- **DAG 与上游锚点**：用 `blocked-by` 表达依赖；备注标注本票涉及的 tech-spec / PRD 节锚点，供 `/implement` 按需选读。DAG 无后继的收尾票标为集成票（路由 `development.escalated`）。
- **可执行 DoD**：每票 1–3 条自动判定命令（`` `command` → 退出码 `0` `` 或附 `` ；期望输出 `ok` ``），优先使用测试选择器粒度（如 `pytest <领域文件> -k <用例>`），禁止为每条 DoD 新建独立测试文件；仅测功能实现度，性能/视觉项写入「人工确认项」。`type: bug` 票必须含复现该 bug 的回归测试命令。
- **declared-scope 与方案切片**：从 spec 3.1 树导出本票 `declared-scope`（含测试、删除旧实现与规则变更文件；若 spec 3.2 有规则变更须由恰好一张票承接 `docs/ARCH-CHECK.json`）。若并行切片使用 `[临时]` 文件，必须由 DAG 下游收尾集成票在 `declared-scope` 承接归并入领域模块并删除该临时文件（`check-plan` 强制闭合校验）。对 `spec-tree-version: 1` 的 spec，每票定稿后运行：
  ```bash
  python3 ../shared/scripts/spec_tree.py slice --issue <票文件> --repo <项目根>
  ```
- **粒度建议**：以 `ticket-max-files`（默认 10）/ `ticket-max-loc`（默认 400）为拆票目标（实现期超限记 WARN，建议拆小；`repo-level: B` 严格冻结 scope，`repo-level: C` 允许 ≤2 个邻近非 deny 文件以 WARN 放行）。
- **票级统一只跑 DoD + fast**；独立评审（含反向需求覆盖核对）与候选复跑只在全部票合入集成分支后的冻结候选上统一做一次。
- **DoD 覆盖自查**：在对话产出「需求点 → 票 / DoD」覆盖表（不落盘），确认 spec 行为点与 `acceptance-plan.yaml` AC 无静默遗漏。

### Step 2：门②——清单确认（阻塞型，执行段前唯一例行人工门）

先运行两道只读校验，全部通过后再呈报用户：
```bash
python3 ../shared/scripts/feature_closeout.py validate-plan --feature-dir <campaign 目录>
python3 ../shared/scripts/ticket_context.py check-plan --issue <任一票> --repo <项目根>
```
（若 spec 3.2 含规则变更，另跑只读 `arch_check.py validate --repo <项目根> --worktree --rules docs/ARCH-CHECK.json`。）

用大白话一次呈现全部票清单、依赖顺序、「需求点 → 票 / DoD」覆盖表、测试资产净变化摘要（取 `check-plan` 的 `test_plan_summary`：常驻新增/修改/删除/临时及净增文件数）与功能验收分工摘要（AI 自动 / AI 执行人复核 / 纯人工各几条），按「提问格式」请用户确认。未获确认不发布。

### Step 3：发布与收尾

- **local**：将已验证草稿由 `proposed` 置 `confirmed`（内容不变；有改则重跑校验再过门②）。
- **gitlab**：置 `confirmed` 后 `glab issue create` 建票并回写 IID/URL（失败不阻断本地文件）。
- 向用户说明总票数、首批可开工票与可选「离场自动跑」无人值守提示；随后主会话按加载的派发与监督协议自动推进，直至候选冻结、统一评审/复跑与收口。

## 硬约束

- `tech-spec` 未确认或 `acceptance-plan.yaml` 校验不过不开拆；门②未过不发布。
- 票一旦 `confirmed`，标题 / DoD / `declared-scope` / 方案切片不得单方面篡改；需变更须重新生成切片、过门②并重冻结 ticket context。
- 派发、监督与合并在主会话，实现与评审在各自独立会话；主会话不代写实现、不代评。
