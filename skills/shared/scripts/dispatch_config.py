#!/usr/bin/env python3
"""Validate, resolve, and render role-based host dispatch configuration."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Direct ``python3 -I path/to/dispatch_config.py`` must still resolve siblings.
_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from process_check import InputError, read_first_yaml_block

HOSTS = ("codex", "claude-code", "zcode", "dsh", "orca")
EXECUTION_HOSTS = HOSTS
TIERS = ("default", "escalated")
EFFORTS = {"low", "medium", "high", "xhigh", "max", "ultra", "disabled", "enabled", "off"}
ABSTRACT_MODELS = {"default", "escalated", "economy", "main", "inherit"}


class ConfigError(ValueError):
    pass


def _mapping(value, path: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{path} 必须是映射")
    return value


def _keys(value: dict, allowed: set[str], path: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ConfigError(f"{path} 含未知字段: {', '.join(unknown)}")


def _model(value, host: str, path: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ConfigError(f"{path} 必须是不带首尾空白的具体模型 ID")
    if value.lower() in ABSTRACT_MODELS or any(c in value for c in "<>[]{}") or any(c.isspace() for c in value):
        raise ConfigError(f"{path} 不是具体模型 ID: {value}")
    if host in {"zcode", "dsh"}:
        parts = value.split("/")
        if ((host == "dsh" and len(parts) != 2)
                or (host == "zcode" and len(parts) < 2) or not all(parts)):
            raise ConfigError(f"{path} 必须使用 <provider>/<model> 完整路由")
    elif host == "codex":
        # Codex 可写具体模型 ID，也可写 <namespace>/<route> 形式的路由组；
        # 这里只管语法，是否真实存在仍由实时目录校验。
        parts = value.split("/")
        if len(parts) > 2 or not all(parts):
            raise ConfigError(f"{path} 必须是具体模型 ID 或 <namespace>/<route>")
    elif "/" in value:
        raise ConfigError(f"{path} 不得包含宿主 provider 前缀")
    return value


def _route(value: dict, host: str, path: str) -> dict:
    value = _mapping(value, path)
    _keys(value, {"model", "effort"}, path)
    if set(value) != {"model", "effort"}:
        raise ConfigError(f"{path} 必须同时填写 model 与 effort")
    model = _model(value["model"], host, f"{path}.model")
    effort = value["effort"]
    if not isinstance(effort, str) or effort not in EFFORTS:
        raise ConfigError(f"{path}.effort 无效: {effort!r}")
    return {"model": model, "effort": effort}


def validate(config: dict, catalogs: dict | None = None, *, host: str | None = None) -> dict:
    """Validate one execution host, or all hosts for an explicit config audit."""
    dispatch = _mapping(config.get("dispatch"), "dispatch")
    if "model" in dispatch:
        raise ConfigError("dispatch.model 已废止；请迁移为 dispatch.hosts.<宿主>.supervisor-review / development")
    _keys(dispatch, {"schema-version", "executor", "parallel-max", "hosts"}, "dispatch")
    schema = dispatch.get("schema-version")
    if type(schema) is not int or schema not in (1, 2):
        raise ConfigError("dispatch.schema-version 必须为 1 或 2")
    if dispatch.get("executor") != "subagent":
        raise ConfigError("dispatch.executor 必须为 subagent")
    parallel = dispatch.get("parallel-max")
    if not isinstance(parallel, int) or isinstance(parallel, bool) or parallel < 1:
        raise ConfigError("dispatch.parallel-max 必须是正整数")
    hosts = _mapping(dispatch.get("hosts"), "dispatch.hosts")
    if not hosts:
        raise ConfigError("dispatch.hosts 至少配置一个宿主")
    unknown = sorted(set(hosts) - set(EXECUTION_HOSTS))
    if unknown:
        raise ConfigError(f"dispatch.hosts 含未知宿主: {', '.join(unknown)}")

    if host is not None:
        if host not in EXECUTION_HOSTS:
            raise ConfigError(f"未知宿主: {host}")
        if host not in hosts:
            raise ConfigError(f"当前宿主 {host} 未配置；不得跨宿主套用模型")
        hosts = {host: hosts[host]}

    if schema == 1 and "orca" in hosts:
        raise ConfigError("Orca 需要 dispatch.schema-version=2")

    validated = {"schema-version": schema, "executor": "subagent", "parallel-max": parallel, "hosts": {}}
    for host, raw_host in hosts.items():
        path = f"dispatch.hosts.{host}"
        host_config = _mapping(raw_host, path)
        if host == "orca":
            import orca_routes
            if catalogs is not None and (not isinstance(catalogs, dict)
                                         or not isinstance(catalogs.get("orca"), dict)):
                raise ConfigError("缺少 catalogs.orca")
            validated["hosts"][host] = orca_routes.validate_host(
                host_config, catalogs["orca"] if catalogs is not None else None,
                efforts=EFFORTS, abstract_models=ABSTRACT_MODELS, error=ConfigError)
            continue
        _keys(host_config, {"supervisor-review", "supervisor", "development", "native_session_command"}, path)
        if not {"supervisor-review", "development"} <= set(host_config):
            raise ConfigError(f"{path} 必须同时配置 supervisor-review 与 development")
        supervisor = _route(host_config["supervisor-review"], host, f"{path}.supervisor-review")
        main_route = None
        if "supervisor" in host_config:
            if host != "codex":
                raise ConfigError(f"{path}.supervisor 仅用于 Codex 主会话")
            main_route = _route(host_config["supervisor"], host, f"{path}.supervisor")
        raw_development = _mapping(host_config["development"], f"{path}.development")
        _keys(raw_development, set(TIERS), f"{path}.development")
        if set(raw_development) != set(TIERS):
            raise ConfigError(f"{path}.development 必须同时配置 default 与 escalated")
        development = {
            tier: _route(raw_development[tier], host, f"{path}.development.{tier}")
            for tier in TIERS
        }
        routes = {"supervisor-review": supervisor, **development}
        if main_route is not None:
            routes["supervisor"] = main_route
        for role, route in routes.items():
            if catalogs is None:
                continue
            host_catalog = _mapping(catalogs.get(host), f"catalogs.{host}")
            efforts = host_catalog.get(route["model"])
            if efforts is None:
                raise ConfigError(f"{host} 模型目录中不存在 {route['model']}（{role}）")
            if route["effort"] not in efforts:
                raise ConfigError(f"{host}/{route['model']} 不支持 effort={route['effort']}（{role}）")
        validated["hosts"][host] = {"supervisor-review": supervisor, "development": development}
        if main_route is not None:
            validated["hosts"][host]["supervisor"] = main_route
        native_command = host_config.get("native_session_command")
        if native_command is not None:
            if host != "dsh":
                raise ConfigError(f"{path}.native_session_command 仅用于 DSH 原生会话核验")
            if not isinstance(native_command, str) or not native_command.strip() or any(c in native_command for c in ("\x00", "\r", "\n")):
                raise ConfigError(f"{path}.native_session_command 必须是单行非空命令")
            validated["hosts"][host]["native_session_command"] = native_command.strip()
    return validated


def load(path: Path, *, host: str | None = None) -> dict:
    return validate(read_first_yaml_block(path), host=host)


def _split_route(route: dict) -> tuple[str, str]:
    return tuple(route["model"].split("/", 1))


def resolve(dispatch: dict, host: str, role: str, tier: str = "default") -> dict:
    if host not in dispatch["hosts"]:
        raise ConfigError(f"当前宿主 {host} 未配置；不得跨宿主套用模型")
    if role not in {"supervisor", "review", "development"}:
        raise ConfigError(f"未知执行角色: {role}")
    if tier not in TIERS:
        raise ConfigError(f"未知开发档位: {tier}")
    host_config = dispatch["hosts"][host]
    if host == "orca":
        import orca_routes
        return orca_routes.resolve_host(host_config, role, tier)
    config_role = "development" if role == "development" else "supervisor-review"
    if role == "supervisor" and "supervisor" in host_config:
        config_role = "supervisor"
    route = host_config[config_role][tier] if role == "development" else host_config[config_role]
    context = "current-session" if role == "supervisor" else "independent-subagent"
    result = {
        "host": host,
        "role": role,
        "config-role": config_role,
        "context": context,
        "model": route["model"],
        "effort": route["effort"],
    }
    if role == "development":
        result["tier"] = tier
    native = {}
    if host == "codex":
        native = {"model": route["model"], "model_reasoning_effort": route["effort"]}
        if context != "current-session":
            native["agent_type"] = "development-escalated" if role == "development" and tier == "escalated" else config_role
    elif host == "claude-code":
        native = {"model": route["model"], "effortLevel" if context == "current-session" else "effort": route["effort"]}
        if context != "current-session":
            native["subagent_type"] = "development-escalated" if role == "development" and tier == "escalated" else config_role
    elif host == "zcode":
        native = {"model": route["model"], "thoughtLevel": route["effort"]}
        if context != "current-session":
            native["subagent_type"] = "development-escalated" if role == "development" and tier == "escalated" else config_role
    else:
        provider, model = _split_route(route)
        native = {"provider": provider, "model": model, "reasoningEffort" if context == "current-session" else "reasoning_effort": route["effort"]}
    result["native"] = native
    return result


def _agent_markdown(host: str, name: str, route: dict, description: str, body: str) -> str:
    effort_key = "thoughtLevel" if host == "zcode" else "effort"
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {json.dumps(description, ensure_ascii=False)}\n"
        f"model: {route['model']}\n"
        f"{effort_key}: {route['effort']}\n"
        "---\n"
        f"{body.strip()}\n"
    )


def render(dispatch: dict, host: str, dsh_profile: str = "headless") -> dict[str, str]:
    if host not in dispatch["hosts"]:
        raise ConfigError(f"当前宿主 {host} 未配置；不得跨宿主套用模型")
    if host == "orca":
        raise ConfigError("Orca 不支持静态原生角色渲染；需使用编排执行器")
    host_config = dispatch["hosts"][host]
    if host == "orca":
        raise ConfigError("Orca uses native worker-start, not static render")
    supervisor = host_config["supervisor-review"]
    routes = {
        "supervisor-review": supervisor,
        "development": host_config["development"]["default"],
        "development-escalated": host_config["development"]["escalated"],
    }
    descriptions = {
        "supervisor-review": "独立 code review / 符合性核对；只评不改，使用监督评审模型。",
        "development": "独立 /implement 开发会话；在指定 worktree 实现、测试并落证据。",
        "development-escalated": "独立 /implement 升档开发会话；在指定 worktree 实现、测试并落证据。",
    }
    bodies = {
        "supervisor-review": "你是独立评审对话。先按派发提示词加载 ai-review skill 并严格执行；只评不改，除指定评审报告外不写文件，不参与实现。返回结构化 receipt 候选和真实会话句柄；需要人裁决时只返回未持久化 human-decision 请求，不直接问人、不写票或事件。",
        "development": "你是被派发的开发实现对话。先按派发提示词加载 implement skill 并严格执行；只在指定 worktree 改动，使用 verify_issue 真实执行测试并生成机器证据，独立评审后只到 MR ready，不合并、不清场。需要人裁决时只返回未持久化 human-decision 请求，不直接问人；成功或阻塞都结构化回报并保留 dispatch/session 句柄。",
        "development-escalated": "你是被派发的升档开发实现对话。先按派发提示词加载 implement skill 并严格执行；只在指定 worktree 改动，使用 verify_issue 真实执行测试并生成机器证据，独立评审后只到 MR ready，不合并、不清场。需要人裁决时只返回未持久化 human-decision 请求，不直接问人；成功或阻塞都结构化回报并保留 dispatch/session 句柄。",
    }
    if host in {"claude-code", "zcode"}:
        files = {
            f"agents/{name}.md": _agent_markdown(host, name, route, descriptions[name], bodies[name])
            for name, route in routes.items()
        }
        if host == "claude-code":
            files["settings.json"] = json.dumps(
                {"model": supervisor["model"], "effortLevel": supervisor["effort"]},
                ensure_ascii=False,
                indent=2,
            ) + "\n"
        return files
    if host == "codex":
        main_route = host_config.get("supervisor", supervisor)
        config = [f'model = "{main_route["model"]}"', f'model_reasoning_effort = "{main_route["effort"]}"', ""]
        files = {}
        for name, route in routes.items():
            config.extend([
                f"[agents.{name}]",
                f'description = "{descriptions[name]}"',
                f'config_file = "agents/{name}.toml"',
                "",
            ])
            files[f"agents/{name}.toml"] = (
                f'model = "{route["model"]}"\n'
                f'model_reasoning_effort = "{route["effort"]}"\n'
            )
        files["config.toml"] = "\n".join(config)
        return files
    provider, supervisor_model = _split_route(supervisor)
    allowed = []
    for route in (
        supervisor,
        host_config["development"]["default"],
        host_config["development"]["escalated"],
    ):
        route_provider, route_model = _split_route(route)
        entry = {"provider": route_provider, "model": route_model}
        if entry not in allowed:
            allowed.append(entry)
    lines = [
        "- id: agent-default-model",
        "  name: '@deepseek-ai/dsh-agent-default-model'",
        "  config:",
        f"    provider: {provider}",
        f"    model: {supervisor_model}",
        f"    reasoningEffort: {supervisor['effort']}",
        "- id: tool-subagent",
        "  name: '@deepseek-ai/dsh-tool-subagent'",
        "  config:",
        "    provider: spawn",
        "    toolName: subagent",
        "    modelSelectionSettings: true",
    ]
    settings = [
        "- id: subagent-model-selection-settings",
        "  name: '@deepseek-ai/dsh-tool-subagent/model-selection-settings'",
        "  config:",
        "    enabled: true",
        "    allowedModels:",
    ]
    for route in allowed:
        settings.extend([
            f"      - provider: {route['provider']}",
            f"        model: {route['model']}",
        ])
    if dsh_profile == "headless":
        lines.append("- insert:")
        lines.extend(f"    {line}" if line else "" for line in settings)
    elif dsh_profile == "desktop":
        lines.extend(settings)
    else:
        raise ConfigError(f"未知 DSH profile 类型: {dsh_profile}")
    return {"cordis.patch.yml": "\n".join(lines) + "\n"}


def check_rendered(files: dict[str, str], output: Path) -> list[str]:
    """Return generated native role files whose on-disk content is missing or stale."""
    drift = []
    for relative, content in files.items():
        path = output / relative
        try:
            current = path.read_text(encoding="utf-8")
        except OSError:
            current = None
        if current != content:
            drift.append(relative)
    return drift


def write_rendered(files: dict[str, str], output: Path) -> list[str]:
    written = []
    for relative, content in files.items():
        path = output / relative
        if path.exists() and path.read_text(encoding="utf-8") != content:
            raise ConfigError(f"拒绝覆盖已有不同配置: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        written.append(str(path))
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "resolve", "render"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--host", choices=EXECUTION_HOSTS)
    parser.add_argument("--role", choices=("supervisor", "review", "development"))
    parser.add_argument("--tier", choices=TIERS, default="default")
    parser.add_argument("--catalog", type=Path, help="可选：{host: {model: [effort...]}} 实时模型目录")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check", action="store_true", help="render：只读检查原生角色是否缺失或过期")
    parser.add_argument("--dsh-profile", choices=("headless", "desktop"), default="headless")
    args = parser.parse_args(argv)
    try:
        catalogs = json.loads(args.catalog.read_text(encoding="utf-8")) if args.catalog else None
        if not args.host:
            raise ConfigError(f"{args.command} 必须指定 --host（当前执行宿主）")
        dispatch = validate(read_first_yaml_block(args.config), catalogs, host=args.host)
        if args.command == "validate":
            result = {"ok": True, "hosts": sorted(dispatch["hosts"])}
        else:
            if not args.host:
                raise ConfigError(f"{args.command} 必须指定 --host")
            if args.command == "resolve":
                if not args.role:
                    raise ConfigError("resolve 必须指定 --role")
                result = resolve(dispatch, args.host, args.role, args.tier)
            else:
                if not args.output:
                    raise ConfigError("render 必须指定 --output")
                rendered = render(dispatch, args.host, args.dsh_profile)
                if args.check:
                    drift = check_rendered(rendered, args.output)
                    result = {"ok": not drift, "host": args.host, "drift": drift}
                else:
                    result = {"ok": True, "files": write_rendered(rendered, args.output)}
        if args.check and args.command != "render":
            raise ConfigError("--check 仅适用于 render")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.check and not result["ok"]:
            return 1
        return 0
    except (ConfigError, InputError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
