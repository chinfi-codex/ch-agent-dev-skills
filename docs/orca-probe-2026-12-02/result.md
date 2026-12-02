# Orca 原生编排接口探测结论（2026-12-02）

## 1. 探测摘要与合规声明

- **协调者身份**：使用本会话原生 Orca caller 身份（`orca_session_id:49029d98-42ba-4f1f-8603-6a628115a783`，`live: true`，未伪造 `--from`）。
- **独立探测 Run**：`run_e1f3d9ee1a2d`（`objective: "orca-native-probe-20261202"`）。
- **启动参数**：`orca orchestration worker-start --environment local --run run_e1f3d9ee1a2d --spec-file /tmp/orca-native-probe-20261202/worker_spec.txt --worktree current --agent antigravity --model claude-opus-5-5-high --effort high --task-title "probe-child-ok" --json --full`。
- **执行与唤醒结果**：
  - `taskId`: `task_e97ecdf5c313`，`dispatchId`: `ctx_265b05c0602b`，`state: "ready"`，退出码 `0`。
  - 启动完成后立即结束回合，**未轮询**；由 Orca 按官方唤醒协议主动投递 `worker_done` 消息（`msg_25b4ae9c1699`，`outcome: "succeeded"`，正文 `PROBE_CHILD_OK`）。
  - 经 `worker-read --full` 核验：worker 仅执行了 1 条注入协议的 `orca orchestration send --type worker_done` 命令并回复 `PROBE_CHILD_OK`，未调用任何其他工具、未读写项目文件。
- **清理状态**：已按官方协议调用 `orca orchestration worker-release --dispatch ctx_265b05c0602b --environment local --json --full`，回执 `state: "released"`、`processAction: "closed_agent_terminal"`、`archive: {"source":"transcript","status":"captured"}`；释放后 `worker-show --full` 确认 `observation.status: "exited"`、`addressable: false`，`orca agent show` 确认 `places: []`。
- **工作区零改动**：仅使用官方 `orca --help` / `orca agent-context` / `orca skills get orchestration` 声明接口，未猜测 RPC、未读取密钥，未修改项目文件、配置或 Git。

---

## 2. 证据清单（已脱敏）

位于 `/tmp/orca-native-probe-20261202/`：

1. `01_run_create.json`：`orchestration run-create --json --full` 回执
2. `worker_spec.txt`：传给 `--spec-file` 的任务描述
3. `02_worker_start_full.json`：`orchestration worker-start --json --full` 完整启动回执
4. `03_wakeup_message.txt`：Orca 原生唤醒投递的 `worker_done` 消息全文
5. `04_worker_show_pre_release_full.json`：释放前 `orchestration worker-show --json --full` 完整回执
6. `05_supporting_reads_pre_release.json`：释放前 `dispatch-show`、`task-list`、`run-show`、`inbox`、`agent show` 与 `worker-read` 摘要
7. `06_worker_release_full.json`：`orchestration worker-release --json --full` 清理回执
8. `07_worker_show_post_release_full.json`：释放后 `orchestration worker-show --json --full` 完整回执
9. `08_post_release_checks.json`：释放后 `worker-list` 与 `agent show` 核验

---

## 3. 核心能力核对结论

### 3.1 实际 `model` / `effort`

- **结论：支持在 `worker-start --full` 和 `worker-show --full` 中读回 Orca 解析后的 `requested` 与 `effective`（含 `model` 与 `effort`），但 `projection.provider` 仅含 `model` 不含 `effort` 且释放后置空。**
- **实测字段与行为**：
  1. `worker-start --full` 的 `result.launch` 与 `worker-show --full` 的 `result.worker.startOptions.launch` 均完整记录：
     - `requested`: `{"agent": "antigravity", "model": "claude-opus-5-5-high", "effort": "high"}`
     - `effective`: `{"agent": "antigravity", "model": "claude-opus-5-5", "effort": "high"}`
     - **归一化现象**：传入 `--model claude-opus-5-5-high --effort high` 时，Orca 自动将 `effective.model` 规范化为 `"claude-opus-5-5"` 并保留 `effective.effort: "high"`。
  2. `worker-show --full` / `worker-list --full` / `worker-read --full` 中的 `projection.provider`：
     - 释放前（`liveness.verdict: "live"`）：`{"id": "antigravity", "model": "claude-opus-5-5"}`（**无 `effort` 字段**）。
     - 释放后（`liveness.verdict: "exited"`）：`projection.provider` 变为 `null`，而 `worker.startOptions.launch`（含 `requested`/`effective` 与 `effort`）仍持久化保留。
  3. 官方帮助文档说明边界（`worker-start --help`）：对于远端服务器拥有的 worker（`--on <server>`），本地 Orca 不保存其 `startOptions`（重试远端 dispatch 仅保留 `--agent`，不保留 `--model`/`--effort`）。

### 3.2 底层会话 ID

- **结论：明确暴露 Orca 编排句柄、Orca 结构化会话 ID（`orcaSessionId`）、paneKey、资源 ID 及转录源 ID；但未暴露 Antigravity 自身独立的内部 conversation UUID。**
- **实测字段对照**：
  - 编排 worker 句柄：`structworker_ad85ff1c-0e30-41bb-be5b-4914edf5f324`
    - 出现于：`worker-start` 的 `effects[kind=terminal].id`；`worker-show` 的 `dispatch.assigneeHandle`、`worker.agentTerminalHandle`、`terminalResource.terminalHandle`。
  - Orca 结构化会话 ID（`orcaSessionId`）：`cfc6737e-091b-48f0-8f5e-73b7d1b366db`
    - 出现于：`worker-start` 的 `effects[kind=terminal].sessionId`；`worker-show` 的 `worker.effects[].sessionId`、`worker.residualResources[].sessionId`、`dispatch.processIncarnation`（`"structured:cfc6737e-..."`）、`terminalResource.endpointIncarnation`、`dispatch.assigneePaneKey`（`"structured-agent-session-cfc6737e-...:e8f03d59-..."`）。
    - 可直接用于 `orca agent show --id orca_session_id:cfc6737e-091b-48f0-8f5e-73b7d1b366db`。
  - `dispatch-show --full` 额外直接暴露顶层字段：
    - `dispatch.assignee_orca_session_id`: `"cfc6737e-091b-48f0-8f5e-73b7d1b366db"`
    - `dispatch.creator_orca_session_id`: `"49029d98-42ba-4f1f-8603-6a628115a783"`
    - （对比：`worker-show --full` 的 `dispatch` 对象不包含这两个显式字段，需从 `effects[].sessionId` 或 `processIncarnation` 提取。）
  - 其他关联 ID：
    - `terminalResource.id`: `"wtr_e586f12f4d65"`
    - `worker-read` 的 `sourceIdentity`: `"qconzi2ObvOtDNZHenS2QbAK1tt5W9ZO"`，消息 ID 前缀形如 `legacy:antigravity:cfc6737e-...:item:...`。
  - **重要区分**：协调者自身本会话的 Antigravity `Conversation ID` 为 `a2e7a2b4-...`，而 Orca `orcaSessionId` 为 `49029d98-...`，证明 Orca 暴露的 `sessionId` 是 **Orca 分配的会话 UUID**，并不等同于 Antigravity 引擎内部的 conversation UUID。

### 3.3 角色（Role）

- **结论：仅存在 Orca 系统内置的固定拓扑/资源角色，无用户可配置的业务角色字段。**
- **实测字段**：
  - `worker-start` / `worker-show` 的 `effects[].role`: `"agent"`（资源角色）
  - `worker-show` / `worker-list` / `worker-read` 的 `projection.role`: `"worker"`（编排角色）
  - `worker-read` 的 `transcript.messages[0].from.senders[0].relation`: `"coordinator"`
- **CLI Schema 核查（`orca agent-context --json` 及 `orchestration --help`）**：`run-create`、`task-create`、`worker-start`、`dispatch` 均**没有 `--role` 参数**，无法原生写入自定义业务角色（如 `implementer`、`reviewer`、`auditor`）。

### 3.4 候选绑定（Candidate Binding）

- **结论：编排对象（Run / Task / Dispatch / Worker）上不存在原生的“候选绑定”（candidate binding / commit / PR / review candidate）字段或参数。**
- **实际存在的原生绑定字段仅限于**：
  1. 编排拓扑与消息链路：`runId`、`taskId`、`--parent <task_id>`、`--deps <json_array>`、`--retry-of <dispatch_id>`、`creatorDispatchId`、`followUpOf`、`--for <message_id>`、`--item <n>`（bot item 绑定），以及 `dispatch-show` 中可见但无 CLI 写入入口的 `origin_ref`（实测 `null`）。
  2. Worktree 级别（非 Task/Dispatch 级别）的外部引用：`orca worktree set`（`--issue`/`--pr`/`--linear-issue`/`--gitlab-issue`/`--gitlab-mr`）及 `orca reference add/list/remove/find`（绑定到 worktree，而不是单次 worker dispatch）。

### 3.5 可写回读 Metadata 能力

- **结论：不存在通用的自定义 KV / JSON `metadata`、`labels` 或 `tags` 读写接口；仅存在若干受限的文本/结构化载体字段。**
- **经 `orca agent-context --json`（全部 419 条命令）与实测回执核对，原生可写且可回读的字段如下**：

| 作用域 | 写入接口与参数 | 回读接口与字段 | 限制与备注 |
| --- | --- | --- | --- |
| Run | `run-create --objective <text>` | `run-show --full` -> `run.objective` | 仅创建时可写，无 `run-update` |
| Task | `task-create` / `worker-start`：`--task-title`、`--spec`/`--spec-file`、`--deps`、`--parent`；`task-create` 另支持 `--display-name` | `task-list --full` -> `task_title`、`display_name`、`spec`、`deps`、`parent_id` | `--worktree current` 时 `worker-start` 明确拒绝 `--display-name` 和 `--comment`（视作新 worktree 创建参数）；但 `--task-title` 自动同步为 `display_name` 与 chat `title`（实测均为 `"probe-child-ok"`） |
| Task（结束后） | `task-update --id <task_id> --status <status> --result <text>`（或 worker 的 `worker_done`） | `task-list --full` -> `task.result` | 正常 `worker_done` 会由 Orca 写入固定 JSON（含 `provenance`/`outcome`/`subject`/`body`/`filesModified`/`reportPath`） |
| Dispatch（进行中） | `task-update --note <text>` / `--note-file`（仅活跃 worker 可写） | `worker-show --full` -> `dispatch.progressNote` / `progressUpdatedAt`；`dispatch-show --full` -> `dispatch.progress_note` | 限制 `<= 500` 字符、仅 active worker 可写、不唤醒协调者 |
| Message | `orchestration send`：`--subject`、`--body`、`--payload <json>`、`--phase`、`--files-modified`、`--report-path`、`--thread-id` | `orchestration inbox --full` -> `message.payload` / `subject` / `body` | 属于消息级记录，不回写到 `worker-show` |
| Worktree / Chat | `worktree set --comment` / `--display-name` / `--workspace-status`；`reference add`；`chat rename` | `worktree show`、`reference list`、`agent show` | 绑定在 worktree 或 chat 层，而非 Dispatch/Task 元数据 |

---

## 4. 未验证项（显式列出）

1. **Antigravity 底层模型与 effort 实际生效性**：本次证实了 Orca `worker-start` / `worker-show` 记录 `effective: {agent: "antigravity", model: "claude-opus-5-5", effort: "high"}` 且 `projection.provider` 在运行中为 `{id: "antigravity", model: "claude-opus-5-5"}`，但未在 worker 内探查底层模型 API 实际计费/推理参数，也未验证 `worker-read` 是否在任何模式下输出单轮模型或 `reasoning_effort` 遥测。
2. **远端 paired server（`--on <server>`）与非 structured（终端 PTY 模式）worker**：本次仅验证本地 `structured`（chat）模式；未验证远端托管 worker 在 `worker-show --full` 中的 `startOptions`、`sessionId` 及 `projection.provider` 表现，也未验证 `claude` / `codex` 等其他 agent。
3. **新建 worktree（`new-child` / `new-top-level`）时的 `--display-name` / `--comment` 行为**：仅依据 `worker-start --help` 确认 `--worktree current` 拒绝这两个参数，未创建新 worktree 实测其落盘位置。
4. **`task-update --note` 活跃写入回读**：因探测任务要求子 worker 除 `worker_done` 外不调用任何其他工具，未实测 worker 运行中调用 `task-update --note` 后 `dispatch.progressNote` 的回读表现（仅确认 schema 字段存在）。
5. **`orchestration send --payload <json>` 与 `worker_done --files-modified / --report-path` 的透传细节**：未实测在 `worker_done` 中附带自定义 `--payload` JSON 键时，Orca 会原样保留在 `inbox.messages[].payload` 还是裁剪，以及是否同步进 `task.result`。
6. **释放后 `worker-read` 归档回读与 `send --to dispatch:<id>` 续跑复用**：释放时已确认 `archive: {source: "transcript", status: "captured"}`，未再执行释放后的 `worker-read` 或续跑 `send`（避免重新拉起已清理的 worker）。
7. **非 `orchestration` 层的 `worktree set` / `chat rename` 写入实测**：为严格遵守“不修改项目/工作区配置”的约束，未对当前 worktree 执行任何 `worktree set` 或 `reference add` 写操作。
