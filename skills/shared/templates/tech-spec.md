---
doc_type: tech-spec
feature_module: <feature-module>
feature_slug: <feature-slug>
campaign_id: <campaign-id>
feature_summary: <feature-summary>
version: YYYY-MM-DD
status: 草稿        # 草稿 | 已确认（待拆解）—— /issue-split 以 status = 已确认（待拆解） 为开工门禁
spec-tree-version: 1   # 3.1 文档树机器契约版本；/issue-split 树↔scope 闭合校验与票级方案切片以此为开关
supersedes:          # 可空：整体取代的旧 tech-spec 文件名
upstream:            # 标准路径：定稿 PRD（pd-review-report 可选）；小变更路径：change-request
  prd: <PRD 文件名或 change-request 文件名>
  pd-review-report: <可选，未使用独立二审则删此行>
---

> 写作成本：用稳定 ID 与来源引用承接上游事实，不复述上游整段正文。完整行为、边界与断言不得省略。

# Tech Spec：<feature_name>

## 1. 目标与范围

简述本次技术方案覆盖与不覆盖的边界（对齐 PRD / change-request，不自行扩大）。

## 2. 现状盘点（自查事实）

与本次相关的模块、接口与数据流（标明 `file:symbol`）。

### 2.1 How / Why 证据边界（按需）

| 类型 | 内联证据或归档报告 / 相关版本 | 主要结论（边界 / Preserve / Change / Avoid / Risk） | 未决项 |
| --- | --- | --- | --- |
| How | `<内联或 research/*.md>` / `<SHA>` | | |
| Why | `<按需填写>` | | |

## 3. 方案设计

### 3.1 模块拆解与文档树（`spec-tree-version: 1`）

先简述模块职责，再以机器可解析文档树列全预计触碰文件（含测试、删除旧实现与规则文件）。文件行固定 `<仓库相对路径> [新增|修改|删除] <一句话计划变动逻辑>`，目录行以 `/` 结尾，禁 glob/绝对路径/重复路径。

```text
<repo>/
  services/order/                      # 订单模块
    order_service.py      [修改] close_order() 增加幂等键校验
    idempotency.py        [新增] 幂等键生成与校验工具
  tests/order/
    test_order_close.py   [修改] 新增幂等重试用例 2 条
```

### 3.2 架构与依赖边界影响（无则写「无」）

| 层 / 组 / 文档 | 动作(new\|modify\|retire) | 路径 / 规则 ID | 说明与承接票 |
| --- | --- | --- | --- |

### 3.3 数据与存储 / 3.4 关键流程（主路径 + 失败路径）

### 3.5 决策性片段（可选）

仅放比散文更精确的协议/状态机/reducer/schema/type shape（标明来源：原型 verdict 或 3.7），不写业务实现。

### 3.6 承重决策与候选综合

无实质架构分叉时写「无实质替代，理由：……」。有分叉时用稳定 `DEC-ID` 记录：

| DEC-ID | 问题与准则 | 候选对比 | Base + 复用锚点 | Graft / 拒绝理由 | 证伪触发 |
| --- | --- | --- | --- | --- | --- |

### 3.7 公共接口 Usage 与调用点迁移（纯内部变更写「不适用」）

| 接口 / DEC-ID | 真实消费者与最小用法 | 输入/输出/error/并发语义 | 现存调用点(keep/migrate/delete)与测试 | 未穷举说明 |
| --- | --- | --- | --- | --- |

## 4. 约束与假设（分栏，不得混写）

| 类型 | 条目 | 依据（约束）/ 证伪后调整方式（假设） |
|---|---|---|

## 5. 测试策略与功能验收计划

- **TDD 接缝与 DoD 草案**：列出先写测试的接缝、测试形态与可自动判定的 DoD 命令草案。
- **功能验收计划（§5.1）**：唯一真源为同目录 `acceptance-plan.yaml`（v2，绑定需求文档 SHA256，分离 `executor` 与 `oracle`，带量化断言与人工原因），本文不另维护第二份手工表格。

## 6. 影响面、风险与待确认项

受影响模块/协议、缓解措施，以及拷打后仍开放的 `待确认` 条目（含影响与默认走向）。
