# Dev Agent Skill 测试防膨胀治理设计方案

> 日期：2026-12-10。状态：已确认并完成 Phase 1–3 实施（待决定是否 `sync.sh` 分发与实仓启用）。
> 适用范围：`ch-agent-dev-skills` 套件及接入本套件的长期演进开发仓（语言无关流程主干 + Python AST 增强）。
> 关系说明：承接 [testing-practice-gap-analysis.md](testing-practice-gap-analysis.md) 与 [agent-memory-and-intent-design-2026-12-09.md](agent-memory-and-intent-design-2026-12-09.md)；复用后者已落地的 `docs/ARCH-CHECK.json` 模块生命周期 `removed` 墓碑门禁替代测试层退役墓碑脚本，并严格遵守 [PROJECT-INTENT.md](PROJECT-INTENT.md) 的「零外部依赖、纯 Python 3.8+ 标准库、不新建 `.agent/`、低 Token 技能开销、向后兼容 `agents-config` v2」原则。

---

## 1. 背景、实证教训与制度根因

### 1.1 真实长期演进仓的量化实证

在接入本套件高强度迭代 15 周（1,123 张 `[feature] issue-NNN` 票）的实仓观测中，测试套件呈现出剧烈的结构性膨胀：

- **规模倒挂与平铺堆叠**：`tests/` 膨胀至 **1,216 个 `.py` / 321,149 LOC**（同期生产 Python 代码仅 598 文件 / 192,223 LOC，测试文件数是生产的 **2.03×**、代码量是 **1.67×**），其中 **1,108 个（91.1%）平铺在根目录**。
- **常规开发「只增不删」**：全历史常规功能开发（剔除 15 次事后专项大清理与大退役）测试文件增删比高达 **~47 : 1**；**70.1%** 的票至少新建 1 个测试文件，**35.0%** 纯新建（0 改旧、0 删除），仅 **3.7%** 删过哪怕 1 个测试文件。
- **碎片化、化石与耦合失控**：**32.3%** 的测试文件自创建当日后再未维护；**29.6%** 显式带票号/AC/DoD 标签；**440 个测试文件间形成 1,016 条 test-to-test 隐式 import 耦合边**；**82 个测试**持续用 `git archive`/`git show` 做历史提交对照；多份「已标退役待删」的墓碑脚本与草稿滞留仓库；12 条 `quarantine` 隔离项通过统一改写 `first-seen` 日期绕过 14 天超期门禁长达 38 天。

### 1.2 定位到 `ch-agent-dev-skills` 的六大结构性诱因

膨胀并非单次执行失误，而是当前套件门禁与协议的**负向激励组合**所致：

| # | 制度/工具诱因 | 精确源码位置 | 造成的膨胀行为 |
|---|---|---|---|
| **1** | **非对称 `test-change` 红线（删=硬阻断，改=高摩擦，增=零门槛）** | [process_check.py](../skills/shared/scripts/process_check.py) L45-52, L300-307, L585-631；[dev-config.md](../skills/shared/fragments/dev-config.md) L8；[implement/SKILL.md.tmpl](../skills/implement/SKILL.md.tmpl) L67, L101 | ① `status == "D"` 一律硬 **`FAIL`**（`existing test deletion is denied by default`），连已在 `tech-spec §3.1` 声明 `[删除]` 的退役/清理票都被阻断；② `status == "M"` 即便只是在既有领域测试文件末尾纯追加 1 个用例，仍触发 `REVIEW` 告警并受既有习惯驱使手写冗长映射；③ `status == "A"` **零 REVIEW 摩擦**、被 `DEFAULT_NON_PRODUCTION` 完全排除在 `ticket-max-files/loc` 预算外，且 `_validate_red` 只校验 `status == "A"`——从路径阻力上直接诱导 Agent「每票新建独立测试文件」。 |
| **2** | **并行派发 `declared-scope` 不相交约束 + 无收尾归并** | [ticket_context.py](../skills/shared/scripts/ticket_context.py) L735-739；[supervision-loop.md](../skills/shared/fragments/supervision-loop.md) L7-9 | `check_plan` 禁止任意两张无 `blocked-by` 路径的并行票共享同一文件。多票若同时扩展同一领域测试文件即丧失并行度，`/issue-split` 被迫为每票分配新测试文件；而收尾集成票与 `feature_closeout.py` 缺少「回合并 + 删临时切片」闭环，导致并行切片文件永久固化。 |
| **3** | **`spec_tree.py` 已冻结 `[删除]` 契约，但 `process_check.py` 未消费** | [spec_tree.py](../skills/shared/scripts/spec_tree.py) L49, L112-153；[ticket_context.py](../skills/shared/scripts/ticket_context.py) L457, L760-822 | `tech-spec §3.1`（`spec-tree-version: 1`）已通过 SHA256 绑定并经门②人审确认每个文件的 `[新增\|修改\|删除]`，但 `process_check.py` 未读取这份唯一真源，反而要求实现者额外手写 JSON 映射且依然拒绝删除。 |
| **4** | **退役防复活未导流至 `ARCH-CHECK.json`，衍生墓碑与僵尸壳** | [implement/SKILL.md.tmpl](../skills/implement/SKILL.md.tmpl) L77；[tech-spec/SKILL.md.tmpl](../skills/tech-spec/SKILL.md.tmpl) L86 | 技能仅要求“替代旧实现时删除旧代码”，未规定“防复活交由 `arch_check.py` 的 `lifecycle: removed` 墓碑门禁、严禁写独立退役测试脚本”，且未约束“禁止把共用基础断言顺手塞进按票命名的测试文件”，导致旧模块退役时陷入“旧测试夹带现役覆盖不敢删、被迫掏空留僵尸壳”的死结。 |
| **5** | **缺少「常驻回归 vs 一次性过渡验证」的准入/退场分界** | [tech-spec/SKILL.md.tmpl](../skills/tech-spec/SKILL.md.tmpl) L87-90；[issue-split/SKILL.md.tmpl](../skills/issue-split/SKILL.md.tmpl) L81-82；[ai-review/SKILL.md.tmpl](../skills/ai-review/SKILL.md.tmpl) L74 | 票内切片验证、重构期新旧双跑对账（`parity`）、迁移过渡校验与常驻行为契约测试混放同一目录；既无门②「测试资产净增减」可见性，也无 `freeze` 阶段的过渡测试清零门禁。 |
| **6** | **Quarantine 时钟可重置且收口无确定性校验** | [quarantine-list.yaml](../skills/shared/templates/quarantine-list.yaml) L20-27；[feature_closeout.py](../skills/shared/scripts/feature_closeout.py) | 隔离清单只有可被覆盖的 `first-seen`，且 `process_check.py` / `feature_closeout.py` 不校验日期篡改、超期、测试路径悬空或去向票已关闭，导致隔离清单退化为永久屏蔽回收站。 |

---

## 2. 核心设计原则与全链路闭环

### 2.1 五条设计原则

1. **翻转摩擦梯度**：让「在既有领域测试文件内纯追加用例（`append-only`）」的流程阻力 **≤**「新建测试文件」；让「已在 `tech-spec §3.1` 声明且过门②人审的退役/归并删除」合法通过票级门禁，交由 `/ai-review` 统一核验覆盖守恒；对「未声明删除」与「无依据弱化断言」保持零容忍硬阻断。
2. **复用单真源，不造第二套审批单**：直接消费已由 `ticket_context.json` SHA256 锁定的 `tech-spec §3.1` 机器树（`spec-tree-version: 1`），彻底消除手写冗长 `test-changes` JSON 映射的机械负担。
3. **常驻回归与过渡验证硬隔离**：在 `spec_tree.py` 扩展一等动作 `[临时]`，把并行切片测试、迁移/重构期对账脚本隔离在可配置的 `transient-dir` 中，并在 `feature_closeout.py freeze` 强制归零，物理阻断临时验证泄漏进 `main`。
4. **零新增依赖、严格向后兼容、严控 Token**：全部逻辑使用 Python 3.8+ 标准库；保留 `verify-policy.test-change` 为 `glob-list` 不破坏存量 `agents-config.md` 与旧版工具，新能力以可选同级对象 `verify-policy.test-governance` 增量接入；技能模板改动严控为高密度条款，不破坏轻量化 Token 预算。
5. **职责正交，复用既有架构门禁**：
   - 模块退役防复活（`lifecycle: removed`）、测试间禁止互导（`tests_domain -> tests_domain`）与新测试目录重复度治理 → 复用 `docs/ARCH-CHECK.json` + [arch_check.py](../skills/shared/scripts/arch_check.py)；
   - 测试语义分级、预算、过渡退场、覆盖去向台账与隔离不可变时钟 → 归属新增共享引擎 `skills/shared/scripts/test_hygiene.py`，串联 `ticket_context.py`、`verify_issue.py`、`process_check.py`、`feature_closeout.py`。

### 2.2 全生命周期六节点闭环总图

```mermaid
flowchart LR
    S1["1. /tech-spec (规划锚点)"]
    S2["2. /issue-split + check-plan (门②预算)"]
    S3["3. /implement + verify_issue + process_check (票级语义门)"]
    S4["4. feature_closeout freeze (候选清零门)"]
    S5["5. /ai-review (独立覆盖守恒复核)"]
    S6["6. /review (复盘指标与规则沉淀)"]

    S1 -->|"§3.1 树: 优先 [修改] 领域文件, 退役标 [删除], 过渡标 [临时], 防复活入 ARCH-CHECK"| S2
    S2 -->|"DoD 走选择器; [临时] 强制绑定下游归并删除; 呈报测试净增 +X/-Y"| S3
    S3 -->|"append-only 免映射走 red; [删除]/[临时] 合法放行记 disposition; 未声明删/禁命名/刷时钟 FAIL"| S4
    S4 -->|"[临时] 必须归零; [删除] 已消失; quarantine 零超期; 输出 candidate test_delta"| S5
    S5 -->|"按 test_disposition 核覆盖守恒与反弱化; 拦票号/墓碑/文档扫词常驻"| S6
    S6 -->|"统计 campaign 测试净增减, 沉淀领域测试防膨胀经验"| S1
```

---

## 3. 支柱一：语义分层 `test-change` 门禁（翻转膨胀激励）

### 3.1 `agents-config` Schema 向后兼容扩展

[agents-config.schema.json](../skills/shared/references/agents-config.schema.json) 对 `verify-policy` 启用了 `additionalProperties: false`，且 [process_check.py](../skills/shared/scripts/process_check.py) L586 与 [agents_config.py](../skills/shared/scripts/agents_config.py) L452 直接把 `verify-policy.test-change` 按 `list[str]`（`glob-list`）迭代。

**硬性兼容约定**：**保持 `verify-policy.test-change: list[str]` 形态完全不变**，在同级新增**可选**对象 `verify-policy.test-governance`。未配置该键的存量仓库自动回退默认兼容行为，不会因升级配置字段触发旧脚本崩坏。

```yaml
verify-policy:
  test-change:                     # 保持 list[str] 不变，100% 向后兼容
    - "tests/**"
    - "**/tests/**"
    - "**/test_*"
    - "**/*_test.*"
    - "**/*.test.*"
    - "**/*.spec.*"
  test-governance:                 # 新增可选对象；未填写时由 agents_config._VERIFY_DEFAULTS 补默认值
    mode: semantic-tiered          # legacy（沿用旧行为）| semantic-tiered（新默认推荐）
    allow-append-without-review: true   # 纯追加测试免 REVIEW、免手写冲突 JSON
    allow-declared-retire: true         # 冻结 spec §3.1 声明 [删除]/[临时] 的删除在票级放行，送 /ai-review 核覆盖守恒
    require-red-on-append: true         # 纯追加同样要求 verify_issue.py red 见红证据，拉平增/改成本
    max-new-test-files-per-ticket: 1    # 单票新建常驻测试文件上限（不含 transient-dir），超限记 WARN
    transient-dir: "tests/transient"    # 过渡/并行切片测试隔离目录（仓库相对路径前缀；设为 null 表示不启用目录隔离）
    forbid-added-globs: []              # 棘轮冻结目录：仅拦截 base..HEAD 的新增测试（如 ["tests/*.py"]），零存量误伤
    forbid-added-name-patterns:         # 仅拦截新增常驻测试文件名（transient-dir 下豁免）
      - "(^|[_-])issue[-_]?[0-9]+"
      - "(^|[_-])(stage|repair|phase|wave|batch)[-_]?[0-9]+"
      - "(^|[_-])(retirement|removal|migration|cutover|parity)([_.-]|$)"
    quarantine-file: null               # 可选，如 "tests/test_quarantine.yaml" 或 "dev/known-failures.yaml"
```

> **默认值平滑升级策略**：`agents_config._VERIFY_DEFAULTS` 中当仓库未声明 `test-governance` 时，默认 `mode: "legacy"`（零破坏存量在途 campaign）；[templates/agents-config.md](../skills/shared/templates/agents-config.md) 与 `/setup-dev` 新生成的配置默认写入 `mode: "semantic-tiered"`；既有仓可随时按需在 `dev/agents-config.md` 中开启 `test-governance`。

### 3.2 四态测试变更分类算法（`test_hygiene.classify_test_changes`）

在 `mode: semantic-tiered` 下，`process_check.py:_check_test_changes` 将 `base..HEAD` 中命中 `test-change` glob 的所有变更文件归类为精确四态：

| 分类 | 触发条件（确定性判定） | 票级门禁动作（`process_check --phase ticket`） | Feature 评审动作（`/ai-review`） |
|---|---|---|---|
| **1. `append-only`（纯追加）** | `status == "M"`，且满足严格纯追加判定：① 对 `.py` 文件，用 `ast` 对比 `base` 与 `HEAD`——全部既有函数/类/方法体 AST 规范化等价（零删改既有断言、零修改既有 fixture/helper），仅新增测试函数/方法/类或在 `@pytest.mark.parametrize`/顶层用例表字面量末尾追加元素；② 对非 `.py` 文件，采用保守 unified-diff 判定——`deleted == 0` 且所有新增 hunk 位于顶层追加位置、未触碰任何删除行。 | 若 `require-red-on-append: true`，校验 `verification-red.json` 含该 `test_path` 的有效见红记录；**通过（不记 `REVIEW`、不要求 4 字段 JSON 映射）**。 | 随普通新增测试一起核查测试质量，不再因修改既有文件触发误报。 |
| **2. `declared-retire` / `declared-consolidate`（声明式退役/归并）** | ① `status == "D"` 且路径在冻结 `tech-spec §3.1` 树中声明 `[删除]` 或 `[临时]`；② 或 `status.startswith("R")`（重命名/迁目录）且源/目标路径与冻结 `spec §3.1` 闭合；③ 或 `status == "M"` 在冻结 `spec §3.1` 中显式声明 `[修改]`（含归并/迁出说明）且不在 `append-only` 中。 | 票级 **PASS**（不再对声明式删除硬 `FAIL`）；强制写入 `process-check-ticket.json` 的结构化 `test_disposition` 记录（含 `path / old_path / status / category / spec_action / spec_note`）。 | `feature_closeout freeze` 将全部 `test_disposition` 汇总入 `review-handoff.json`，`/ai-review` **必须逐条复核覆盖守恒与非弱化**（漏核或覆盖缺口即 BLOCKER）。 |
| **3. `contract-evolve`（未在 spec 树单列说明的既有断言改动）** | `status == "M"` 且不满足 `append-only`（存在删除行或修改既有测试体），且未在 `spec §3.1` 显式标注 `[修改]`。 | 记 **`REVIEW`** 并写入 `test_disposition`；若 `impl-log` 提供了 `test-changes` 映射仍按原规则校验锚点与范围，防止伪造映射。 | 独立评审必读 `git diff` 核验是否存在断言弱化、删断言或无据放宽容差。 |
| **4. `unauthorized-violation`（红线违规）** | ① `status == "D"` 但冻结 `spec §3.1` 未声明 `[删除]`/`[临时]`（或 `allow-declared-retire: false`）；② `status == "A"`（非 `transient-dir`）命中 `forbid-added-globs`（冻结平铺根目录）或 `forbid-added-name-patterns`（票号/阶段/墓碑命名）；③ `status == "A"` 新增非临时测试文件数 `> max-new-test-files-per-ticket`（此项为 **`WARN`**，其余为 **`FAIL`**）。 | 命中 ①② 直接硬 **`FAIL`**；命中 ③ 记 **`WARN`** 并写入 `meta.test_budget` 汇总。 | 对超预算 `WARN` 核查是否可归并进既有领域模块。 |

> **关键防绕过细节**：只要 `status == "M"` 修改或删除了既有测试函数体内的**任何一行**（即便同一文件同时新增了 10 个测试函数），AST/diff 判定器即刻将其排除出 `append-only`，降级为 `declared-consolidate` 或 `contract-evolve` 进入人工/评审核验队列，杜绝「借追加掩盖悄悄删断言」。

### 3.3 `verify_issue.py red` 扩展：无摩擦支持既有文件见红

现状 [verify_issue.py](../skills/shared/scripts/verify_issue.py) L739-776 的 `red` 子命令已经接受 `--test-path` 与自定义 `--command`，但：
1. [process_check.py](../skills/shared/scripts/process_check.py) L588-589 仅把 `status == "A"` 传给 `_validate_red`，导致向既有文件追加测试既无法获得同等 TDD 核验，又因 `status == "M"` 吃 `REVIEW` 摩擦；
2. 见红记录缺少显式用例选择器字段，审计难以区分「跑的是旧测试挂了」还是「跑的是新追加用例见红」。

**最小改点**：
- [verification.schema.json](../skills/shared/references/verification.schema.json) 的 `definitions.record.properties` 增加可选字段 `"selector": {"type": "string", "minLength": 1}`（完全向后兼容既有证据文件）；
- `verify_issue.py red` 增加可选参数 `--selector <nodeid_or_case>`（写入 `record["selector"]` 并在 `render_evidence` 的 TDD 见红记录行展示）；
- `process_check.py:_validate_red` 在 `semantic-tiered` 且 `require-red-on-append: true` 时，对 `added ∪ appended` 统一核验见红记录（对 `appended` 建议携带 `--selector` 或在 `command` 中含 `-k`/具体用例名，确保见红来自新增用例）。

---

## 4. 支柱二：并行切片与过渡验证的 `[临时]` → 收尾归并契约

### 4.1 化解「并行派发不冲突」与「测试不碎裂」的根本矛盾

[ticket_context.py](../skills/shared/scripts/ticket_context.py) L735-739 规定任意两张无串行依赖的票 `declared-scope` 不能重叠；同时 [spec_tree.py](../skills/shared/scripts/spec_tree.py) L219 禁止同一路径在 `tech-spec §3.1` 树中重复出现（不能同时写 `[新增]` 和 `[删除]`）。

**解决方案：在 `spec_tree.py` 引入第 4 种一等动作 `[临时]`**（`ACTIONS = ("新增", "修改", "删除", "临时")`，保持 `spec-tree-version: 1` 向后兼容，旧 spec 零影响）。

```text
<repo>/
  services/order/
    order_service.py                       [修改] close_order()：入口校验幂等键
    refund_service.py                      [修改] refund_order()：联动状态校验
  tests/unit/order/
    test_order_lifecycle.py                [修改] 收尾集成票合入幂等与退款契约用例（表驱动）
  tests/transient/2026-12-10-order-idemp/
    test_slice_close.py                    [临时] 并行票 issue-001 切片验证；收尾票归并入 test_order_lifecycle.py 后删除
    test_slice_refund.py                   [临时] 并行票 issue-002 切片验证；收尾票归并入 test_order_lifecycle.py 后删除
```

### 4.2 `[临时]` 在四道工具链中的确定性语义

| 环节 | 工具 | 确定性行为 |
|---|---|---|
| **1. 方案与切片** | [spec_tree.py](../skills/shared/scripts/spec_tree.py) | 允许 `[临时]` 动作；若配置了 `transient-dir`，校验所有 `[临时]` 路径必须位于 `transient-dir` 之下（防止把临时验证混进常驻目录）；`slice` 原样投影进相关票的 `## 方案切片`。 |
| **2. 门②计划校验** | [ticket_context.py](../skills/shared/scripts/ticket_context.py) `check-plan` | 对每个 `[临时]` 路径做**双端闭合检查**：① 必须至少被 1 张创建票的 `declared-scope` 覆盖，且**必须被至少 1 张下游票（DAG 上对所有上游创建票 `reaches(consolidator, creator) == True` 的归并/收尾票）的 `declared-scope` 覆盖**；缺下游归并票直接报 **`ERROR`** 阻断门②；② 注意：因为创建票与收尾票之间已有 `blocked-by` 串行路径，`_scopes_overlap` 检查天然通过，并行创建票之间仍保持 100% 范围不相交！ |
| **3. 票级执行门** | [process_check.py](../skills/shared/scripts/process_check.py) | ① 创建票 `status == "A"`：豁免 `max-new-test-files` 与 `forbid-added-name-patterns`，正常要求 `red` 见红；② 下游收尾票 `status == "D"`：自动匹配 `declared-retire` 合法放行，无需手写映射。 |
| **4. 候选冻结门** | [feature_closeout.py](../skills/shared/scripts/feature_closeout.py) `freeze` / `check` | 检查 `candidate` HEAD 树：① `spec §3.1` 中所有 `[临时]` 路径**必须不存在**；② `review_base..candidate` 净 diff 中不得存在任何新增且仍存活于 `transient-dir` 下的文件。任一残留即硬 **`FAIL`**，物理保证临时切片与迁移对账脚本永不进入 `main`。 |

> **适用范围扩展**：除并行切片外，内部重构前后的双跑对账脚本（`parity`）、协议升级期的迁移验证脚本（`migration`/`cutover`）一律标为 `[临时]`——战役期内充分提供安全网，收口前将有价值的长期契约沉淀为极简静态夹具/领域单测并删除过渡脚本。

---

## 5. 支柱三：测试必要性判据、退役防复活分工与 Quarantine 不可变时钟

### 5.1 测试必要性与生命周期三分法（固化到技能与评审规范）

所有接入本套件的仓库，在功能开发与变更期按以下硬边界决定测试资产的去留：

| 资产类型 | 唯一职责 | 落点与生命周期 | 明确禁止 |
|---|---|---|---|
| **A. 常驻回归测试** | 保护长期对外行为契约、核心安全/数值/状态不变量、已复现高价值 Bug 边界 | 归属稳定业务域目录；随能力演进原地修改，随能力退役同票删除；优先 `@pytest.mark.parametrize` / 表驱动 | 按票号/批次/阶段命名新建文件；把共用断言塞进专项临时测试；绑定私有 `_helper`、文档散文或全仓文件计数 |
| **B. 过渡验证（`[临时]`）** | 并行切片阶段性验证、重构双跑对账、一次性迁移校验 | `transient-dir/<campaign-id>/`；随收尾票归并/删除，`freeze` 强制清零 | 常驻留库；在常驻测试中长期跑 `git archive <old-sha>` 历史提交对照 |
| **C. 退役防复活规则** | 防止旧模块/旧路径被后续 Agent 误用或“重新发明” | **`docs/ARCH-CHECK.json` 的 `group.lifecycle: "removed"` + `tombstone_reason`**（由 `arch_check.py` 确定性拦截） | 编写独立 `*_retirement_smoke.py` 墓碑脚本或掏空旧测试留僵尸外壳 |

### 5.2 五类变更场景必要性决策矩阵

| 变更场景 | 新增 | 原地修改 / 替换 | 参数化扩展 | 删除 / 退场 |
|---|---|---|---|---|
| **1. 新建功能** | 仅引入**新业务域/子系统**时建新模块；覆盖公开契约 + 核心不变量 + 真实失败路径 | 属既有子系统能力扩展时直接改既有领域测试（走 `append-only`） | 优先在既有领域测试表驱动追加场景 | 并行拆出的 `[临时]` 切片由收尾票归并并删除 |
| **2. 需求变更（契约演进）** | 仅在既有领域文件追加新分支/新错误码用例 | **原地更新**受契约影响的既有断言与夹具（§3.1 标 `[修改]`，`/ai-review` 核非弱化） | 需双版兼容时收口进同一参数化矩阵 | 删除被取代的旧期望与失效金样本 |
| **3. 内部重构（行为不变）** | **默认 0 新增常驻文件**（仅补原缺失公共边界） | 仅当旧测试错误耦合私有实现时改写为公开契约断言 | — | 重构双跑对账标 `[临时]`，收口删除 |
| **4. 旧能力退役** | **不建退役测试文件**；防复活写入 `ARCH-CHECK.json` `lifecycle: removed`；入口域补 1–2 条拒绝用例 | **先抽离迁出**退役测试中夹带的现役共享断言至真实归属域 | — | **同票 `[删除]`** 退役专属测试、专属夹具及分类/隔离登记 |
| **5. Bug 修复** | 在**缺陷归属领域测试**内追加最小复现用例（走 `bug-regression` revert 闭环） | 原测试漏判时原地加强断言 | 同类边界直接向既有表驱动追加 1 行坏输入 | — |

### 5.3 Quarantine 不可变时钟与收口治理

升级 [skills/shared/templates/quarantine-list.yaml](../skills/shared/templates/quarantine-list.yaml) 与对应门禁校验：

1. **不可变创建日期 `registered-at`**：
   ```yaml
   failures:
     - name: <测试名或精确用例选择器（优先用例级而非整文件）>
       returncode: 1
       signature: <归一化失败签名>
       owner: <负责人或角色>
       destination: <去向：issue-NNN 修复票 | permanent-delete 决议>
       registered-at: YYYY-MM-DD   # 不可变首次入册日；超期计算唯一基准，严禁延后改写
       last-verified-at: YYYY-MM-DD # 可选：最近一次抽跑核实失败签名的日期
       note: <一句话：原因与当前判断>
   ```
   - 向后兼容：若既有条目尚无 `registered-at`，回退读取 `first-seen` 并输出 `WARN` 提示迁移补齐。
2. **票级防时钟篡改（`process_check.py`）**：当本票 diff 触碰配置的 `quarantine-file` 时，`test_hygiene.check_quarantine_diff` 对比 `base` 与 `HEAD`——
   - 若既有条目的 `registered-at` 被向后改写（延后超期死线）→ 直接 **`FAIL`**；
   - 若新增条目缺少 `owner / destination / registered-at / signature` 或 `registered-at` 晚于当天 → **`FAIL`**；
   - 若 `base` 中已超期条目被删除后又以同一 `name` + 新日期重新插入 → **`FAIL`**。
3. **收口确定性门禁（`feature_closeout.py freeze / check`）**：当仓库配置了 `quarantine-file` 时强制检查——
   - **超期阻断**：`today - registered-at > quarantine-max-age-days` → **`FAIL`**（不再仅依赖人工巡检或远端 `full`）；
   - **悬空路径阻断**：条目 `name` 对应的测试文件在 `candidate` 已不存在 → **`FAIL`**（防死账）；
   - **已关闭去向票阻断**：`destination` 指向的本地 `issue-*.md` 状态为 `done` 或 `cancelled` → **`FAIL`**（修复票已关却未销记）。

---

## 6. 支柱四：共享引擎 `test_hygiene.py` 与套件各模块改点设计

### 6.1 新增零依赖共享引擎：`skills/shared/scripts/test_hygiene.py`

纯 Python 3.8+ 标准库（与同目录 `agents_config.py`、`spec_tree.py`、`globmatch.py` 同层，支持 `python3 -I` 隔离运行），同时提供 **内部 Python API** 与 **独立 CLI**：

```python
# 1. 票级语义分级与预算检查（供 process_check.py 调用）
classify_test_changes(repo, base, head, files, policy, spec_entries) -> dict
# 返回: {
#   "added": [...], "appended": [...],
#   "disposition": [{"path", "old_path", "status", "category", "spec_action", "spec_note"}],
#   "items": [{"check", "level", "msg"}],
#   "metrics": {"new_persistent": int, "new_transient": int, "appended": int, "modified": int, "deleted": int}
# }

# 2. 拆票计划门②检查（供 ticket_context.py check-plan 调用）
check_plan_tests(spec_entries, active_scopes, dependencies, policy) -> dict
# 返回: {"errors": [...], "warnings": [...], "summary": {
#   "new_persistent": [...], "modified": [...], "deleted": [...], "transient": [...], "net_delta": int
# }}

# 3. 隔离清单 diff 防篡改与有效性检查（供 process_check.py / feature_closeout.py 调用）
check_quarantine_diff(repo, base, head, quarantine_path, max_age_days) -> list[dict]
check_quarantine_file(repo, head, quarantine_path, max_age_days) -> list[dict]

# 4. 候选收口测试卫生检查（供 feature_closeout.py freeze / check 调用）
check_candidate_hygiene(repo, review_base, candidate, spec_entries, policy, plan) -> dict
# 返回: {"items": [...], "test_delta": {...}, "test_disposition": [...]}
```

**独立 CLI（供下游仓可选接入 `quality-gate.fast` 或 `pre-push` hook，纯静态 <1s）**：

```bash
# 增量校验当前工作树/提交的测试命名、根目录棘轮、隔离时钟与（Python 可选）静默零收集检测
python3 skills/shared/scripts/test_hygiene.py check \
  --repo <项目根> --base <基线ref> [--config dev/agents-config.md] [--python-ast] [--json]
```

其中可选 `--python-ast` 模式额外提供两类零依赖 AST 防盲区检查（直接吸取实仓静默空跑教训）：
- **零收集测试拦截**：新增 `.py` 测试文件定义了 `unittest.TestCase` 子类却既无 `if __name__ == "__main__"` 亦不符合项目 pytest 命名/收集规则 → 告警/报错；
- **新增测试文件内禁硬编码测试总数或读 `docs/**/*.md` 做正文断言** → 提示告警。

### 6.2 共享脚本与 Schema 精确改点清单

| 文件 | 改动内容 | 向后兼容性 |
|---|---|---|
| [agents-config.schema.json](../skills/shared/references/agents-config.schema.json) | `verify-policy.properties` 新增可选 `test-governance` 对象（`additionalProperties: false`）；`test-change` 保持 `glob-list` 不变 | 100% 兼容存量 v2 配置 |
| [agents_config.py](../skills/shared/scripts/agents_config.py) | `_VERIFY_DEFAULTS` 补 `test-governance` 默认值（缺省 `mode: "legacy"`）；`_check_paths` 校验 `transient-dir`、`forbid-added-globs`、`quarantine-file` 路径安全与正则合法性 | 100% 兼容 |
| [verification.schema.json](../skills/shared/references/verification.schema.json) | `definitions.record.properties` 新增可选 `selector` 字符串字段 | 100% 兼容存量 `verification-*.json` |
| [spec_tree.py](../skills/shared/scripts/spec_tree.py) | `ACTIONS` 扩展为 `("新增", "修改", "删除", "临时")`；新增 `parse_tree_from_spec(spec_path)` 便捷接口供 `process_check` / `feature_closeout` 共用 | 100% 兼容 `spec-tree-version: 1` 旧 spec |
| [verify_issue.py](../skills/shared/scripts/verify_issue.py) | `red` 子命令新增可选 `--selector` 参数并渲染至 `evidence-*.md` | 100% 兼容旧调用 |
| [ticket_context.py](../skills/shared/scripts/ticket_context.py) | `check_plan` 调用 `test_hygiene.check_plan_tests`：① 校验每个 `[临时]` 路径有下游归并删除票覆盖；② 返回 JSON 增加 `test_plan_summary`（含净增文件数）供门②呈报用户 | 仅增量返回键；旧无 `[临时]` 计划零变化 |
| [process_check.py](../skills/shared/scripts/process_check.py) | `_check_test_changes` 在 `mode == "semantic-tiered"` 时委托 `test_hygiene.classify_test_changes`；`_validate_red` 覆盖 `added ∪ appended`；增加 `check_quarantine_diff`；输出 JSON 的 `meta` 新增 `test_disposition` 与 `test_metrics` | `mode == "legacy"` 路径逐行不变 |
| [feature_closeout.py](../skills/shared/scripts/feature_closeout.py) | `freeze` 与 `check` 接入 `test_hygiene.check_candidate_hygiene`（检查 `[临时]` 清零、声明 `[删除]` 已消失、`quarantine-file` 无超期/悬空）；`candidate.json` 与 `review-handoff.json` 绑定 `test_delta` 与 `test_disposition`；`report` 摘要展示测试净增减 | 旧仓未配 `test-governance` 时仅记录非阻断统计 |
| **新增** `skills/shared/scripts/test_hygiene.py` | 承载全部测试分类、AST 纯追加判定、`[临时]` 闭合、quarantine 时钟与独立 CLI | 新文件，纯标准库 |

### 6.3 技能模板（`SKILL.md.tmpl`）、Fragment 与 Template 最小改点清单

为守住 `ch-agent-dev-skills` 的低 Token 纪律，所有技能文本修订严控为**精准替换/补充 2–5 行高密度条款**，不堆砌散文：

| 文件 | 精准改点 |
|---|---|
| [skills/shared/fragments/dev-config.md](../skills/shared/fragments/dev-config.md) | 修订 L8「测试纪律」：优先原地扩展既有领域测试（`append-only` 免映射、走 `verify_issue.py red --selector`）；退役/归并删除须在 `tech-spec §3.1` 声明并由 feature 评审复核覆盖守恒；严禁未声明删除或弱化既有测试；过渡/并行切片用 `[临时]` 并在 `freeze` 前归零。 |
| [skills/tech-spec/SKILL.md.tmpl](../skills/tech-spec/SKILL.md.tmpl) & [templates/tech-spec.md](../skills/shared/templates/tech-spec.md) | ① §3.1 文档树增加测试规划规则：既有子系统优先 `[修改]` 原领域测试文件，退役旧能力同树列 `[删除]`，并行切片/迁移对账标 `[临时]`（放 `transient-dir`）；② §3.2 明确“退役模块防复活记入 `ARCH-CHECK.json` `lifecycle: removed`，不写独立退役测试脚本”；③ §5 明确区分常驻回归与过渡验证、推荐参数化表驱动。 |
| [skills/issue-split/SKILL.md.tmpl](../skills/issue-split/SKILL.md.tmpl) & [templates/issue.md](../skills/shared/templates/issue.md) | ① Step 1 DoD 命令优先选择器粒度（`pytest <file> -k <case>`），禁止“1 条 DoD 新建 1 个文件”；② 若使用 `[临时]` 并行切片，必须由 DAG 收尾集成票在 `declared-scope` 承接归并入领域模块并删除临时文件；③ Step 2 门②清单增加 1 行摘要：`测试资产净变化：常驻 +X / 修改 M / 删 -Y / 临时 Z（收口归零）`。 |
| [skills/implement/SKILL.md.tmpl](../skills/implement/SKILL.md.tmpl) & [templates/impl-log.md](../skills/shared/templates/impl-log.md) | ① Step 2 & 硬约束将「禁止删除既有测试」修订为「严禁未声明删除或弱化既有测试；`spec §3.1` 声明 `[删除]`/`[临时]` 删除前须先抽离现役共享断言至归属域测试」；② Step 3 明确向既有文件纯追加测试同样跑 `verify_issue.py red --selector`，免写映射；③ `impl-log.md`「测试改动与红线说明」补充记录声明式删除的覆盖转移去向。 |
| [skills/ai-review/SKILL.md.tmpl](../skills/ai-review/SKILL.md.tmpl) & [templates/dev-review-report.md](../skills/shared/templates/dev-review-report.md) | Step 3「测试质量与替代清理」扩充为「测试质量、防膨胀与替代清理」：① 对照 `review-handoff.json` 的 `test_disposition` 逐条复核 `declared-retire` / `contract-evolve`，覆盖缺失或断言弱化记 **BLOCKER**；② 核查无票号命名常驻文件、无退役墓碑脚本、无 `[临时]` 残留、无文档全文扫词脆弱断言；③ 评审报告模板新增简洁的「测试资产变化与处置核对」表。 |
| [skills/setup-dev/SKILL.md.tmpl](../skills/setup-dev/SKILL.md.tmpl) & [templates/agents-config.md](../skills/shared/templates/agents-config.md) | Step 1 汇总确认卡与默认配置模板纳入 `verify-policy.test-governance`（默认 `semantic-tiered`）与可选 `quarantine-file`。 |
| [skills/review/SKILL.md.tmpl](../skills/review/SKILL.md.tmpl) | Step 2 指标补记 `campaign test_delta`（净增/删/归并比），识别测试膨胀热点与反模式，沉淀至经验库。 |
| [skills/shared/templates/quarantine-list.yaml](../skills/shared/templates/quarantine-list.yaml) | 增加不可变 `registered-at`、可选 `last-verified-at`，并注明优先用例级隔离与严禁改写 `registered-at`。 |

> **构建与分发提醒**：修改任意 `SKILL.md.tmpl` 或 `shared/fragments/*.md` 后，必须运行 `node --experimental-strip-types skills/scripts/gen-skill-docs.ts` 重建 `SKILL.md`，再用 `--check` 与 `test_skill_injections.py` 校验，最后由用户决定是否 `bash ./sync.sh` 分发到各宿主。

---

## 7. 安全防线、对抗场景与明确不做（Non-Goals）

### 7.1 防止“放开合法删改”演变为“借口删测绕过”的四重防线

1. **门②冻结绑定**：只有经人类在门②确认、SHA256 冻结进 `tech-spec §3.1` 的 `[删除]` / `[临时]` 路径才在票级放行；实现者临场无权擅自删测（确需删测须发 `human-decision` 修订方案并重过门②）。
2. **AST/Diff 保守 `append-only`**：只要修改或删除既有测试函数体内的任何一行，立即退出 `append-only` 进入评审复核，绝不漏过「边加新用例边悄悄放宽旧断言」。
3. **强制上浮独立评审**：所有 `declared-retire` 与 `contract-evolve` 均由工具自动写入 `review-handoff.json`，独立 `/ai-review` 会话逐项核验“被删测试保护的现役行为已等价转移或随功能退役”。
4. **反合理化压力测试场景（补入 `skills/shared/scripts/tests/test_test_hygiene.py`）**：
   - 场景 A：修改既有测试文件时新增 1 个测试函数但同时把原有 `assertEqual` 改为 `assertTrue(True)` → 必须判定为 `contract-evolve`（不得判为 `append-only`）；
   - 场景 B：未在 `spec §3.1` 声明 `[删除]` 而在票内删除既有测试 → 必须硬 `FAIL`；
   - 场景 C：在 `spec §3.1` 声明 `[临时]` 但未在下游收尾票 `declared-scope` 覆盖 → `ticket_context.py check-plan` 必须 `ERROR`；
   - 场景 D：并行票建了 `[临时]` 文件但收尾票漏删 → `feature_closeout.py freeze` 必须硬 `FAIL`；
   - 场景 E：修改 `quarantine-file` 把历史条目的 `registered-at` 往后改 10 天或删后同名重建 → `process_check.py` 必须硬 `FAIL`。

### 7.2 明确不做（Non-Goals）

- **不引入覆盖率数字硬门**（如 >80%/90%）：沿用 [testing-practice-gap-analysis.md](testing-practice-gap-analysis.md) §3 结论，覆盖率硬指标会反向催生大量低价值测试膨胀。
- **不强制存量仓库一次性大迁目录**：通过 `forbid-added-globs` 增量棘轮锁死旧根目录，老文件只减不增、新文件强落分层目录，实现零痛感平滑迁移。
- **不引入第三方 AST/Lint 依赖**：保持纯 Python 3.8+ 标准库；具体语言的代码风格/重复度与执行器优化（如 pytest 目录分组、夹具工厂）归属各业务仓自身 `ARCH-CHECK.json` 与测试底座。

---

## 8. 三阶段实施计划与验证标准

### Phase 1：契约 Schema 与核心引擎底座（零影响现有流程）

- **改动文件**：
  - `skills/shared/references/agents-config.schema.json`、`skills/shared/scripts/agents_config.py`
  - `skills/shared/references/verification.schema.json`
  - `skills/shared/scripts/spec_tree.py`（支持 `[临时]` 动作）
  - **新增** `skills/shared/scripts/test_hygiene.py`
  - **新增** `skills/shared/scripts/tests/test_test_hygiene.py`（覆盖四态分类、AST `append-only` 反绕过、命名/根目录棘轮、`[临时]` 闭合、quarantine 防篡改与超期检查）
- **验收标准**：新增单测全绿 + 既有 `skills/shared/scripts/tests/` 全套回归零破坏；存量无 `test-governance` 配置 100% 通过 `agents_config.py validate`。

### Phase 2：四道门禁脚本接入

- **改动文件**：
  - `skills/shared/scripts/verify_issue.py`（`red --selector`）
  - `skills/shared/scripts/ticket_context.py`（`check-plan` 测试净变化摘要 + `[临时]` 下游归并闭合校验）
  - `skills/shared/scripts/process_check.py`（语义分层 `_check_test_changes`、`append-only` 见红校验、quarantine diff 防篡改、`test_disposition` 输出）
  - `skills/shared/scripts/feature_closeout.py`（`freeze` / `check` 接入 `check_candidate_hygiene`、`candidate.json` & `review-handoff.json` 透传 `test_delta` / `test_disposition`）
  - 扩充既有单测：`test_process_check.py`、`test_ticket_context.py`、`test_verify_issue.py`、`test_feature_closeout.py`（按本方案自身纪律：**原地扩展既有领域测试文件，不新建票号碎片文件**）
- **验收标准**：`mode: legacy` 与 `mode: semantic-tiered` 双向回归测试全绿；5 个对抗场景（§7.1 A–E）全部被确定性拦截。

### Phase 3：技能文档更新、一致性校验与实仓试点

- **改动文件**：
  - `skills/shared/fragments/dev-config.md`
  - `skills/tech-spec/SKILL.md.tmpl`、`skills/issue-split/SKILL.md.tmpl`、`skills/implement/SKILL.md.tmpl`、`skills/ai-review/SKILL.md.tmpl`、`skills/setup-dev/SKILL.md.tmpl`、`skills/review/SKILL.md.tmpl`
  - `skills/shared/templates/{tech-spec,issue,impl-log,dev-review-report,agents-config}.md`、`skills/shared/templates/quarantine-list.yaml`
  - 运行 `node --experimental-strip-types skills/scripts/gen-skill-docs.ts` 重建对应 `SKILL.md`
  - 更新 `skills/shared/scripts/tests/test_skill_injections.py`
- **验收标准**：
  1. `node --experimental-strip-types skills/scripts/gen-skill-docs.ts --check` 通过；
  2. `skills/shared/scripts/tests/` 全套通过且 `SKILL.md` 总 Token 增幅控制在极小范围（<3%）；
  3. 同步分发（`bash ./sync.sh`）后，在 `yufeng-pandu-agent` 启用 `verify-policy.test-governance`（配置 `forbid-added-globs: ["tests/*.py"]` 与 `quarantine-file: "tests/test_quarantine.yaml"`），完成首轮真实战役验证（验证 `append-only` 免映射、`declared-retire` 删除首批退役测试不再被硬拒、`[临时]` 切片收口归零）。
