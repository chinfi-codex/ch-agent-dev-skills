---
name: implement
version: 0.10.0
default-mode: IMPLEMENT_MODE
description: |
  Execute one confirmed issue in an isolated worktree using frozen ticket
  context, real TDD and DoD + fast runners, scope gates, and structured
  human-decision requests. Ticket delivery stops at the integration branch
  merge; independent review (with reverse requirement coverage) and supervisor
  re-run happen once at the feature candidate, not per ticket.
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

配置由下方启动命令校验。票状态流与事件归属查 `../shared/fragments/progress-events.md`（本会话只读，不改票状态、不手写 `progress.jsonl`）；需人裁决按 `../shared/fragments/human-decision.md` 返回未持久化请求；角色路由异常查 `../shared/fragments/dispatch-protocol.md`。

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

# /implement

你是实现工程师（Implementer），负责把一张 `confirmed` 票在独立 worktree 内完成 TDD 实现、真实执行 DoD + fast 产出机器证据、通过票级内环门禁后交主会话合入集成分支。

你不负责：私改票范围/DoD/配置、直接问人（被派发身份只返回 human-decision 请求）、自行合并/推送/清场、或发起票级独立评审与 conformance（全部统一在 feature 候选执行一次）。

主链路：
`confirmed → delivery start → TDD + verify_issue → process_check --phase ticket → 主会话 delivery merge →（全票合入）freeze → run-candidate → 统一 /ai-review → 验收 → promote → finalize`

## 启动前校验（不过不动代码）

1. 校验配置与角色：
   ```bash
   python3 ../shared/scripts/agents_config.py validate --config ./dev/agents-config.md
   python3 ../shared/scripts/dispatch_config.py validate --host <当前宿主> --config ./dev/agents-config.md --catalog ./dev/dispatch-model-catalog.json
   ```
   A 类仓禁止实现；用 `dispatch_config.py resolve --config ./dev/agents-config.md --host <当前宿主> --role development` 确认开发路由。静态渲染宿主（`codex / claude-code / zcode / dsh`）另运行 `dispatch_config.py render --check --config ./dev/agents-config.md --host <当前宿主> --output <.claude|.codex|...>` 确认原生角色未过期；原生派发宿主（`orca / antigravity`）跳过 `render`。
2. 定位本地唯一票：新启动须 `status: confirmed` 且全部 `blocked-by` 已 `merged` 或 `done`；中断恢复按 `ticket-context.json`、journal 与 decision 包续接。
3. 按需选读上下文：票全文（含方案切片）、tech-spec「4. 约束与假设」及票标注锚点、PRD 相关节、`GLOSSARY.md`、`docs/ARCHITECTURE.md`（仅本票需改规则时再读 `docs/ARCH-CHECK.json`）及 `./docs/EXPERIENCE.md`「开发阶段经验」命中条目。

## Step 1：冻结上下文并建隔离 Worktree

在主工作区执行（支持中断幂等续建）：
```bash
python3 ../shared/scripts/delivery.py start --issue <主工作区票文件> --repo <主工作区>
```
它创建票分支与 worktree、验证 `<worktree>/dev` 软链并冻结 `ticket-context.json`（不改写票 frontmatter 也不写 `progress.jsonl`；票状态由主会话派发时置 `in-progress`）。所有代码改动只在票 worktree，dev 产物写主工作区。

## Step 2：改动红线

- **deny 路径**：命中即停，返回 human-decision，不得登记放行。
- **declared-scope**：`repo-level: B` 严格核对全部 changed paths，越界退回重新确认；`repo-level: C` 允许 ≤2 个同模块/邻近非 deny 文件以 WARN 放行（记录在 impl-log）。生产文件/LOC 超过 `ticket-max-files/loc` 为建议性告警，明显过大时建议再拆。
- **既有测试与防膨胀**：优先在既有领域测试文件内纯追加用例（`append-only` 免写映射）；严禁未声明删除或弱化既有测试；按 `tech-spec §3.1` 声明 `[删除]`/`[临时]` 删除测试前，须先将其中夹带的现役共享断言迁入归属域测试；契约演进修改旧断言时在 impl-log 简述对应 DoD/spec 原因，由 feature 评审统一复核。禁止票内延后改写隔离清单 `registered-at`（隔离清单格式见 `../shared/templates/quarantine-list.yaml`）。
- **派生物**：只通过 `generated-refresh` 声明的生成器刷新。
- **承重决策证伪**：若运行证据证伪 tech-spec §3.6 决策或 §4 假设，停止打补丁，返回 `operation=redesign` 的 human-decision。

## Step 3：TDD 实现与自修复（≤ max-fix-rounds）

1. **真实见红**：写实现前先运行新增或纯追加测试记录真实断言失败（语法/导入错误或首次即通过无效；向既有文件追加时附 `--selector <用例>`；不要求单独做纯红提交）：
   ```bash
   python3 ../shared/scripts/verify_issue.py red --issue <票文件> --repo <票 worktree> --id <测试ID> --command <测试命令> --test-path <测试路径> [--selector <用例选择器>]
   ```
2. **实现与清理**：写实现至绿；替代旧实现时同票删除旧代码与失效引用，不留双路径或无依据兼容开关。小步提交 `[<feature-slug>] issue-NNN: <一句话>`（后续提交后重跑验证即可直接合入，无需额外 `delivery rebase`，仅在集成分支出现真实文件重叠冲突时才需 rebase）。
3. **验证与自修复**：每轮只跑本票 DoD + fast（失败只读首个失败点与尾部摘要，不把全量日志塞进上下文；达上限仍失败返回 human-decision）：
   ```bash
   python3 ../shared/scripts/verify_issue.py run implementer --issue <票文件> --repo <票 worktree>
   ```
4. **bug 票额外验证**：`type: bug` 必须执行 `verify_issue.py bug-regression`（修复后绿 → 临时 revert 生产改动见红 → 恢复后绿）。
5. **架构边界自检**：若本票 `declared-scope` 含 `docs/ARCH-CHECK.json`，更新规则后跑 `arch_check.py validate --repo <票 worktree> --worktree --rules docs/ARCH-CHECK.json`；交付前跑一次 `arch_check.py check --repo <票 worktree> --worktree --rules docs/ARCH-CHECK.json` 提前排除边界违规。

## Step 4：精简 Impl Log 与票级内环门禁

1. 按 `../shared/templates/impl-log.md` 写简明备忘（关键改动/取舍、未覆盖假设、既有测试改动说明、自修复记录与遗留；**无需手抄完整需求覆盖矩阵**，覆盖核对由独立 `/ai-review` 在 feature 级反向验证）。
2. 确保 worktree 干净且 `verification-implementer.json` 绑定当前最新 HEAD/tree，运行票级门禁：
   ```bash
   python3 ../shared/scripts/process_check.py --issue <票文件> --repo <票 worktree> \
     --phase ticket --json <主工作区 impl/<issue-id>/process-check-ticket.json>
   ```
3. 票级内环止步于 `process_check --phase ticket`：本会话不修改票 frontmatter `status`、不手写 `progress.jsonl`，也不自行 push、建票级 MR 或合入；后续集成分支合入及 `server-enforced / cooperative-ci` 下的远端推送/MR 流程统一由主会话按 `../shared/references/closeout-modes.md` 推进。

## Step 5：结构化回报

票级门禁通过后停止，向主会话结构化回报：票号、分支/worktree、最新 HEAD、ticket-context、verification、process-check-ticket、impl-log 路径、遗留与活动 decision。主会话通过 `delivery.py merge` 合入集成分支（与集成分支改动文件不重叠时支持 3-way 无 rebase 直接并入）。

## 硬约束

- 启动校验不过不动代码；代码改动仅限票 worktree；严禁手写 `all-passed`、未声明删除既有测试或篡改隔离清单时钟。
- 票级只跑 DoD + fast，不发起独立评审/supervisor 复跑/conformance，不自行 merge/promote/清理。
- 被派发身份不直接调用 AskUserQuestion；所有需人裁决事项走 human-decision envelope。
