# Orca 轻量宿主适配实施记录

基于 main，不恢复已放弃集成分支。保留已有未提交改动；无自动合并、提交、push。

## 实现

- 新增纯配置 orca_routes 与只读原生证明适配 orca_review；不创建调度器或状态数据库。
- dispatch.hosts.orca 增加四角色 primary/fallback；请求与实际模型显式区分并同时核对。
- 配置主监督/评审 Gemini high → Antigravity Opus high；开发 Sol high → Grok high → Antigravity Sonnet high → DSH DeepSeek Flash max。Opus/Sonnet 显式 high；后者原来未指定 effort，避免依赖不明确的默认值。
- 原生 Task spec 绑定 scope，worker_done body 绑定报告与候选；回执实时读取 worker-show/task-list。证明来源明确为 Orca local structured Dispatch，不假冒 Antigravity 底层会话证明。
- 身份保留 dispatch_id；原四宿主接口保持；Orca 静态 render 拒绝。资源清理时会话仍存在或观察失败即保留工作区。
- 原生不可用、远端/终端模式、失败/错误会话/非法路由/候选不一致均拒绝，不走 operator-attested 降级。

## 验证

9 组针对性测试共 224 例通过：orca routes 2、orca review 11、dispatch config 19、host adapters 15、agents config 15、review receipt 30、feature closeout 63、verify issue 38、process check 31。模板一致性与 diff check 通过。

真实本地 Orca Gemini worker：ctx_f8b6e74292e7。scope/result 为明确合成数据，不是业务候选。释放前后 read、write_review_binding、verify_review_session 均通过，原生requested=gemini-4-neon-high/high、effective=gemini-4-neon/high；证据在 orca-adapter-smoke-2026-12-02。此前 Opus 原生编排探测证据在 orca-probe-2026-12-02。

## 边界

未对真实业务 feature 签发正式验收通过；未逐一实测全部开发备用链。DeepSeek max 仍是待验证能力，配置存在不代表支持。其他业务仓须在冻结上下文前添加 Orca 配置并使用 host=orca，不能对历史冻结候选偷偷更换配置。项目 skill 只在 Orca 使用，不进入其他宿主全局同步列表。
