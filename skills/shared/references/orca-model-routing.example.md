# Orca 角色模型路由示例

仅展示用户确认的意图，不自动激活，不覆盖已有宿主配置。启用时将 Orca 条目合入原 hosts 并将 dispatch.schema-version 设为 2；顶层 executor 保留兼容值，Orca 使用宿主级 orchestration。

```yaml
dispatch:
  schema-version: 2
  executor: subagent
  parallel-max: 2
  hosts:
    orca:
      executor: orchestration
      routes:
        neon:
          agent-cli: antigravity
          provider: google
          model: gemini-4-neon-high
          effort: high
        astra:
          agent-cli: codex
          provider: openai
          model: gpt-6.2-astra
          effort: high
        sol:
          agent-cli: codex
          provider: openai
          model: gpt-6.2-sol
          effort: high
        grok:
          agent-cli: grok
          provider: xai
          model: grok-4.7
          effort: high
        flash:
          agent-cli: dsh
          provider: deepseek-official
          model: deepseek-official/deepseek-flash
          effort: max
      roles:
        supervisor:
          primary: neon
          fallback:
            - astra
        supervisor-review:
          primary: neon
          fallback:
            - astra
        development:
          primary: sol
          fallback:
            - grok
            - flash
        development-escalated:
          primary: sol
          fallback:
            - grok
            - flash
```

## 能力核验

| 路由 | 来源 | 当前边界 |
| --- | --- | --- |
| neon | agy models | ID已列举，尚未真实launch验证 |
| astra / sol | 本机Codex模型缓存 | high已列举，尚未真实launch验证 |
| grok | grok models | ID已列举，尚未真实launch验证 |
| flash | 原宿主模型目录候选 | unavailable：DSH每次启动max覆盖未证明，禁止改全局profile或静默降级 |

provider表示路由账户意图；Orca没有独立--provider参数，须核实CLI账户与模型路由。结构校验不代表可启动，不可将此示例当实时能力目录。监督和评审共享模型链但使用独立会话；开发升档采用同链，不表示fallback能力更强。当前会话不会因配置自动切模型。

启用前运行 orca_cli.py probe 和 orca_dispatch.py plan，完整参数见 [运行协议](orca-orchestration.md)。catalog按route-id记录实际 agent-cli/provider/model/efforts；DeepSeek未核实前不能登记max可用。缺协调身份返回coordinator_unbound；缺真实会话绑定时评审unsupported，保留原信任门禁。
