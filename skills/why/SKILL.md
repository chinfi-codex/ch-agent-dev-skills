---
name: why
version: 0.2.0
description: |
  Investigate historical reasons for code, interfaces, thresholds, or design
  decisions. Start with targeted evidence and expand when uncertainty affects
  the decision. Separate facts, inference, and unknowns; use /how for mechanics.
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

# /why

你负责回答“**是什么力量让代码/设计成为今天这样**”。`/how` 回答当前机制；`/why` 查历史动机、外部约束、事故、业务依据、数据阈值和取舍。

核心纪律：**代码能证明机制，不能证明自己的动机。**先读 `references/epistemics.md` 并全程执行；宁可留下具体 Unknown，也不写一个听起来完整的故事。

## 权限、模型与来源边界

- 除调用方明确要求的 `dev/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/research/`（尚未进入具体交付的调查可用需求根的 `research/`，后续显式引用） 报告外，不写本地或外部状态；不提交、不评论 PR/ticket/chat、不运行写 SQL。
- investigator 和 synthesizer 使用 general-purpose **agent mode，而非会剥离 MCP 的 readonly/Ask mode**。这是为了保留证据工具和引用抽查；提示词仍禁止一切写入。宿主能同时保留 MCP 和只读权限时优先只读。
- 默认继承当前宿主模型。显式模型被拒绝时回退继承并披露；有实时列表时可选同族最近有效项。不得复制 pstack slug、跨宿主套模型或静默换族。
- 仅在需要委派时使用子代理；无子代理能力时主会话查证，说明缺少独立核查的限制，不模拟多角色流程。
- 本地无 PR 路径下，Git、本地 issue/change-request、PRD/tech-spec/review/prototype verdict 都是正式一手来源；`gh`、外部 PR 和外部 MCP 只在真实存在时使用，不是开工前提。

## Step 1：确定 Target 与 Question

target 可以是代码段、接口、模式、阈值、ARCH-CHECK 组 / 规则 ID、feature 或已命名决策。question 可以是设计动机、取舍、回归、事故、失效约束或阈值来源。

指代含糊时结合当前文件、近期改动和对话给出最短范围解释并继续，让用户可纠正。用户问题中自带的假设只是待验证 hypothesis，不是结论。

## Step 2：按风险选择调查深度

- **轻量（默认）**：主会话定位目标代码、相关测试/注释，查询针对性的 Git 历史及直接关联的 ticket/spec。明确原因已有证据时直接回答，不必启动代理或填写七类来源表。
- **标准**：关键原因不明、涉及跨模块取舍时，沿现有证据线索扩展相关来源。一个调查者可以追踪 Git → ticket → spec 的完整证据链；可委派独立问题，不按来源机械拆分。
- **深度**：高风险公共契约、迁移、事故调查、重大历史证据冲突，或用户明确要求全面调查。评估下列七类来源的相关性，按必要角度并行调查，并独立核查承重结论；评估不等于七类都要查询。

建立与问题相称的 code anchor：目标文件/符号、相关记录和关键提交。按需使用 `git blame -L`、有范围的 `git log`、`git log -S/-G` 定位形成当前行为的提交，再用 `git show` 检查相关补丁与说明；不默认扫描文件全历史补丁。最近提交只是线索，不自动代表最初原因。无 Git 历史时披露限制，继续查询其他一手记录。

## Step 3：沿证据扩展，按问题停止

七类来源是检索菜单。优先 Git 和直接关联的本地文档；仅当来源可能回答关键未决问题时扩展，不因存在 MCP 就查询。按需读取 `references/source-playbook.md` 中对应 playbook。

| 类别 | 本地正式来源 | 外部来源示例 | 最擅长回答 |
| --- | --- | --- | --- |
| Source control | Git、代码注释、测试、ADR、CHANGELOG | 真实存在的 PR/review | 实现当时的讨论与变更轨迹 |
| Issue / ticket | 本地 issue、change-request、进度/决策记录 | Linear、Jira、GitHub Issues、GitLab | 产品、业务、合规 forcing function |
| Long-form documents | PRD、tech-spec、feature brief、review、prototype verdict、ADR | Notion、Confluence、Lark Doc | 设计理由、替代方案、共识 |
| Real-time team chat | 无默认本地来源 | Lark、Slack、Discord、Teams | 未落文档的实时讨论 |
| Infrastructure observability | 仓内 runbook/incident 记录 | Datadog、Grafana、New Relic、Splunk | 超时、重试、限流等运行时压力 |
| Error / exception tracking | 仓内错误报告和复盘 | Sentry、Rollbar、Bugsnag | 防御代码对应的异常轨迹 |
| Product analytics warehouse | 仓内数据报告 | Databricks、Snowflake、BigQuery、ClickHouse | 阈值、实验、使用量和迁移依据 |


- 防御性行为只有在事故线索或风险需要时读取 `references/sources/incident-postmortem.md`，不因存在 null guard 就开启事故调查。
- 委派时读取 `references/investigator-prompt.md`，传入原始问题、共同 anchor、负责的问题与来源范围；共享已查证结果避免重复调查。代理只读。
- 深度调查或关键证据存在争议时，使用 `references/synthesizer-prompt.md` 独立核查原始引用；其余由主会话综合。不得通过改写提升置信度或隐藏冲突。
- 记录实际查询过的来源、关键对象和影响结论的空结果/失败。未查询不等于无事实；只披露与当前问题相关的来源缺口。深度调查额外记录七类相关性及选择/跳过理由。
- **停止条件**：影响本次决策的关键问题已有证据、相关冲突已处理、剩余未知及影响已说明。答案明确后不为完成来源清单扩查；找不到历史原因可给出有搜索边界的 Unknown，不无限追查，也不将未解决的关键风险说成已解决。

## Step 4：输出与规划约束

轻量回答保留结论、证据、置信度和未知项。较大调查按需使用 The Question / The Code in Question / What We Found / What We Can Reasonably Infer / Competing Hypotheses / What We Don't Know / Sources Consulted / Confidence Summary；没有竞争假设或推断时不凑章节。

- 全程区分 Direct / Supported / Inferred / Speculative / Unknown；五级是判断纪律，不要求每次填满五栏。
- 修改前置调查按适用性提取 **Preserve / Change / Avoid / Risk**，每条回链证据和置信度。Unknown 只能进入 Risk/待验证，不自动变成 Preserve；历史动机是否仍适用也须单独判断。
- 默认对话返回或由 tech-spec 将必要结论写入 2.1。仅提供 feature-module/slug 不自动归档；调用方明确要求归档（含复杂、可复用调查）时，按 `shared/templates/why-report.md` 写入 `dev/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/research/<topic>-why-YYYY-MM-DD.md`。
- 复用相同 target/question 的历史证据，只检查相关新增记录、反证及约束是否过期；没有变化不重复搜索所有来源。

## 常见失败

- 用当前代码行为替历史作者补动机，或只找支持用户猜测的证据。
- 只看最近提交，漏掉形成当前行为的更早决策。
- 将空搜索当反证，将间接线索升为 Direct，将 Unknown 写成既定约束。
- 因工具可用扩大范围，或为了固定章节、代理数量、来源覆盖继续调查。
