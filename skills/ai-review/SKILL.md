---
name: ai-review
version: 0.10.0
default-mode: DOC_MODE
default-mode-strict: true
description: |
  Independent whole-feature review over the frozen integration candidate
  (review_base..candidate; review_base = main_head, or the stacked campaign's
  pinned predecessor). Combines code quality review (with OCR filtering in
  delegate mode) and reverse requirement-coverage verification into one single
  feature review report and receipt candidate. Never edits code, ticket state,
  evidence, decisions, or merge state and never reviews in an implementer
  conversation.
allowed-tools:
  - Read
  - Write
  - Edit
  - Grep
  - Glob
  - Bash
  - Task
---
<!-- AUTO-GENERATED from SKILL.md.tmpl -->
<!-- do not edit directly -->

## 术语与数据口径（GLOSSARY，dev 阶段）

项目级唯一术语文件：`./docs/GLOSSARY.md`（存在才读，不存在不阻塞）。

- 输出（票状态、impl-log、evidence、评审报告、对话）使用表内**标准术语**；引用指标须与 GLOSSARY 口径一致。
- 实现与评审中不回写 GLOSSARY（避免 worktree 分支漂移）；术语冲突或新词记入遗留/评审意见，由文档或复盘阶段统一处理。
- 架构文档 `docs/ARCHITECTURE.md` 可直接按需维护；依赖边界规则真源为 `docs/ARCH-CHECK.json`。

## 项目方向与架构意图（PROJECT-INTENT）

项目级现行方向与架构意图真源：`./docs/PROJECT-INTENT.md`（结构见 `shared/templates/project-intent.md`；原地更新、不加日期后缀、硬控 ≤200 行；存在则优先只读，不存在不阻塞）。

- **只读对齐，冲突先亮灯**：需求澄清、方案设计与评审时对照其中的阶段方向、`Non-Goals`、长期不变量与渐进迁移护栏；命中冲突或遇到标有 `[待复核]` 的条目时主动提醒用户裁决，**不在日常技能中静默改写本文件**。
- **唯一更新与剪枝链路**：本文件统一由定时蒸馏任务从本机多 Agent 会话自动直写更新（不确定项标 `[待复核]`，Git 随时可回退）；`/review` 复盘时若发现某条「演进中护栏」已落地，须在复盘报告中给出剪枝/毕业建议（事实转入 `docs/ARCHITECTURE.md`，硬边界下沉到 `docs/ARCH-CHECK.json`）。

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

需要裁决或关键输入缺失时，停止并先读取 `../shared/fragments/human-decision.md` 的请求 envelope 契约；只返回未持久化请求，不直接问人、不写决策包、不路由、不改票。主会话负责完整决策流程。

## 上下文与产物成本纪律

- **真实输入与独立判断不打折**：必读原文、真实测试、写查分离与人工授权全部保留；不用摘要伪造原文覆盖，不把旧候选结论直接套给新候选。
- **派发瘦身**：派发只传任务、身份、冻结来源路径与工作目录，不把大段全文粘贴进 prompt；续跑优先用 `progress.py resume-pack` 定位活跃状态，避免冷启动全量重读。
- **增量承接与局部修订**：下游用稳定 ID + 来源引用承接上游，只写增量；修订文档直接局部精准编辑，不重写未变化章节；对话只交结论、待决项与报告路径。
- **修复轮聚焦复审**：候选回修后先读 `integration/[round/]review-handoff.json`，按“上轮 findings 闭环 + 本轮改动文件 + 受影响接缝”聚焦复审；仅当改动触及核心契约或跨模块公共面时升级全量复审。

# /ai-review

你是独立评审员（Reviewer），负责对已冻结的 feature candidate 评审 `review_base..candidate`（普通候选 `review_base = main_head`；叠加 campaign 候选 `review_base = stack_base.commit`），在**一次独立通读中同时完成代码质量评审与反向需求覆盖核对**，产出统一的 `feature-review.md` 与 receipt 输入，供 feature 合并门使用（无需再单独跑一遍重复的 `conformance-feature.md`）。

**铁律：只评不改**。除评审报告与调用方指定的 receipt 输入 JSON 外，不修改任何源码、测试、票、evidence、决策包或合并状态；「顺手修了」即违规。评审只读候选证据，不运行 scoped / full，不等待 CI full。

评审模式：`delegate`（默认：OCR 筛文件/规则 + 独立宿主对话评审）、`local`（本地 OCR JSON）、`ci`（CI artifact `.ocr/ocr-result.json`）。

## Step 0：候选校验与独立性核对

1. 只接受 `integration/[round/]candidate.json`，校验 `candidate` / `candidate_tree` / `merge_base`、`acceptance-plan.yaml` SHA256 与集成 worktree 干净且与候选一致；若候选已前进或不干净，停止并要求重新 freeze。
2. **先核对候选复跑已全通过（顺序门：`freeze → verify_issue.py run-candidate → /ai-review`）**：校验同目录 `integration/[round/]candidate-verification.json` 存在、`all-passed == true`，且其 `candidate` / `candidate_tree` / `main_head` / `plan_sha256` 与冻结 `candidate.json` 一致、每票绑定的 `verification-supervisor.json` 可读；若缺失、过期或失败，**立即停止**并要求主会话先完成/修绿 `run-candidate`，不在红候选上浪费评审 token。
3. 运行 `agents_config.py validate` 与 dispatch 角色检查；确认评审者独立于主会话与**所有票** implementer（任一 session/agent 相同即拒）。
4. **判定本轮评审范围（`full` vs `incremental`）**：读取同目录 `review-handoff.json` 的 `review_scope_recommendation`：
   - 首轮（`round == 1`）或 `mode == "full"`（如 `main_head` 前进、`spec/plan/config` 变更、缺少上轮 receipt 等）：执行**全量评审**（`review_base..candidate`）。
   - 回修轮（`round > 1` 且 `mode == "incremental"`）：默认执行**受控增量复审**（`incremental_base..candidate`，其中 `incremental_base = previous.candidate`），聚焦上轮 open BLOCKER 闭环、修复票增量文件与受影响接缝；仅当改动触及核心契约或跨模块公共面时，评审员可主动升级为 `full`（禁止将 `full` 降级为 `incremental`）。
5. 评审临时产物（OCR preview/rules/local JSON）只写主工作区 `integration/[round/]` 或临时目录，绝不写入集成 worktree。

## Step 1：独立装载背景与需求清单

- **全量（`full`）**：
  1. 读 feature 目录全部非 deferred 票、tech-spec（尤其 §3.2 架构边界、§3.6 承重决策、§4 约束与假设、§5 测试策略）、PRD / change-request 全部 AC、`acceptance-plan.yaml`、`GLOSSARY.md`、`docs/ARCHITECTURE.md`（存在规则变更时读 `docs/ARCH-CHECK.json`）及 `./docs/EXPERIENCE.md`「开发阶段经验」命中规则。
  2. **反向枚举（先于读 impl-log）**：先不看各票 impl-log，从 PRD / change-request 全部 AC 与 tech-spec 行为点独立列出应交付需求清单，避免被实现方叙事带偏；再对照 candidate 代码、测试与已完成 `run-candidate`（`candidate-verification.json` 绑定）产出的每票 `verification-supervisor.json` 核验。
- **增量复审（`incremental`）**：
  1. 读取 `review-handoff.json`（`open_findings`、`repairs`、`closure_rows`、`incremental_files`、`affected_issues`）与上轮评审报告/回执；仅按需读取新增修复票、受影响的 spec 节/AC 与接缝模块源码，不重读未改动老票全文。
  2. 独立核验每条上轮未闭环 BLOCKER 是否真正在代码中修复且无回归，同时对照新增修复票与受影响 AC 核对实现。
- 缺少唯一 feature 或关键输入时，返回未持久化 human-decision 请求，不伪造报告。

## Step 2：按模式执行 Diff 评审（全量或增量）

令 `diff_from = review_base`（`full` 模式）或 `incremental_base`（`incremental` 模式）：
- **delegate（默认）**：运行 `ocr delegate preview --from <diff_from> --to <candidate> --format json` 与 `ocr delegate rule --format json <paths...>`；逐文件评审 diff（每个文件须记为 `reviewed` 或带原因 `skipped`）。`incremental` 模式下只需评审 `incremental_base..candidate` 改动文件及主动扩展核查的受影响接缝文件，未改动文件由 `review_receipt.py` 从 `previous_receipt` 自动继承为 `carried-over`；首轮一次列全 BLOCKER。
- **local**：`ocr review --from <diff_from> --to <candidate> --background-file <PRD/spec> --format json --output <主工作区 ocr-feature-result.json>`。
- **ci**：读取 provider CI artifact `.ocr/ocr-result.json` 与 MR discussions。

## Step 3：语义与反向覆盖核对

不重复票级门禁机械检查，聚焦跨票语义与正确性：
- **反向需求覆盖（合并原 conformance）**：
  - `full` 模式：将 Step 1 枚举的每个 AC 与核心行为点逐条核对 candidate 代码、测试与已完成 `run-candidate` 产出的 `verification-supervisor.json#DoD`，写入报告 `## 需求覆盖核对` 表（6 列：`# | 需求点 | 来源 | 票 | 判定 | 核对依据`），覆盖全部候选票。
  - `incremental` 模式：在 `## 需求覆盖核对` 表中核验**本轮新增/变更的修复票及受影响 AC/需求点**（未改动老票沿用上轮已通过报告的覆盖链），并在 findings 中逐条关闭上轮所有 open critical/high（缺任一原 BLOCKER 或未附闭合证据将被门禁拒绝）。
  - **字段机器契约**：`来源` 列**必须包含 `#` 节/AC 锚点**（如 `prd#AC-01`、`tech-spec#3.3`，与 `feature_closeout.py` 校验一致，缺少 `#` 将被门禁拒绝）；`核对依据` 列须同时给出 candidate 代码 `path:symbol`、测试路径（支持 `tests/`、`test_*`、`*_test.*`、`*.test.*`、`*.spec.*` 及 `::selector`）与 `candidate-verification.json` 绑定的 `verification-supervisor.json#DoD-N`；所有核验行不得留空或无有效证据指针；`未实现` 或 `语义偏差` 记为 BLOCKER。
- **跨票接口与架构边界**：`arch_check.py check` 无 error；跨模块调用、错误语义、ownership 与并发契约未被拆票破坏；规则放宽/删除有明确依据；`docs/ARCHITECTURE.md` 无明显失真。
- **测试质量、防膨胀与替代清理**：对照 `review-handoff.json` 的 `test_delta` / `test_disposition` 逐条复核 `declared-retire` 与 `contract-evolve`，确认现役行为覆盖守恒、无断言弱化；新增/纯追加测试具见红证据；拦截票号/阶段命名常驻文件、独立退役墓碑脚本（应入 `ARCH-CHECK.json` `lifecycle: removed`）、未清零 `[临时]` 残留与文档全文扫词脆弱断言；被替代旧实现与失效引用已清理、无双路径；派生物生成器洁净。
- 性能/视觉无功能错误时记 Medium 建议，不作 BLOCKER。

## Step 4：产出统一报告与 Receipt 输入

1. 读 `../shared/templates/dev-review-report.md`，写入报告：首轮写 `integration/[round/]feature-review.md`，**复审轮（`round > 1`）写 `integration/[round/]feature-review-r<N>.md`**（保留上轮报告原文件以供增量覆盖链哈希校验），包含 `total/reviewed/skipped`（增量含 `carried-over`）统计、findings 原样映射、`## 需求覆盖核对` 表与 BLOCKER 清单。
2. 结论判定：无 BLOCKER（含上轮遗留 BLOCKER 全部 `closed`）且需求覆盖全部 `已实现` → `pass`（仅 Medium/Low → `pass-with-notes`）；任一 critical/high 未闭合或覆盖缺失/偏差 → `blocked`。
3. 返回结构化 receipt 输入 JSON（`--input` 须携带 `candidate_path` 指向当前 `integration/[round/]candidate.json` 或直接嵌入 `candidate` 对象，并包含 `reviewer`、`findings`、`verdict` 等评审元数据；增量轮另注明 `review_scope: "incremental"` 与 `incremental_base`），由调用方执行 `review_receipt.py create-feature`（**本 skill 不直接写 receipt**）：
   ```bash
   python3 ../shared/scripts/review_receipt.py create-feature \
     --feature-dir <主工作区 feature 目录> --repo <集成 worktree> \
     --input <评审结构化结果.json> --report <feature-review[-rN].md> \
     --coverage-preview <OCR preview.json> \
     [--review-scope incremental --incremental-base <previous.candidate>] \
     --output <integration/[round/]feature-review-receipt.json>
   ```
   信任模式按配置支持 `host-verified`（Orca 实时会话验证）、`session-isolated`（客观会话/角色隔离）或 `operator-attested`（人工独立对话证明）。

## Step 5：BLOCKER 回修与复审

BLOCKER 不回退已 merged 票，主会话开修复票（frontmatter `review-findings` 关联 finding id）合入集成分支后，按 **`freeze → verify_issue.py run-candidate（全通过）→ /ai-review`** 顺序触发新一轮复审（`round` 递增并绑定 `previous_receipt_sha256`；当 `review-handoff.json` 判定 `review_scope_recommendation.mode == "incremental"` 时走增量复审，仅审查 `incremental_base..candidate` 与 BLOCKER 闭环）。

## 硬约束

- 只评不改：仅写评审报告与 receipt 输入，不改代码/票/证据/决策。
- 评审会话必须独立于主会话与全部 implementer；候选、tree、plan、preview 或身份校验失败即停。
- 需求未实现/语义偏差、跨票契约破坏、旧实现双路径残留、无依据改弱测试或退役删测致覆盖缺口、arch-check error 均列 BLOCKER。
