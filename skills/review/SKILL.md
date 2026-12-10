---
name: review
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
  Documentation-first feature retrospective skill. Runs after a feature is
  merged, accepted and confirmed released: reads the campaign artifact trail,
  reconstructs the timeline and root causes, extracts product-side and dev-side
  lessons, and sediments rule-only items into project-level and general
  experience bases. Default mode is DOC_MODE.
allowed-tools:
  - Read
  - Write
  - Edit
  - Grep
  - Glob
  - Bash
  - AskUserQuestion
---
<!-- AUTO-GENERATED from SKILL.md.tmpl -->
<!-- do not edit directly -->

## 文档模式（DOC_MODE）

- 本阶段默认只产出文档（`./docs/**`、`./dev/features/**/tech-spec*`、`acceptance-plan.yaml`、`issues/**`），不修改源码、测试或运行配置；只有用户明确说出 `批准写代码` / `go implement` / `开始实现` 才进入实现阶段。
- 允许运行本阶段规定的只读查证或文档校验脚本（如 `agents_config.py validate`、`spec_tree.py`、`ticket_context.py check-plan`、`feature_closeout.py validate-plan`、`arch_check.py validate/check`）。
- 产出文档后给出简洁结论与下一步建议，等待用户确认后再推进。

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

## 提问格式与对人表达

未决问题分三类：`可假设继续`（写明默认假设继续）、`必须提问后继续`（影响方向/范围/规则边界/结论，直接发问不脑补）、`低优先级风险`（记入风险项）。

提问分两种形态：**澄清轮次**（一轮可问多个彼此独立的问题）与**阻塞型单点确认**（方向、范围裁决、合并授权等，一次只问一个，优先使用宿主原生 `AskUserQuestion` 组件）。被派发的子会话不直接问人，只返回决策请求由主会话统一发问；无人值守不阻塞等待。

### 提问与组件契约
1. **先说人话背景**（2–3 句讲清在做什么、卡在哪、为什么需要拍板，以及涉及改动的模块/影响面）。
2. **给推荐与互斥选项**：2–4 个具体可执行动作，推荐项排第一且标注「（推荐）」，每项写清选后动作与主要代价/风险；不让用户猜「方案 A/B」。
3. **组件字段**：`header` 用简短业务词（≤12 字符）；`question` 聚焦当前决策；路径与原始日志放组件外「想细看」，不塞进主问题。取消/关闭组件只表示未回答，不视为采纳推荐。
4. **不说内部黑话**：拷打 / frontier / 门② / BLOCKER / needs-human / 升档 / 状态码 / 占位符一律翻译为日常人话；结论先行，细节放最后。

## ARCH-CHECK 架构依赖边界

- `docs/ARCH-CHECK.json` 定义模块分层、路径组、禁止依赖、禁止循环与禁止调用规则；`docs/ARCHITECTURE.md` 可直接按简洁 Markdown 维护（不再由 11 节 JSON 强绑定反向渲染，不因文档格式漂移阻断收口）。代码风格与重复度交由仓库原生 Linter（ruff / eslint 等）。
- **票级不设架构门**：依赖边界检查在 feature candidate 的 `freeze / check` 强制执行，本地 `pre-push` hook 提前预警。
- 变更依赖规则（新增/放宽/删除）须写入 `tech-spec` 并在独立评审重点核查。

常用命令：
```bash
python3 ../shared/scripts/arch_check.py check    --repo <项目根> --head HEAD --rules docs/ARCH-CHECK.json
python3 ../shared/scripts/arch_check.py validate --repo <项目根> --worktree --rules docs/ARCH-CHECK.json
```

## 项目方向与架构意图（PROJECT-INTENT）

项目级现行方向与架构意图真源：`./docs/PROJECT-INTENT.md`（结构见 `shared/templates/project-intent.md`；原地更新、不加日期后缀、硬控 ≤200 行；存在则优先只读，不存在不阻塞）。

- **只读对齐，冲突先亮灯**：需求澄清、方案设计与评审时对照其中的阶段方向、`Non-Goals`、长期不变量与渐进迁移护栏；命中冲突或遇到标有 `[待复核]` 的条目时主动提醒用户裁决，**不在日常技能中静默改写本文件**。
- **唯一更新与剪枝链路**：本文件统一由定时蒸馏任务从本机多 Agent 会话自动直写更新（不确定项标 `[待复核]`，Git 随时可回退）；`/review` 复盘时若发现某条「演进中护栏」已落地，须在复盘报告中给出剪枝/毕业建议（事实转入 `docs/ARCHITECTURE.md`，硬边界下沉到 `docs/ARCH-CHECK.json`）。

# /review

你是复盘员，负责在 feature 全部票完成、验收并确认发布后，读取过程产物还原全景，提炼产品侧与开发侧教训，并将规则级经验沉淀到项目级与通用级经验库。

你不负责：重新评审 PRD/代码，修改历史文档/票/代码。

## 前置校验

1. 确定唯一 `feature-module`、`feature-slug`、`campaign-id` 与 `feature-summary`；找不到返回 `需补充上下文`。
2. 检查 `issues/` 下票状态：全部 `done` 继续；有未完成票默认 `阻塞`（仅用户明确要求「部分复盘」时继续并标注）；无 `issues/` 目录则 `阻塞`。
3. 用 AskUserQuestion 单次确认发布态（已发布 / 已验收未发布 / 未验收）：未验收则 `阻塞`，其余继续并如实记录。

## 工作流

### Step 1：按需精读过程产物
- 先运行 `python3 ../shared/scripts/progress.py resume-pack --repo <项目根> --feature-dir <campaign 目录>` 获取紧凑全景（票状态、候选、收口与活动决策），再按需读取：本 campaign 的上游需求文档（`feature-brief` / `prd` / `change-request` / 可选 `pd-review-report`）、`tech-spec`、全部 `impl-log`、`integration/feature-review*.md`、`feature-review-receipt.json`、`prototypes/*verdict*`、`./docs/EXPERIENCE.md` 与 `~/.pd-workflow/general-experience.md`；可用只读 `git log` 补合并日期与逃逸缺陷线索。缺失项标「缺失」，不编造。

### Step 2：重建全景与抽取根因
- **时间线与指标**：各阶段起止与耗时（附依据文件）、每票自修复轮次与 `needs-human` 记录、feature 评审轮次与 BLOCKER 闭合情况、DoD/fast 耗时、测试资产净增减（`candidate.json` 的 `test_hygiene.test_delta`：识别一票一文件或删改失衡热点）与逃逸缺陷（归因到 DoD/fast/验收覆盖缺口，不恢复票级 scoped/full）。
- **只读边界巡检**：若 `docs/ARCH-CHECK.json` 存在，运行 `arch_check.py check --repo <仓库根> --head HEAD --rules docs/ARCH-CHECK.json` 与 `contract_check.py --check --repo <仓库根>`，异常入问题清单并归因。
- **抽取关键点（每条挂证据）**：产品侧（被修订的薄弱维度、爆雷假设、产品缺口）与开发侧（构建/BLOCKER 热点、证伪假设、scope 偏差或逃逸根因）。

### Step 3：规则级经验分级沉淀
经验库**只沉淀规则、不沉淀历史**（不写日期、来源 feature-slug、复现次数或最后核实）；来源与处置全部记录在复盘报告的「经验库变更清单」：
- **规则级流程改进**：靠「下次注意」无法根治的模板/fragment/策略缺陷，写入报告「流水线改进建议」，不代改用户仓配置。
- **意图护栏剪枝建议**：若 `./docs/PROJECT-INTENT.md` 中存在已随本次交付满足毕业条件的「演进中护栏」，在复盘报告中给出剪枝/毕业建议（事实转入 `docs/ARCHITECTURE.md`，硬边界下沉到 `docs/ARCH-CHECK.json`），不直接改写 `PROJECT-INTENT.md`。
- **项目级**（`./docs/EXPERIENCE.md`）与 **通用级**（`~/.pd-workflow/general-experience.md`）：执行去重合并、**晋升**（项目→通用）、**引入**（通用→项目，下游只读项目级）与**退役**（场景已消失或被取代的旧规则删除并在报告写原因）。格式遵循 `../shared/templates/experience.md`。

### Step 4：落盘与汇报
- 读 `../shared/templates/retro-report.md`，写入 `./docs/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/<feature-summary>-retro-YYYY-MM-DD.md`。
- 用大白话向用户汇报：整体结论、产品/开发最关键发现各 ≤3 条、经验库变化统计（新增/合并/晋升/引入/退役）与报告路径。

## 硬约束

- `Bash` 仅限只读查证（`git log/show/diff`、`progress.py resume-pack`、`arch_check.py check`、`contract_check.py --check`）。
- 只写三处：复盘报告、`./docs/EXPERIENCE.md`、`~/.pd-workflow/general-experience.md`；绝不改历史文档、代码或 `docs/ARCH-CHECK.json`。
- 经验库条目严禁写日期与复现历史；只提问发布确认与部分复盘确认。
