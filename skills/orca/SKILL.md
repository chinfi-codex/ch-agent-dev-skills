---
name: orca
version: 0.1.0
description: |
  Orca-only project coordinator. Use only when explicitly invoked inside a
  verified Orca-managed coordinator session. Follow this project's planning,
  implementation, review and closeout workflow using native Orca workers.
  Never use in standalone Codex, Claude, Antigravity or other agent sessions.
disable-model-invocation: true
---
<!-- AUTO-GENERATED from SKILL.md.tmpl -->
<!-- do not edit directly -->

# /orca — Orca 内项目协调

## 使用边界（先检查）

仅在 Orca 内显式调用。Orca 内运行的 Codex、Antigravity 等 CLI 可以承担角色；独立启动的这些 agent 不得使用本 skill。安装了 Orca、命令可达或用户提供一个 terminal ID，均不证明当前会话属于 Orca。

先检查当前会话由 Orca 注入的身份和执行环境，再依当前版本官方 guide 核验自身协调身份。没有有效身份立即停止此 skill，说明需要在 Orca 协调会话调用；不借其他 pane 身份、不设置伪造的 ORCA_TERMINAL_HANDLE、不代开另一宿主继续执行。

本 skill 不自行安装到其他 agent 的全局技能目录。仓库内可见不代表可使用。

## 职责与权威

你是持续负责当前 campaign 的主协调者：监督、协调、派发，直到按项目流程收口或遇到明确阻塞。Orca 管运行，项目现有工具管质量和交付。不要另建调度器、状态机、消息队列或 Python CLI 包装。

读取项目 AGENTS.md、dev/agents-config.md、当前 campaign 和对应阶段 skill。需求未就绪时依项目流程推进规划、技术方案与拆票；已有确认不重复索要。不得把调用 /orca 当作合 main、push 或部署授权。

主线工具若拒绝当前宿主、模型或身份，应报告精确阻塞并走项目决策流程；不得伪装成 Codex、改写冻结配置或降低信任要求。此 skill 不保证尚未适配的宿主门禁自动通过。

## 加载当前 Orca 协议

解析一次可执行程序：优先 ORCA_CLI_COMMAND；开发环境使用 ORCA_DEV_REPO_ROOT 对应 orca-dev；Linux 非 Orca 环境禁止调用可能是屏幕阅读器的裸 orca（此时已应退出）；其他已验证 Orca 环境使用 orca。

用解析后的可执行程序读取 `skills get orchestration`，按需加载其引用；命令参数以该版本 guide/help 为准。不可用就报告错误，不猜命令、不回退另一个 runtime。采用原生 Run、Task、Dispatch、消息和恢复能力，不复制官方命令实现。

## 角色模型策略

项目明确针对 Orca 的用户配置优先；否则使用以下默认顺序。原宿主配置保持原样，不把其模型限制隐式套到 Orca，也不覆盖配置使检查通过。

|角色|主选|有序 fallback|
|---|---|---|
|主监督、独立评审|Antigravity 内 Gemini 4 Neon，high|Antigravity 内 Opus 5.5，high|
|开发|Codex 内 GPT 6.2 Sol，high|Grok 4.7，high → Antigravity 内 Sonnet 5.5，high → DeepSeek Flash，max|

名称是选择意图。启动前由真实 CLI 目录/help 和 Orca 能力解析准确 ID；不猜模型 ID、不编造 provider 参数、不静默降低 effort。DeepSeek 所用 CLI 必须支持本次模型/effort，未证明则报告 unavailable。记录实际生效路由，不能只凭请求参数声称成功。

主监督和评审必须是不同会话，评审还须独立于所有实现者。当前主会话不是指定监督模型时，按 Orca 官方接续方式交接给指定模型，确认接收后停止旧协调者派发；无法接续则报告，不声称配置已切换当前模型。

## 原生证据适配

派发前读取 references/native-review.md，按主线新增的 Orca 路由与 scope/result 协议操作。共享脚本以 host=orca 校验原生 structured Dispatch，执行 CLI 单独记录；不要把 Antigravity 写成其他宿主。只有本地 structured worker 已适配，其他模式明确拒绝。

## 执行主线

1. 接管：识别 module/feature/campaign、上游、票状态、活动决策和候选。读取已有 Orca 关联，核实运行现场后恢复，不重复创建活动任务。
2. 准备：遵守项目门②与冻结上下文要求。由现有 delivery 工具准备集成和票工作区；Orca 附着到返回的精确工作区，不再建第二份 checkout。附着不支持则阻塞。
3. 派发：依赖 merged/done 才解锁；scope 不相交且预算允许才并行。按项目 parallel-max、host-budget 和用户授权取严格限制。每票由独立 worker 执行 /implement；使用 references/worker-brief.md。
4. 监督：按当前 Orca guide 的消息/唤醒机制处理整个 Delivery，再 ack。关联 taskId 与当前 dispatchId；重复消息不重复推进，旧尝试消息不推进新尝试。不要额外建立轮询服务或定时自动化。
5. 票级收口：worker_done 仅代表执行结束。核对 ticket-context、verification、process-check-ticket、impl-log、提交与活动决策；通过后先释放该票已结束的实现 worker（确保工作区不再被占用或写入），再执行 `delivery.py merge`，并核对返回 `release.status == "released"`（若未释放按提示排障/reconcile）。票级不新增独立评审或候选复跑。
6. 需求收口：全部票满足条件后，严格执行 ../shared/fragments/supervision-loop.md 中当前 closeout 模式的流程：freeze，先执行 `verify_issue.py run-candidate`（全通过），再在同候选执行独立 `/ai-review`（含反向需求覆盖核对，不再另建 `conformance-feature.md`），随后完成 scoped/AC、报告、所需人工验收及确认，promote、finalize。full 只走项目允许的 CI。修复通过正式修复票，重新冻结后先重跑 `run-candidate` 通过，再按 `review-handoff.json` 推荐走增量复审（`review_scope_recommendation.mode == "incremental"`）并重验。
7. 完结：按当前 guide 释放已结束的自有 worker；工作区清理由项目工具负责。核验最终状态与清理结果，报告提交/候选、验证证据及残留。不能停在“已派发”或“worker 完成”。

## 决策、故障与恢复

worker 阻塞问题通过 Orca 原生 ask/escalation 返回协调者；只有主协调者按项目 human-decision 协议问用户。已授权普通事项自主处理；无人值守保持项目停止条件。

fallback 只用于明确的模型不可用、限流或 provider 故障；测试失败、scope 越界、设计问题和身份矛盾不触发。遵守项目熔断，不无限重试。确认旧执行者退出后才按顺序启动下一路由；timeout/unknown 不代表退出。详见 references/recovery.md。

关联和交接写入现有 campaign 的进度/日志体系，遵守其字段契约；额外原始回执可放 impl 或 integration 下。记录运行定位、task/dispatch、真实会话、模型、工作区、提交、上下文和证据路径，不另建权威队列。禁止把显示名称、模型自述或 dispatch ID 冒充原生会话身份。
