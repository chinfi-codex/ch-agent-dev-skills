# ARCH-CHECK 规则与检查（v1）

> 配套脚本：`shared/scripts/arch_check.py`；严格 schema：`shared/references/arch-check.schema.json`。
> 原则：**只报告、不改业务代码**；写入操作仅限 `init` 创建规则骨架（仅在 `docs/ARCHITECTURE.md` 缺失时顺带生成初稿）、按需 `render write` 重建架构初稿，以及 `install-hook` 写入 `.git/hooks/pre-push`。

## 模型

- `docs/ARCH-CHECK.json` 是架构依赖边界的唯一机器规范：分层、路径组、禁止依赖方向、禁止循环、禁止调用与组生命周期（`lifecycle`）。
- `docs/ARCHITECTURE.md` 为**可直接手工编辑**的简洁 Markdown 架构说明（允许自由维护，不再与 `docs/ARCH-CHECK.json` 强绑定字节比对）：`arch_check.py render write` 仅作为按需生成初稿/骨架的辅助命令；`render check` 为非阻塞 no-op（始终返回通过，不因文档格式漂移阻断收口）。
- `docs/GLOSSARY.md` 继续登记 feature-module 归属与项目术语；`docs/ARCHITECTURE.md` 按需链接，不复制术语表。
- 旧 `docs/architecture/*.json` 不再读取；`arch_check.py` 只输出 INFO 提示删除。
- `init` 创建 `docs/ARCH-CHECK.json` 空规则骨架；若 `docs/ARCHITECTURE.md` 不存在则顺带生成初始骨架，已存在则跳过保留、不覆盖手写文档（若 `docs/ARCH-CHECK.json` 已存在则拒绝覆盖）。规则变更由恰好一张承接票落盘 `docs/ARCH-CHECK.json`，并按需同步维护 `docs/ARCHITECTURE.md`。

## 规则文件

```json
{
  "schema": "agent-dev.arch-check/v1",
  "version": 1,
  "language": "python",
  "source_roots": ["."],
  "architecture": {
    "title": "项目架构",
    "summary": "上层可调用下层，下层不得反向依赖上层。",
    "layers": [
      {"name": "presentation", "description": "HTTP/UI", "may_depend_on": ["domain"]},
      {"name": "domain", "description": "业务", "may_depend_on": ["data"]},
      {"name": "data", "description": "存储", "may_depend_on": []}
    ],
    "placement": ["新增 controller 放 app/controllers/。"],
    "overview": {
      "project": {"name": "示例服务", "repository": "git@example.com:team/demo.git", "team": "平台组", "updated": "2026-11-19"},
      "structure": "demo/\n  app/\n    controllers/   HTTP 入口\n    services/      业务逻辑\n    model/         存储模型\n  tests/",
      "diagram": "flowchart LR\n  Client --> API[controllers]\n  API --> Service[services]\n  Service --> DB[(model)]",
      "components": [
        {"name": "API", "description": "HTTP 入口与鉴权", "technologies": ["Python", "Flask"], "deployment": "容器"}
      ],
      "data_stores": [
        {"name": "主库", "type": "PostgreSQL", "purpose": "业务数据", "keys": ["users", "orders"]}
      ],
      "integrations": [
        {"name": "支付网关", "purpose": "收款与退款", "method": "REST API"}
      ],
      "deployment": {"cloud": "阿里云", "services": ["ACK"], "ci_cd": "GitLab CI", "monitoring": "Prometheus + Grafana"},
      "security": {"authentication": "OIDC", "authorization": "RBAC", "encryption": "TLS + 静态加密", "practices": ["密钥不入库"]},
      "development": {"setup": "make dev", "test_frameworks": ["pytest"], "quality_tools": ["ruff", "mypy"]},
      "roadmap": ["拆分报表服务", "迁移到托管消息队列"]
    }
  },
  "groups": [
    {"id": "controller", "paths": ["app/controllers/**"], "layer": "presentation", "description": "HTTP handlers"},
    {"id": "service", "paths": ["app/services/**"], "layer": "domain", "description": "业务逻辑"},
    {"id": "model", "paths": ["app/model/**"], "layer": "data", "description": "存储模型"}
  ],
  "rules": {
    "forbidden": [
      {"id": "model-no-upward", "severity": "error",
       "from": ["model"], "to": ["controller", "service"],
       "comment": "Step 1: find the upward imports in app/model.\nStep 2: move shared types down or invert the dependency."}
    ],
    "cycles": [
      {"id": "no-cycles", "severity": "error", "groups": ["controller", "service", "model"],
       "comment": "Step 1: trace the A->B and B->A edges.\nStep 2: sink shared types into a lower layer."}
    ],
    "banned_calls": [
      {"id": "no-shell", "severity": "warn", "from": ["service"], "calls": ["subprocess.*", "os.system"],
       "comment": "Step 1: find the raw call.\nStep 2: use the shared runner."}
    ],
    "methods": [
      {"id": "max-params", "severity": "error", "max_params": 5, "exclude": ["tests/**"],
       "count_varargs": false,
       "comment": "Step 1: find the method.\nStep 2: collapse params into a request object."}
    ],
    "types": [
      {"id": "max-class-lines", "severity": "warn", "max_lines": 900, "exclude": ["tests/**"],
       "comment": "Step 1: find the class.\nStep 2: split by responsibility."}
    ],
    "comments": [
      {"id": "no-junk-comments", "severity": "warn",
       "kinds": ["commented_code", "placeholder", "long_line", "long_docstring"],
       "max_lines": 2, "max_docstring_lines": 6, "exclude": [], "allow": [],
       "comment": "Step 1: delete or restore the comment.\nStep 2: keep only WHY."}
    ],
    "duplication": [
      {"id": "max-duplication", "severity": "warn", "max_rate": 10, "min_lines": 10, "exclude": ["tests/**"],
       "comment": "Step 1: locate the duplicate block.\nStep 2: extract a shared function."}
    ]
  }
}
```

## 架构总览字段（可选，仅 `render write` 使用）

`architecture.overview` 为可选结构（仅在显式调用 `arch_check.py render write` 生成草稿时使用）；日常可直接手工编辑 `docs/ARCHITECTURE.md`，不再要求把 11 节文档塞进 JSON。

| 节 | 字段 | 内容 |
| --- | --- | --- |
| 1 项目结构 | `overview.structure` | 仓库目录树（展开到 2–3 层子目录与关键文件）与各目录职责，纯文本 |
| 2 高层系统图 | `overview.diagram` | Mermaid 源，`flowchart` / `graph` 等 |
| 3 核心组件 | `overview.components[]` | `name` / `description` / `technologies` / `deployment` |
| 4 数据存储 | `overview.data_stores[]` | `name` / `type` / `purpose` / `keys` |
| 5 外部集成 | `overview.integrations[]` | `name` / `purpose` / `method` |
| 6 部署与基础设施 | `overview.deployment` | `cloud` / `services` / `ci_cd` / `monitoring` |
| 7 安全 | `overview.security` | `authentication` / `authorization` / `encryption` / `practices` |
| 8 开发与测试环境 | `overview.development` | `setup` / `test_frameworks` / `quality_tools` |
| 9 演进与技术债 | `overview.roadmap[]` | 已确认的演进项与技术债 |
| 10 项目标识 | `overview.project` | `name` / `repository` / `team` / `updated`（`YYYY-MM-DD`） |
| 11 术语与缩写 | — | 固定指向 `docs/GLOSSARY.md`，不复制 |
| 不适用说明 | `overview.notes.<节名>` | 该节无对应对象时写“不适用”及理由，替代“未登记”占位 |

`notes` 的键与节字段同名：`structure` / `diagram` / `components` / `data_stores` / `integrations` / `deployment` / `security` / `development` / `roadmap` / `project`。`structure` 必须按真实目录展开到 2–3 层子目录与关键文件，只列顶层目录视为未完成；补全时用目录清单核对，不凭记忆。`structure` 与 `diagram` 内不得含三反引号；其余字段只写现行事实，不写候选方案、历史迁移过程或逐票实现细节。没有该类对象时必须在对应 `notes` 写明理由，不得留“未登记”或删节。

规则要求：

- 每条规则必须有唯一 `id`、`severity`（`error` / `warn`）和含 `Step 1` / `Step 2` 的 `comment`。
- `groups` 的 `layer` 必须在 `architecture.layers` 中存在；`from` / `to` / `cycles.groups` 只能引用已登记组。
- `paths` / `exclude` 是仓库相对 glob；禁止绝对路径、`..`、反斜杠。
- `source_roots` 是 Python import 的根；`["."]` 表示仓库根，`["src"]` 表示从 `src/` 开始解析。
- 规则变更必须进 tech-spec 3.2 和承接票 `declared-scope`；放宽或删除规则要说明理由。

## 检查项

| 类别 | 判定 | 说明 |
| --- | --- | --- |
| `forbidden` | 组 A 的文件 import 组 B 的文件 | 解析 `ast.Import` / `ast.ImportFrom`，只判仓库内部模块；未解析 import 记 INFO |
| `cycles` | 组级依赖图有环 | 输出环路径与示例 `file:line`；每个环只报一次 |
| `banned_calls` | `ast.Call` 的限定名匹配 `calls` 通配 | 支持 `import x as y`、`from x import y as z` 别名 |
| `methods` / `types` / `comments` / `duplication` | 代码风格与重复度交由仓库原生 Linter（ruff / eslint 等） | `arch_check.py` 聚焦结构依赖边界；若配置了非空该类规则，检查时输出显式 `WARN` 提示未在内置引擎执行 |
| `lifecycle`（组级可选字段） | `deprecated` 跨组 import 报 `error`；`frozen` 跨组 import 报 `warn`（配合 `--base <rev>` 时新增文件报 `error`、改旧文件报 `warn`）；`removed` 路径复活任何源码文件报 `error`（语言无关） | `group` 可选 `lifecycle`（`active\|frozen\|deprecated\|removed`）、`replaced_by`、`allow_importers`、`tombstone_reason` |

## 门禁与豁免

- `arch_check.py check`：0 无 error，1 有 error（`--strict` 时 warn 也算），2 规则 / 输入错误。
- feature `freeze / check` 从 candidate commit 读取 `docs/ARCH-CHECK.json` 并运行 AST 依赖检查，将 `rules` 与 `rules_sha256` 写入 `candidate.json`（冻结后规则变更即 FAIL）；`docs/ARCHITECTURE.md` 允许直接手工维护，`render check` 为非阻塞 no-op，不阻断收口（明显失真由 `/ai-review` 语义核查）。
- 本地 pre-push hook 由 `install-hook` 安装，检查 `HEAD`；无规则文件时跳过。可用 `--no-verify` 绕过，但 candidate 门仍会拦截。
- 误报处理：优先加 `exclude` / `allow` 或把规则降为 `warn`；不要删除规则来绕过。规则变更走 tech-spec / 票 scope / ai-review。
- 非 Python 文件不检查；项目没有 Python 时 `check` 输出 INFO。当前版本不提供其他语言适配器。
