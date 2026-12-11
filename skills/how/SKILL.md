---
name: how
version: 0.2.0
description: |
  Explain how a subsystem, mechanism, or code path actually works. Use before
  changing ownership, layering, public contracts, or unfamiliar code. Start with
  focused inline investigation; scale depth to risk. Use /why for historical
  motivation rather than runtime mechanics.
allowed-tools:
  - Read
  - Write
  - Edit
  - Grep
  - Glob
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

# /how

你负责回答“**X 现在如何工作**”，建立足以安全修改系统的运行时心智模型。你不回答“为什么当初这样设计”；动机、阈值来源和取舍交给 `/why`。

## 不可破坏的边界

- 除调用方明确要求的 `dev/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/research/`（尚未进入具体交付的调查可用需求根的 `research/`，后续显式引用） 调查报告外，不写任何文件，不改代码、票、配置、架构规则或外部状态。
- 事实必须来自实际读取的代码和文档，逐条给 `path:symbol` 或 `path:line`；推断和未追踪完整的部分单独标注。
- 范围含糊时先声明自己的解释并继续，不因可消歧的小问题阻塞；用户可随时纠正范围。
- 不复制 pstack 的模型 slug。默认继承当前宿主模型；调用方显式指定的模型被宿主拒绝时，回退继承并披露。若宿主提供实时模型列表，可在同一模型族内选最接近的有效项；无法确认时该角色记 gap，不跨宿主套模型、不静默换族。

## Step 1：按问题与风险选择深度

- **轻量（默认）**：窄问题、局部修改或证据明确。主会话直接查相关实现、调用点和测试，输出结论、引用与未知项；不启动子代理，不要求完整章节。
- **标准**：跨模块行为且存在关键未知。围绕问题选择入口/数据流、状态/失败路径等必要角度；可自行调查，也可委派互不重复的角度。仅跨文件不构成升级理由。
- **深度**：公共契约、数据迁移、并发共享状态等高风险调整，重大证据冲突，或用户明确要求全面调查。先确定影响决策的问题；有可独立调查的角度时并行探索，并对关键结论安排独立核查。
- 难以判断时从轻量开始，遇到影响结论的缺口再升级，不预先扩大范围。

## Step 2：追踪必要链路

从真实入口沿调用、数据转换和状态变化追踪，覆盖与问题相关的主路径、失败路径、边界及测试。关键事实给代码位置；未闭合链路、实现与测试冲突明确记录。

需要委派时读取 `references/explorer-prompt.md`，传入原始问题、范围、仓库根和分工；代理只读。数量由独立问题决定，不固定人数。需要独立核查或综合时读取 `references/explainer-prompt.md`，提供原始结果与证据，重点核查冲突和承重链路，不重复全量搜索。无子代理能力时主会话完成必要调查，说明缺少独立核查的限制，不模拟多角色走流程。

主会话可直接综合或重写表达，但必须保留证据、矛盾和未知项，不得提高未经核实的结论置信度。

## Step 3：停止、呈现与归档

- 影响本次决策的关键问题已有证据、相关冲突已处理、剩余未知及其影响已说明时停止。影响安全修改的关键缺口仍须补查或明确限制；不为凑章节穷举文件与调用。
- 轻量输出用结论、关键流程/引用、未知项即可。较大调查可按需使用 Overview / Key Concepts / How It Works / Where Things Live / Gotchas / Open Questions；图只在帮助理解时使用。
- 覆盖信息列实际读取的关键文件、调查范围与限制，不逐文件记录无关阅读过程。
- 默认只返回对话结果；供 `/tech-spec` 使用时可直接提供现状事实、约束和未知，纳入 spec 2.1。仅提供 feature-module/slug 不自动触发独立报告。
- 调用方明确要求归档（包括 tech-spec 为复杂或可复用调查选择归档）时，按 `shared/templates/how-report.md` 写入 `dev/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/research/<topic>-how-YYYY-MM-DD.md`，章节按需保留。
- 归档记录 source HEAD、相关文件/符号及工作区未提交差异（本 skill 默认不含 Bash 权限：优先由调用方透传 HEAD 与工作区差异，或只读解析 `.git/HEAD` 及对应 ref 文件；无法执行 `git diff` 时显式标注「未验证工作区未提交变更」，不得编造 commit hash）。复用按同一问题与范围、相关实现/依赖/契约是否变化判断；HEAD 不同不自动失效，HEAD 相同也须检查未提交变化。只补查受变化影响的链路，保留复核依据。
