# Skills 源码目录

这是仓库里的技能源码目录，面向维护者。
如果你只是想安装并使用这些 skills，请先看仓库根目录的 `README.md`。

## 包含内容

- `ceo-office/`: 顶层商业判断 skill
- `pd-plan/`: 需求澄清与产品方案收敛 skill
- `issue/`: 已有功能的小范围需求更新 skill
- `prd/`: 正式 PRD 编写 skill
- `pd-review/`: PRD 交接审查与补齐 skill
- `how/`: 2–4 角度并行探索 + 独立综合的当前机制调查 skill
- `why/`: 七类来源、独立 investigator 与五级置信度的历史动机调查 skill
- `recall/`: 只读本机多 Agent（Codex / Antigravity / Kimi / DSH / Grok）原生会话召回 skill，含定时意图蒸馏提示词（`references/intent-distill-prompt.md`）
- `tech-spec/`: How/Why 证据、承重候选综合与 usage-first 技术方案 skill
- `handoff/`: 会话交接 skill（横切；不落盘，交接提示词直接输出在对话里供复制到新会话）
- `shared/fragments/`: 多个 skill 共享的纪律与流程片段（构建时内联进 SKILL.md）
- `shared/templates/`: 输出格式模板（不内联，agent 运行时按指针读取）
- `shared/scripts/`: 跨 skill 的确定性脚本与标准库 `unittest`。v2 核心包括：`agents_config.py` / `ticket_context.py`（冻结输入）、`verify_issue.py`（真实 DoD + fast）、`review_receipt.py`（独立评审）、`process_check.py`（只读门禁）、`delivery.py`（唯一合并）、`human_decision.py`（主会话问人）、`progress.py close-and-clean/reconcile`（可恢复清理）、`arch_check.py`（ARCH-CHECK 规则 / Python AST / 模块生命周期门禁 / 指南生成）、`session_recall.py`（本机 5 宿主原生会话只读召回）、`intent_distill.py`（定时意图蒸馏水位线与增量筛选）、`spec_tree.py`（tech-spec 3.1 树解析 / 票级方案切片）、`globmatch.py`（拆票与实现期共用的 glob 语义）
- `scripts/`: 生成 `SKILL.md` 的构建脚本

## 维护规则

- `SKILL.md.tmpl` 是源码
- `SKILL.md` 是生成产物

维护方式：
1. 改输出格式（文档骨架、章节结构）：直接改 `shared/templates/*.md`，**即时生效，无需重新生成**
2. 改纪律 / 流程：优先修改各目录下的 `SKILL.md.tmpl`；多个 skill 共用的规则，修改 `shared/fragments/*`
3. 不要直接编辑生成后的 `SKILL.md`
4. 改过 tmpl 或 fragments 后必须重新生成并同步

## 构建

在仓库根目录执行任一方式：

```bash
node --experimental-strip-types skills/scripts/gen-skill-docs.ts
```

```bash
bash skills/scripts/build-all.sh
```

```powershell
powershell -ExecutionPolicy Bypass -File skills/scripts/build-all.ps1
```

## 同步到各宿主

如果你已经把这个仓库安装到了某个宿主（Claude Code / ZCode / Kimi Code / Codex / Grok CLI / Cursor / Antigravity / DeepSeek Harness（DSH）），修改模板后还需要同步一次，否则宿主里的版本不会自动更新。

```bash
bash ./sync.sh
```

或（**仅 macOS / Linux**；v2 依赖 POSIX flock 与 dev 软链，Windows 的 sync.ps1 会 fail closed）：

```bash
bash ./sync.sh
```

同步脚本会自动做两件事：
1. 用 `gen-skill-docs.ts --check` 只读核对全部生成物，发现漂移即停止，不隐式重写
2. 把最新的各 skill 目录与 `shared/` 复制到你的宿主 skills 目录（如 `~/.claude/skills/`、`~/.grok/skills/`、`~/.cursor/skills/`；DSH 默认为 `~/.dsh/skills/`，设置 `DSH_HOME` 时为 `$DSH_HOME/skills/`）

Antigravity 同步到官方全局目录 `~/.gemini/config/skills/`；若已有旧版 `~/.gemini/antigravity/`，也同步到其 `skills/` 目录。仅在 Antigravity 配置目录（`~/.gemini/` 下的 `config`、`antigravity`、`antigravity-ide` 或 `antigravity-cli`）存在时分发。目录约定见 [Antigravity 官方文档](https://antigravity.google/docs/skills)。

同步脚本仅同步 skills（不再安装任何宿主 hooks）。共享脚本回归：

```bash
python3 -m unittest discover -s skills/shared/scripts/tests -v
```

## 产物约定

这些 skills 默认把正式产物写入当前项目根目录下的 `./docs/`。

- `GLOSSARY` -> `./docs/GLOSSARY.md`（项目级唯一术语、数据口径与模块生命周期归档文件，懒创建、原地追加更新）
- `PROJECT-INTENT` -> `./docs/PROJECT-INTENT.md`（项目级唯一现行开发方向与架构意图真源，限 ≤200 行；日常技能只读对齐，由定时蒸馏任务自动直写更新，不确定项标 `[待复核]`）
- `project memo` -> `./docs/project-memos/project-memo-YYYY-MM-DD.md`
- `决策卡` -> `./docs/decisions/decision-card-YYYY-MM-DD.md` + 同名 `.html` 可视化渲染（由 `/ceo-office` 产出；md 为源，html 为渲染，状态字段允许原地更新）
- `feature brief` -> `./docs/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/<feature-summary>-feature-brief-YYYY-MM-DD.md`
- `change request` -> `./docs/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/<feature-summary>-change-request-YYYY-MM-DD.md`
- `PRD` -> `./docs/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/<feature-summary>-prd-YYYY-MM-DD.md`
- `pd-review-report` -> `./docs/features/<feature-module>/<feature-slug>/campaigns/<campaign-id>/<feature-summary>-pd-review-report-YYYY-MM-DD.md`

命名分工：
- `feature-module`：稳定、中文、模块级标识，按业务能力域给需求分组（如「交易链路」「性能优化」）；划分与归属由 `/pd-plan` 提议、用户最终确认后登记进 GLOSSARY「feature-module 归档」节
- `feature-slug`：稳定、中文、目录级标识，用于归档同一需求；一个 `feature-slug` 恰好归属一个 `feature-module`
- `feature-summary`：中文、文件级摘要名，用于表达大功能下的具体子功能或本次子范围

补充规则：
- 同一需求的后续文档必须沿用同一个 `feature-slug`
- 同一 `feature-slug` 下允许有多个不同的 `feature-summary`
- 读取上游文档优先沿当前 campaign 的显式引用；未绑定时仅在当前战役内发现并核对修订关系，不跨战役取最新

- `orca/`: 仅在 Orca 协调会话内显式调用的项目监督、派发与收口 skill；随 `sync.sh` 一同分发到各宿主，但仅限显式调用。
