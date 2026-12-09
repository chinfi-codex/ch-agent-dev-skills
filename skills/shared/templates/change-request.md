---
doc_type: change-request
feature_module: <feature-module>
feature_slug: <feature-slug>
campaign_id: <campaign-id>
feature_summary: <feature-summary>
version: YYYY-MM-DD
upstream:
  prd: <baseline PRD 仓库相对路径；无则留空>
baseline_ac:
  retain: []             # 本轮仍受影响、必须在 candidate 重验的 baseline AC
  replace: {}            # 旧 AC -> 替代它的 AC-Dxx；旧 AC 不再单独验收
  retire: []             # 明确退出本轮及现行验收的 baseline AC
---

# Change Request：<变更名称>

> 本文件是 `/issue` 的输出格式模板，修改即时生效。仅填写适用章节，坚持最简实用原则（不额外增加无关校验或步骤）；代码文件变动树统一在 `/tech-spec` §3.1 维护，不在此处重复编写。

## 1. 基本信息与变更范围
- **对应 feature-slug**：
- **变更类型**：规则调整 / 交互优化 / 文案更新 / 入口调整 / 阈值调整 / 流程修补 / 其他
- **本次改动范围 & 为什么现在改**：
- **本次明确不改 & 刻意简化项**（明确不新增多余步骤/校验/兼容分支）：
- **用户感知与系统行为变化**（核心路径前后对比）：

## 2. 验收场景与边界

### Delta 验收场景
> 本 H3 标题为下游 `feature_closeout.py` 机器解析契约，严禁修改标题级别或字样。
> 使用 feature 内唯一且不复用的 `AC-D<序号>`；`acceptance-plan.yaml` 覆盖全部 `AC-Dxx` 与 `baseline_ac.retain`。
- AC-D01：Given <前置状态>，When <动作>，Then <量化预期>

- **真实必处理异常与边界**（其余通用失败直接报错，不堆砌兜底）：

## 3. 影响面、风险与兼容
- **影响面**（页面/接口/配置/权限/埋点/协作方，仅写受影响项）：
- **术语、指标口径或架构契约是否变化**：否 / 是（若变，术语同步 GLOSSARY；架构规则变更由 `/tech-spec` §3.2 承接）
- **兼容性风险与灰度 / 回滚建议**：
