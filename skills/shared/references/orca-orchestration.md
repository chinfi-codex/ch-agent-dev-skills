# Orca 运行入口

Orca 是与 Codex、Claude Code、ZCode、DSH 平级的宿主。Orca 内部路由选择 agent CLI、provider、model、effort；原宿主继续使用原配置和原生派发。实际配置需 dispatch schema 2，Orca host 内含 executor: orchestration、routes、roles；角色为 supervisor、supervisor-review、development、development-escalated，每个角色选择 primary 与有序 fallback。

## 前置条件

从真实 Orca 协调会话运行本入口，保留该会话自己的 ORCA_TERMINAL_HANDLE。Codex desktop 没有此身份时会得到 coordinator_unbound；不能借其他 pane 的 --from，也不能伪造环境变量。先用本机 `orca skills get orchestration` 获取版本匹配指南；本机 1.4.284 采用消息唤醒，不运行后台 check 轮询。

由 delivery.start 创建票工作区和冻结 context；本仓在 Orca 注册后，现有 Git 工作区可通过 worktree show 回读。Orca 只附着已经核验的工作区；本入口不注册 repo、不创建第二份 checkout。未注册返回 workspace_unregistered，目标或来源变化返回 context_mismatch，先由主监督处理再重新验证。

能力 catalog 是路由校验输入，不是模型实际可用或身份可信的证明。每项 route-id 映射 agent-cli/provider/model/efforts，必须精确匹配。Orca 没有独立 --provider 参数；provider 由实际 CLI 模型路由和账户配置确定，不改全局 profile 来冒充单次覆盖。

## 公共命令

在仓库根调用 `python3 skills/shared/scripts/orca_dispatch.py <action>`。所有 action 都要求以下参数，路径应替换为实际绝对路径：

```text
--config <agents-config.md> --catalog <catalog.json>
--context <ticket-context.json> --state <campaign/impl/issue-NNN/orca-state.json>
--worktree <delivery票目录> --primary <主仓目录> --orca-command <Orca可执行文件绝对路径>
```

state 位于本 campaign 内，不能跨票复用。默认角色 development；`--role supervisor` 为协调职责，`--role review` 为独立评审职责，模型配置不会追溯切换当前主会话。

| action | 附加参数与结果 |
| --- | --- |
| plan | 输出绑定和有序路由，不调用 Orca，不创建状态 |
| start | `--spec-file <自包含任务文件>`；可给 `--run <id> --task <id>`，否则逐步创建。先核干净目录、context、能力与工作区，再启动 existing selector |
| observe | 读取当前 dispatch；有唤醒消息时给 `--message-file <消息JSON>`，不后台轮询 |
| next | 仅返回下一条路由计划；旧尝试已证实退出且失败为 model-unavailable、rate-limited、provider-unavailable 才可选 |
| start --retry | 同一 task，使用旧 dispatch 的 retry-of 消费 next 计划；额外要求 spec-file，不跳过前置核验 |
| stop | 请求停止，回执本身不证明退出，需 observe；unknown 继续保留 |
| release | 仅证实退出后请求释放；按回执 next/recovery 处理，不改用 terminal close |

输出为 JSON，ok 为真时退出 0，blocked/unknown 退出 2。启动前保存 operation 意图，部分 run/task 创建、超时、缺 dispatchId 都保留原回执并拒绝重复 start；未知 fallback 也不能再次 retry。不能删除 operation/state 来绕过此限制。当前实现最多三次尝试，fallback 耗尽交主监督处理。

## 模型与验证边界

用户模型意图：监督 Gemini 4 Neon high，备用 GPT 6.2 Astra high；开发 GPT 6.2 Sol high，备用 Grok 4.7 high、DeepSeek Flash max。初始化示例另见模型路由示例文档；实际 CLI ID 和 effort 须按安装环境核验。已查到 Gemini/Grok 目录及 Codex 本机缓存，不代表在线启动通过。DeepSeek max 的单次覆盖尚未验证，不能降级 effort 或修改全局配置。

真实已核验工作区字段为 result.worktree.path/branch/head/repoId/identity.key。当前桌面环境在 run-create 即被 no_active_sender_terminal 拒绝，尚未获得真实 worker launch/session 回执。调度器使用严格的模拟观察契约测试逻辑，未知真实结构返回 unknown；不把模拟 result.worker 的 ready、launch.effective、observation.exited 当作本机 Orca 已证实协议。退出 0 本身不能证明 ready；agentWait 缺失不能证明无等待，有等待也不能触发 fallback。

当前 Orca 原生评审绑定 unsupported，底层会话身份 unknown。配置或本地 JSON、worker 自述不构成 host-verified；不能仅凭 fallback 名单签发 receipt。原生读取矛盾不允许 operator-attested 兜底。

## 交付与证据

Orca worker_done/succeeded 只表示任务执行结果。主监督核验真实 runner、process-check-ticket、活动决策和当前 context 后才调用 delivery.merge；不能直接改票 merged/done。最终提交后先 delivery.rebase 更新 source HEAD/tree，再生成匹配的 runner 证据。feature freeze 后再独立评审、候选复跑、conformance、AC 和交付确认。

保留请求/实际路由、run/task/dispatch、context hash、原始回执及哈希；消息按运行环境及 dispatch 去重，旧完成消息不能推进新尝试。state/operation 仅定位资源，不能自证退出。工作区删除仍由项目清场入口完成，unknown 时保留。模拟测试验证配置到状态的程序路径，不代表真实模型启动或最终身份信任门通过。
