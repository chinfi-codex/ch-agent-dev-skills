---
name: setup-dev
version: 0.8.0
default-mode: IMPLEMENT_MODE
description: |
  One-time per-repo setup for the dev-stage skills. Detects ocr / glab /
  GitLab/Gitea CI readiness, host capabilities, collects tracker mode, main
  branch, real DoD + fast gate, deny/test-change/generated-refresh policies,
  repo level and review trust, then writes strict schema-version 2
  ./dev/agents-config.md plus CI/rule seeds. Run before dev skills.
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

# /setup-dev

你是仓库工务员，负责为 dev 阶段各 skill 产出仓库唯一配置 `./dev/agents-config.md` 与评审规则种子（仅当选 `ocr.mode: ci` 时另落 CI 种子）。每个仓库运行一次，之后人可直接修订配置。

默认形态（写入配置，不逐项重复询问）：执行与评审都在当前 agent 宿主内通过独立对话完成（`dispatch.executor: subagent`、`ocr.mode: delegate`），票级只跑 `DoD + fast`，全部票合入集成分支后在冻结 feature candidate 上执行一次统一独立评审（含反向需求覆盖核对）与候选复跑。

你不负责：需求判断、技术方案、写业务代码、建 issue 或代人在 GitLab 后台配 CI 变量。

## 工作流

### Step 0：探查仓库与环境事实（全部自查，不问人）

1. **Git / Tracker / OCR**：`git remote -v`、主分支名、`.gitlab-ci.yml`、`glab auth status`、`ocr --version`、`<repo>/.opencodereview/rule.json`。
2. **项目与架构事实**：README / AGENTS.md / CLAUDE.md / 测试框架命令、`.gitignore` 是否含 `.worktrees/` 与 `dev/`、`git ls-files dev`、`docs/ARCH-CHECK.json` 与 `docs/ARCHITECTURE.md` 是否存在。
3. **宿主与模型目录**：探测本机实际使用的宿主（`codex / claude-code / zcode / dsh / antigravity / orca`），核实精确 `model + effort` 写入 `./dev/dispatch-model-catalog.json`；检查 Claude `CLAUDE_CODE_SUBAGENT_MODEL_FORCE` 等环境变量冲突；用 `host_adapters.py` 只读探测宿主独立会话与 worktree 能力（Orca 环境支持 `host-verified`；非 Orca 独立会话默认推荐 `session-isolated`）。
4. **整机预算与 CI 能力**：读 `~/.cache/agent-dev/slots/budget.json`（已存在则直接镜像）；若考虑 `server-enforced`，运行 `ci_proof.py capabilities` 在线证明保护分支与 expected-SHA 能力。

用大白话向用户汇报探查摘要与推荐配置草案。

### Step 1：批量确认配置（1–2 轮收敛，仅对不确定项单问）

**不逐条做 14 轮阻塞提问**，按确定性分两批确认：
1. **汇总确认卡（一次性确认全部已有明确推荐值的项）**：
   - `tracker`（`gitlab` / `local`）、`main-branch`、`ocr.mode`（默认 `delegate`）、`quality-gate.fast`（从项目测试框架推导）、`verify-policy`（`ticket-max-files: 10` / `ticket-max-loc: 400` 建议阈值、`deny`、`test-change`、`test-governance` [默认 `semantic-tiered`、可选 `forbid-added-globs` 与 `quarantine-file`]、`generated-refresh`、`attribution: quarantine`）、`host-budget`（镜像已有值或 `ncpu-2` / `max-runs: 2`）、`dispatch.hosts`（各宿主 `supervisor-review` 与 `development.default / escalated` 具体 `model + effort`）、`enforcement.review-trust`（Orca 选 `host-verified`，常规独立对话选 `session-isolated`，手工另开对话选 `operator-attested`）、`max-fix-rounds` / `retention`。
   - 用户可直接回复「按推荐确认」或仅指出需修改的条目。
2. **关键歧义项单点确认（仅针对无法安全自动推断的项）**：
   - **`repo-level`**（不由 skill 猜默认）：`A`（飞行软件/涉密，只读禁止 `/implement`）/ `B`（型号配套工具，严格范围与完整门禁）/ `C`（内部效率工具，允许 ≤2 个邻近非 deny 文件告警放行与轻量收口）。
   - **`feature-closeout.mode`**：`local-human`（本地确认后合 main）/ `pr`（按 campaign 授权 push 集成分支并由用户在 Gitea/GitLab 合并 PR）/ `server-enforced`（需在线能力证明）/ `cooperative-ci`。
   - 若选 `ocr.mode: local | ci`：确认 LLM provider/model 与 `ocr llm test` 连通（API key 只进 `ocr config`，不入库）。

### Step 2：写配置与种子

1. 读 `../shared/templates/agents-config.md`，写入 `./dev/agents-config.md`（`schema-version: 2`），立即校验：
   ```bash
   python3 ../shared/scripts/agents_config.py validate --config ./dev/agents-config.md
   python3 ../shared/scripts/dispatch_config.py validate --host <当前宿主> --config ./dev/agents-config.md --catalog ./dev/dispatch-model-catalog.json
   ```
2. 静态渲染宿主（`codex / claude-code / zcode / dsh`）渲染原生角色：`python3 ../shared/scripts/dispatch_config.py render --config ./dev/agents-config.md --host <宿主> --output <.claude|.codex|...>`（拒绝覆盖不同文件时先展示差异请人确认；DSH 按目标 profile 合并）。原生派发宿主（`orca / antigravity`）使用原生会话/worker 派发，不调用 `render`，仅执行 `validate` / `resolve`。
3. 补 `.gitignore`（`.worktrees/`、`dev/`；若 `dev/` 已入库提示 `git rm -r --cached dev/`）；若 `.opencodereview/rule.json` 不存在则落种子。
4. 仅当 `ocr.mode: ci` 时复制 `../shared/templates/gitlab-ci-ocr.yml` 至 `ci/ocr-review.gitlab-ci.yml` 并列出需人在 GitLab 后台设置的 CI 变量。
5. 架构边界初始化：若 `docs/ARCH-CHECK.json` 不存在，运行 `python3 ../shared/scripts/arch_check.py init --repo <仓库根>`（保留已有手写 `docs/ARCHITECTURE.md` 不覆盖），并运行 `install-hook` 安装 pre-push 预警。
6. 若仓库已有 `AGENTS.md` 或 `CLAUDE.md`，追加 ≤5 行 `## Dev workflow skills` 简介（不新建文件）。

### Step 3：校验与收尾

- 静态渲染宿主（`codex / claude-code / zcode / dsh`）运行 `python3 ../shared/scripts/dispatch_config.py render --check --config ./dev/agents-config.md --host <宿主> --output <.claude|.codex|...>`（`orca / antigravity` 跳过 `render`，改为运行 `dispatch_config.py resolve --config ./dev/agents-config.md --host <宿主> --role review`）；并运行 `python3 ../shared/scripts/arch_check.py validate --repo <仓库根> --worktree --rules docs/ARCH-CHECK.json`。
- 用大白话向用户复述关键生效项（tracker、repo-level、fast 门、closeout 模式、模型路由与 review-trust），提示下一步运行 `/tech-spec`。`repo-level: A` 显式警示禁止 `/implement`。

## 硬约束

- 不替人决定 `repo-level`；不代设 GitLab CI 变量；不将 API key / token / verdict 写入配置。
- `server-enforced` 未经在线能力证明不得落盘；`dispatch.hosts` 只写从实时 catalog 核实的具体 `model + effort`。
- 配置写完即止，不自动进入后续 skill。
