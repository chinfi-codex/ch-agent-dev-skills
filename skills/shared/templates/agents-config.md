# agents-config

> 由 `/setup-dev` 产出；人可直接修订本文件。dev 阶段各 skill 的唯一配置真源。
> v2 严格校验：`agents_config.py validate --config ./dev/agents-config.md`。未知字段或非法模式组合一律拒绝。

```yaml
schema-version: 2

# issue 发布面：gitlab = glab CLI；local = dev/features/**/issues/ 本地票文件
tracker: gitlab
main-branch: main
repo-level: B                 # A = 飞行软件/涉密（禁止 /implement）；B = 型号配套（严格门禁）；C = 内部效率工具（轻量范围/收口）

# 票级唯一质量门：verify_issue.py 实际执行本票 DoD + fast，不接受手写 all-passed。
quality-gate:
  fast: "pytest -q <相关测试文件>"

# 本机需求级关联选择集预算（真源为 ~/.cache/agent-dev/slots/budget.json，此处镜像）。
host-budget:
  total: 8
  max-runs: 2
  queue-timeout: 1200

verify-policy:
  # 拆票粒度建议阈值（超限记录 WARN 提醒再拆，不强制崩溃）。
  ticket-max-files: 10
  ticket-max-loc: 400

  # 绝对禁止路径：命中即 FAIL，登记不能解除。
  deny:
    - "protocols/**"
    - "**/secrets*"
    - "**/*.key"
    - ".env*"

  # 语义分层测试治理：纯追加免映射、声明式退役合法放行交评审、未声明删改/弱化硬阻断。
  test-change:
    - "tests/**"
    - "**/tests/**"
    - "test/**"
    - "**/test/**"
    - "**/test_*"
    - "**/*_test.*"
    - "**/*.test.*"
    - "**/*.spec.*"
  test-governance:
    mode: semantic-tiered             # legacy | semantic-tiered
    allow-append-without-review: true # 纯追加测试免 REVIEW、免手写映射
    allow-declared-retire: true       # 冻结 tech-spec §3.1 [删除]/[临时] 合法放行交 /ai-review 核覆盖守恒
    require-red-on-append: true       # 纯追加同走 verify_issue.py red --selector
    max-new-test-files-per-ticket: 1  # 单票新建常驻测试文件上限（超限 WARN）
    transient-dir: "tests/transient"  # [临时] 并行切片/迁移对账目录（freeze 强制归零）
    forbid-added-globs: []            # 可选棘轮冻结平铺根目录，如 ["tests/*.py"]
    quarantine-file: null             # 可选隔离清单路径（启用不可变 registered-at 与收口校验）

  # 派生物唯一生成器列表（重跑比较 tree）：{id: ..., glob: ..., generator: ...}
  generated-refresh: []

  # B 类仓严格检查 declared-scope；C 类仓允许 ≤2 个邻近非 deny 文件以 WARN 放行。
  scope: strict
  base-freeze: true

  # 先在失败处理：清单内 quarantine 显式 skip；未执行不算通过。
  attribution: quarantine
  quarantine-max-age-days: 14
  gate-scope:
    categories-file: null
    non-gating: [perf, display]
    env-skip: true

  daily-regression: null

max-fix-rounds: 99
review-round-alert: 3

conformance:
  checker: main-session       # 统一由 /ai-review 在 feature-review.md 内嵌覆盖核对表，此处仅记录独立复核者身份

feature-closeout:
  # server-enforced：服务端保护 + CI API 证明；cooperative-ci：协作式 CI；
  # local-human：候选门通过并经人确认后本地合 main；pr：集成分支按 campaign 授权 push，用户在 Gitea/GitLab 合并 PR。
  mode: server-enforced
  integration-branch: "feat/<feature-slug>"
  since: null
  verify-budget-seconds: 1200
  selection-map: null
  ci:                         # server-enforced / cooperative-ci 必填；local-human / pr 必须为 null
    provider: gitlab          # gitea | gitlab
    base-url: "https://gitlab.example.com"
    repository: "group/project"
    workflow: "full"
    artifact: "verdict.json"
    token-env: "GITLAB_TOKEN" # 只存环境变量名，不保存 token / verdict
  verify-instance: null       # 仅 local-human / pr：{name, deploy, lease}
  prod: null                  # 仅 local-human / pr：{instance, sync, dry-run, status, rollback}；始终需单独授权
  pr: null                    # 仅 mode=pr 必填：{provider, base-url, repository}

# 显式模型路由：从实时 catalog 选取具体 model + effort。
dispatch:
  schema-version: 1
  executor: subagent
  parallel-max: 2
  hosts:
    codex:
      supervisor-review:
        model: gpt-6-astra
        effort: low
      development:
        default:
          model: gpt-6.1-sol
          effort: medium
        escalated:
          model: gpt-6.1-sol
          effort: medium
    claude-code:
      supervisor-review:
        model: claude-opus-5-5
        effort: medium
      development:
        default:
          model: claude-sonnet-5-5
          effort: medium
        escalated:
          model: claude-sonnet-5-5
          effort: medium
    dsh:
      supervisor-review:
        model: deepseek-official/deepseek-v4-pro
        effort: high
      native_session_command: null
      development:
        default:
          model: deepseek-official/deepseek-flash
          effort: high
        escalated:
          model: deepseek-official/deepseek-flash
          effort: high

# 证据与独立性信任边界。
enforcement:
  review-trust: session-isolated  # host-verified（Orca 实时会话验证）| session-isolated（客观独立会话隔离）| operator-attested（人工独立对话证明）
  require-host-capabilities: true
  require-protected-branch: true
  require-expected-sha: true
  require-clean-tree: true

ocr:
  mode: delegate              # delegate = OCR 筛文件/规则 + 独立宿主对话评审；local / ci 需 LLM 端点
  provider: null
  model: null
  rule-file: .opencodereview/rule.json

gitlab-ci: manual             # ocr.mode=ci 时必须 enabled

artifact-budget:
  impl-log-max-lines: 120
  evidence-max-lines: 120
  impl-dir-max-mb: 20
  integration-dir-max-mb: 20
  artifact-manifest-max-mb: 5

integration-runtime:
  ready-timeout-seconds: 60
  stop-timeout-seconds: 30
  lease-timeout-seconds: 3600
  runtime-dir: ".agent-dev/runtime"
  dev-service: null

retention:
  keep-generations: 2
  salvage-days: 30
  journal-days: 30
  integration-days: 30
```

## 运行纪律

1. 票级只运行本票 DoD + `quality-gate.fast`；完整套件只由 CI full workflow 执行。
2. `verify_issue.py` 产出测试证据，`review_receipt.py` 绑定统一独立评审，`process_check.py --phase ticket` 聚合门禁，`delivery.py` 执行合并/晋级，`close-and-clean` 执行清场。
3. 合并 main、push 与 Prod 始终需显式人工授权；修改本文件后刷新 ticket context 与宿主原生角色。
