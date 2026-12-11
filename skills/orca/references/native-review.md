# 本地 structured worker 的原生评审证明

## 配置

项目 `dispatch.hosts.orca` 使用 `roles`，四个键为 supervisor、supervisor-review、development、development-escalated。每个角色包含 primary 路由对象与 fallback 有序数组。原四宿主配置不变；顶层 executor=subagent 表示独立执行角色，Orca 实际启动仍走原生 worker-start，不生成静态 agent 文件。

每条路由必须明确：

```yaml
agent-cli: antigravity
model: claude-opus-5-5-high
effort: high
effective-model: claude-opus-5-5
effective-effort: high
```

这是已实测的 Opus high 路由示例，不覆盖用户默认模型。角色模型顺序遵守 SKILL.md。本仓配置将 Opus/Sonnet 显式固定为 high，不再依赖未定义的默认档位；其他仓库未指定时先明确选择并固定。effective 字段来自 Orca 原生启动回执，禁止靠删除后缀等字符串规则猜测；目录存在不证明启动支持。未验证的 DeepSeek max 不得静默降级。配置校验只证明语法；评审阶段会实时核对实际 requested/effective 均属于同一条配置路由。

在冻结票据前完成配置；不要为已冻结的候选修改配置哈希。调用 `dispatch_config.py validate/resolve --host orca`，不调用 render。Orca 运行能力以本机 guide 为准。

## 派发前绑定

从 shared/scripts 执行（路径按实际安装位置解析）：

```text
python3 -I orca_review.py scope --candidate <candidate.json> --round <评审轮次> --worktree <集成工作区> [--review-scope incremental --incremental-base <上轮candidate>]
```

将输出的唯一 `AGENT_DEV_REVIEW_SCOPE:` 行原样加入评审 task spec。scope 固定 role、feature、head、tree、base、轮次、工作区。正文仍须给全部票、验收计划与 /ai-review 指引。角色由原生 Task 的派发契约证明，不冒充 Antigravity 自带角色元数据。

使用本机官方 worker-start 创建独立评审者。保存真实 run/task/dispatch/session 及 launch requested/effective；不以任务标题或本地JSON声明代替原生回读。

## worker 回报

报告写完且内容固定后执行：

```text
python3 -I orca_review.py result --candidate <candidate.json> --round <同一轮次> --report <feature-review[-rN].md> [--review-scope incremental --incremental-base <上轮candidate>]
```

worker 将输出的唯一 `AGENT_DEV_REVIEW_RESULT:` 行放入原生 worker_done 的 body（使用 body-file，不改变正文）。该行绑定报告哈希和 feature receipt 的 context digest。失败仍如实回报失败，不为了取回执改为 succeeded。评审结果有阻塞问题也应在报告中如实列出，项目门禁决定是否可交付。

reviewer 身份使用 host=orca、agent=supervisor-review、role=review、session=真实Orca结构化session ID、dispatch_id=真实ctx ID；model/effort 为原生 effective。agent-cli 单独由原生回执确认。Orca session 不声称是 Antigravity conversation UUID。

协调者收到完成后使用现有 review_receipt.py create-feature。write_review_binding 在 Orca 路径仅回读 worker 自己已提交的结果；不代 worker 写证明。校验原生 Task/Dispatch、完成来源、配置路由、工作区、候选和报告绑定，并明确 proof_source=orca-local-structured-dispatch。任何字段矛盾或原生不可用均拒绝，不能走 operator-attested 兜底。

此路径只支持本地 structured worker 的 feature 评审。终端、远端、普通 agent launch 和旧票级评审没有足够证据时拒绝。释放后原生 worker-show/task-list 仍须可读；清理前通过资源观察确认没有会话占用工作区，done 不等于进程退出。

本仓 dev/agents-config.md 保留原 Codex 角色，新增 Orca 角色及完整备用顺序。Gemini/Opus 的规范化已实测；其他路由为预期配置，正式启动必须核对原生 effective，不符即拒绝。DeepSeek max 当前仍是能力未验证的末位备用，不能把配置存在视为可用。
