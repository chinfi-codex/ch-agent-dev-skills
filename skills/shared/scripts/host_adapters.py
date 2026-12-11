#!/usr/bin/env python3
"""Canonical capability, session-resource, and independent-review probes.

Configuration declares intent; it never proves a capability. Destructive
consumers preserve resources when an active or unknown session owns them,
while explicitly ``inactive`` sessions no longer block worktree cleanup.
Cross-host terminal-title base64 steganography and app-server RPC title
readbacks have been removed; Orca delegates to ``orca_review`` for live
structured-dispatch proof, and other hosts enforce objective session/role
isolation and exact candidate/report bindings.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

HOSTS = ("claude-code", "codex", "dsh")
ALIASES = {
    "claude": "claude-code",
    "claude-code": "claude-code",
    "deepseek": "dsh",
    "dsh": "dsh",
    "codex": "codex",
    "zcode": "zcode",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "orca": "orca",
}
STATE_HOST = {"claude-code": "claude", "codex": "codex", "dsh": "deepseek"}
CAPABILITIES = (
    "independent_session",
    "resume_session",
    "session_activity",
    "worktree_reachable",
    "browser",
    "runtime",
)
STATUSES = ("declared", "available", "unavailable", "unknown")


class HostCapabilityError(RuntimeError):
    pass


def canonical_host(host):
    try:
        return ALIASES[str(host).strip().lower()]
    except (KeyError, AttributeError):
        raise HostCapabilityError("未知宿主：%r" % (host,))


def _host_config(config, host):
    if not isinstance(config, dict):
        return {}
    if host in config and isinstance(config[host], dict):
        return config[host]
    dispatch = config.get("dispatch") or {}
    hosts = dispatch.get("hosts") or {}
    return hosts.get(host) or {}


def _declaration(config, capability):
    capabilities = config.get("capabilities") or config.get("capability") or {}
    value = capabilities.get(capability, capabilities.get(capability.replace("_", "-")))
    if value is None and capability in config:
        value = config[capability]
    return value


def _probe_value(value, context):
    if callable(value):
        try:
            value = value(context)
        except Exception as exc:
            return "unknown", {"error": str(exc)}
    if isinstance(value, dict):
        status = value.get("status")
        if status not in STATUSES:
            return "unknown", {"error": "invalid probe status", "evidence": copy.deepcopy(value)}
        return status, {"evidence": copy.deepcopy(value)}
    if value is True:
        return "available", {}
    if value is False:
        return "unavailable", {}
    return "unknown", {}


def probe_host(host, config=None, probes=None, context=None):
    """Probe one canonical host without inferring availability from model config."""
    host = canonical_host(host)
    host_cfg = _host_config(config, host)
    probes = probes or {}
    context = dict(context or {}, host=host, config=host_cfg)
    capabilities, evidence = {}, {}
    for capability in CAPABILITIES:
        declared = _declaration(host_cfg, capability)
        if capability in probes:
            status, details = _probe_value(probes[capability], context)
        elif isinstance(declared, dict) and declared.get("probe") is not None:
            status, details = _probe_value(declared.get("probe"), context)
        elif declared is False:
            status, details = "unavailable", {"source": "explicit-config"}
        elif declared is not None:
            status, details = "declared", {"source": "config-not-proof"}
        else:
            status, details = "unknown", {"source": "no-real-probe"}
        capabilities[capability] = status
        evidence[capability] = details
    return {
        "host": host,
        "capabilities": capabilities,
        "evidence": evidence,
        "model_config_present": bool(host_cfg.get("model") or host_cfg.get("development") or host_cfg.get("roles")),
        "ok": True,
    }


def probe_all(config=None, probes=None, context=None):
    return {host: probe_host(host, config, (probes or {}).get(host), context) for host in HOSTS}


def independent_review_allowed(host, config=None, probes=None):
    return probe_host(host, config, probes)["capabilities"]["independent_session"] == "available"


def require_independent_review(host, config=None, probes=None):
    result = probe_host(host, config, probes)
    status = result["capabilities"]["independent_session"]
    if status != "available":
        raise HostCapabilityError("宿主 %s 的独立会话能力为 %s；禁止在实现同一上下文自评" % (host, status))
    return result


def _read_state(host, probes=None):
    """Legacy session-title.json bindings have been retired.

    Callers may still pass explicit observed session records via ``probes``
    (keyed by canonical host or ``STATE_HOST[host]``).
    """
    if isinstance(probes, dict):
        data = probes.get(host)
        if data is None:
            data = probes.get(STATE_HOST.get(host))
        if isinstance(data, dict):
            return data.get("sessions") if isinstance(data.get("sessions"), dict) else data
    return {}


def _same_path(left, right):
    if not left or not right:
        return False
    try:
        return Path(left).expanduser().resolve() == Path(right).expanduser().resolve()
    except (OSError, RuntimeError):
        return False


def _binding_issue(binding):
    value = str(binding.get("issue") or "")
    if not value:
        return None
    name = Path(value).stem
    match = re.search(r"issue-\d+[a-z0-9]*", name, re.I)
    return match.group(0).lower() if match else value.lower()


def _relevant(binding, repo, subject, worktrees):
    if binding.get("released_at"):
        return False
    bound_root = binding.get("repo_root") or binding.get("repo")
    bound_worktree = binding.get("worktree")
    root_match = _same_path(bound_root, repo)
    worktree_match = any(_same_path(bound_worktree, path) for path in worktrees)
    if not root_match and not worktree_match:
        return False
    feature = str(binding.get("feature") or "").split("features/")[-1].strip("/")
    if subject.get("kind") == "issue":
        if binding.get("issue") and _binding_issue(binding) != subject.get("id"):
            return False
        if feature and feature != subject.get("feature"):
            return False
    elif feature and feature != subject.get("feature"):
        return False
    return True


def _observed_activity(binding):
    """Only an explicit host observation is evidence; timestamps are not liveness."""
    value = binding.get("session_activity")
    if isinstance(value, dict):
        return value.get("status") if value.get("status") in ("active", "inactive", "unknown") else "unknown"
    if value in ("active", "inactive"):
        return value
    return "unknown"


def session_resource_state(repo, subject, worktrees=(), config=None, probes=None):
    """Project session bindings; active/unknown block cleanup, inactive does not."""
    repo = Path(repo).resolve()
    worktrees = list(worktrees)
    sessions, blockers = [], []
    for host in HOSTS:
        try:
            bindings = _read_state(host, probes=probes)
        except HostCapabilityError as exc:
            blockers.append(str(exc))
            continue
        for key, binding in bindings.items():
            if not isinstance(binding, dict) or not _relevant(binding, repo, subject, worktrees):
                continue
            activity = _observed_activity(binding)
            capability = "available" if activity in ("active", "inactive") else "unknown"
            worktree = binding.get("worktree")
            reachable = "available" if worktree and Path(worktree).exists() else "unknown"
            record = {
                "session": key,
                "host": host,
                "issue": _binding_issue(binding),
                "worktree": worktree,
                "branch": binding.get("branch"),
                "bound_at": binding.get("bound_at"),
                "last_seen": binding.get("last_seen"),
                "revision": binding.get("revision"),
                "session_activity": activity,
                "capabilities": {"session_activity": capability, "worktree_reachable": reachable},
            }
            sessions.append(record)
            if activity == "active":
                blockers.append("活动会话仍绑定资源：%s" % key)
            elif activity == "inactive":
                continue
            else:
                blockers.append("会话活性未知，阻止删除 worktree：%s" % key)
            if host in ("codex", "dsh") and reachable != "available":
                blockers.append("Codex/DSH 外部 worktree 不可达，保留唯一分支：%s" % key)
    dispatch_hosts = ((config or {}).get("dispatch") or {}).get("hosts") or {}
    if "orca" in dispatch_hosts and worktrees:
        import orca_review

        blockers.extend(orca_review.resource_blockers(worktrees))
    return {
        "status": "blocked" if blockers else "available",
        "sessions": sessions,
        "blockers": list(dict.fromkeys(blockers)),
    }


def preservation_requirements(host, capabilities, unique_branch=True):
    """Return conservative branch/worktree policy for external host resources."""
    host = canonical_host(host)
    values = capabilities.get("capabilities", capabilities)
    preserve_branch = bool(
        unique_branch and host in ("codex", "dsh") and values.get("worktree_reachable") != "available"
    )
    block_worktree = values.get("session_activity") != "available"
    return {
        "preserve_branch": preserve_branch,
        "block_worktree": block_worktree,
        "reason": "外部能力不可证" if preserve_branch or block_worktree else None,
    }


# ---------- Independent review-session verification ----------

def _session_id(value):
    if not isinstance(value, dict):
        return None
    return value.get("session") or value.get("session_id") or value.get("sessionId") or value.get("threadId") or value.get("id")


def _review_binding(*values):
    keys = (
        "review_id", "round", "issue", "feature", "head", "tree",
        "report_sha256", "context_digest", "repo", "worktree", "stack_base",
        "review_scope", "incremental_base",
    )
    result = {}
    for value in values:
        if not isinstance(value, dict):
            continue
        nested = value.get("review") or value.get("review_binding") or {}
        for source in (nested, value.get("metadata") or {}, value):
            if not isinstance(source, dict):
                continue
            for key in keys:
                if key in source and source[key] is not None:
                    result[key] = source[key]
    return result


def _require_review_binding(binding):
    if not binding:
        raise HostCapabilityError("缺少本次评审绑定")
    if not (
        binding.get("review_id")
        or (binding.get("round") is not None and binding.get("head"))
        or (binding.get("head") and binding.get("report_sha256"))
    ):
        raise HostCapabilityError("本次评审绑定需要 review_id，或 round+head / head+report_sha256")


def _native_digest(record, binding):
    payload = json.dumps(
        {"session": record, "review": binding},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _check_separation(host, reviewer, implementer):
    if not isinstance(reviewer, dict) or not isinstance(implementer, dict):
        raise HostCapabilityError("reviewer/implementer 必须是对象")
    reviewer_session = _session_id(reviewer)
    implementer_session = _session_id(implementer)
    if not reviewer_session or not implementer_session or reviewer_session == implementer_session:
        raise HostCapabilityError("reviewer 与 implementer 必须是不同的真实 session（different sessions）")
    if reviewer.get("host") and canonical_host(reviewer["host"]) != host:
        raise HostCapabilityError("reviewer host 与核验宿主不一致")
    reviewer_agent = str(reviewer.get("agent") or reviewer.get("role") or "").replace("_", "-").lower()
    implementer_agent = str(implementer.get("agent") or implementer.get("role") or "").replace("_", "-").lower()
    if reviewer_agent not in ("review", "supervisor-review"):
        raise HostCapabilityError("reviewer 必须是 review/supervisor-review 角色")
    if implementer_agent and reviewer_agent == implementer_agent:
        raise HostCapabilityError("实现角色不能冒充评审角色（different agents）")
    return reviewer_session, reviewer_agent


def write_review_binding(host, reviewer, implementer, review, config=None):
    """Record or verify independent review binding without title steganography."""
    host = canonical_host(host)
    if not isinstance(review, dict):
        raise HostCapabilityError("review 必须是对象")
    session_id, role = _check_separation(host, reviewer, implementer)
    binding = _review_binding(review)
    _require_review_binding(binding)
    if host == "orca":
        import orca_review

        try:
            return orca_review.write_binding(reviewer, implementer, binding, config)
        except (HostCapabilityError, OSError, ValueError, subprocess.SubprocessError) as exc:
            raise HostCapabilityError("Orca 评审绑定核验失败：" + str(exc)) from exc
    record = {
        "session": session_id,
        "host": host,
        "role": role,
        "model": reviewer.get("model"),
        "effort": reviewer.get("effort"),
        "review": binding,
    }
    return {
        "ok": True,
        "written": True,
        "requires_native_apply": False,
        "host": host,
        "session": session_id,
        "review": binding,
        "channel": "session-isolated",
        "native_session": record,
    }


def verify_review_session(host, reviewer, implementer, native_proof=None, config=None):
    """Verify writer/reviewer session isolation (and live Orca runtime proof for Orca)."""
    host = canonical_host(host)
    native_proof = native_proof or {}
    if not isinstance(native_proof, dict):
        raise HostCapabilityError("native_proof 必须是对象")
    reviewer_session, role = _check_separation(host, reviewer, implementer)
    expected_binding = _review_binding(reviewer, native_proof)
    _require_review_binding(expected_binding)
    if native_proof.get("host") and canonical_host(native_proof["host"]) != host:
        raise HostCapabilityError("native proof host 不匹配")
    if native_proof.get("session") and native_proof["session"] != reviewer_session:
        raise HostCapabilityError("native proof session 不匹配")
    if host == "orca":
        import orca_review

        try:
            record = orca_review.read(reviewer, config)
        except (HostCapabilityError, OSError, ValueError, subprocess.SubprocessError) as exc:
            raise HostCapabilityError("host-verified 拒绝：无法原生证明 Orca reviewer session：" + str(exc)) from exc
        actual_binding = _review_binding(record)
        _require_review_binding(actual_binding)
        for key, expected in expected_binding.items():
            if actual_binding.get(key) != expected:
                raise HostCapabilityError("Orca 原生 session 未绑定本次评审字段：" + key)
        digest = _native_digest(record, expected_binding)
        supplied = native_proof.get("native_hash") or native_proof.get("proof_sha256")
        if supplied and supplied != digest:
            raise HostCapabilityError("native proof/hash 与实时 Orca session 不匹配")
        return {
            "ok": True,
            "verified": True,
            "verification": "host-verified",
            "proof_source": "orca-local-structured-dispatch",
            "cooperative": False,
            "host": host,
            "session": reviewer_session,
            "role": record.get("role") or role,
            "review": expected_binding,
            "native_hash": digest,
            "native_session": record,
        }
    record = {
        "session": reviewer_session,
        "host": host,
        "role": role,
        "model": reviewer.get("model"),
        "effort": reviewer.get("effort"),
        "review": expected_binding,
    }
    digest = _native_digest(record, expected_binding)
    trust = ((config or {}).get("enforcement") or {}).get("review-trust", "session-isolated")
    verification = "operator-attested" if trust == "operator-attested" else "session-isolated"
    return {
        "ok": True,
        "verified": True,
        "verification": verification,
        "cooperative": verification == "operator-attested",
        "host": host,
        "session": reviewer_session,
        "role": role,
        "review": expected_binding,
        "native_hash": digest,
        "native_session": record,
    }
