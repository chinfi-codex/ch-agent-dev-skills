#!/usr/bin/env python3
"""Execute ticket DoD + fast commands and emit hash-backed v2 evidence.

Expected lazy-loaded shared APIs (kept small so this module has no v1 fallback):
  ticket_context.parse_issue(issue_path) -> mapping/object with issue id and dod
  ticket_context.context(issue_path, repo) -> mapping/object with base/head/tree
  agents_config.load(root_or_issue) -> configuration mapping
  agents_config.fast(config) -> non-empty command (quality-gate.fast is accepted)

Only ``run`` executes the parsed DoD and the configured fast command.  ``red``
records a real first assertion failure for newly added tests. ``bug-regression``
uses a disposable detached worktree for caller-supplied revert/restore commands;
it never resets, restores, or stashes the ticket worktree.  ``run-candidate``
replays each frozen ticket-context DoD+fast in the integration worktree at the
exact candidate commit/tree, writes per-ticket supervisor evidence under
``output_dir/<issue>/`` (never into the ticket's ``impl/`` manifest chain), and
aggregates ``candidate-verification.json``.  Each run writes a self-contained
generation under raw/<generation>/ with the shared
artifact-generation-manifest.json; only a passing full DoD+fast run advances the
current/supersedes chain.
"""
from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import importlib
import json
import os
import platform
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

SCHEMA = "agent-dev.verification/v2"
SCHEMA_PATH = Path(__file__).resolve().parent.parent / "references" / "verification.schema.json"
CANDIDATE_SCHEMA = "agent-dev.candidate-verification/v1"
CANDIDATE_SCHEMA_PATH = (Path(__file__).resolve().parent.parent / "references"
                         / "candidate-verification.schema.json")
MANIFEST_NAME = "artifact-generation-manifest.json"
SOURCE_SUFFIXES = {
    ".c", ".cc", ".cpp", ".cs", ".go", ".h", ".hpp", ".java", ".js",
    ".jsx", ".kt", ".m", ".mm", ".php", ".py", ".rb", ".rs", ".scala",
    ".sh", ".sql", ".swift", ".ts", ".tsx", ".vue",
}
ASSERTION_RE = re.compile(
    r"AssertionError|AssertionFailedError|\bFAILED\b|\bFAIL:|"
    r"(?i:\bassertion\b[^\n]*\bfailed\b)|(?i:\bexpected\b[^\n]*\b(?:actual|but\s+was|got)\b)|"
    r"\bExpected:|expected:<|(?m)^(?:\s*E\s+|\s*)assert\s|\bexpect\("
)


def _sibling(name: str):
    """Import only a known sibling contract module under ``python3 -I``."""
    directory = str(Path(__file__).resolve().parent)
    if directory not in sys.path:
        sys.path.insert(0, directory)
    return importlib.import_module(name)


class VerificationError(ValueError):
    pass


def _get(value, *names, default=None):
    for name in names:
        if isinstance(value, dict) and name in value:
            return value[name]
        if hasattr(value, name):
            return getattr(value, name)
    return default


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_bytes_and_sha(path: Path):
    data = path.read_bytes()
    return data, hashlib.sha256(data).hexdigest()


def _json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _write_json(path: Path, value) -> None:
    _write_bytes_atomic(path, _json_bytes(value))


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _git(repo: Path, *args: str, check=True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-c", "core.quotepath=off", "-C", str(repo), *args],
        capture_output=True, text=True,
    )
    if check and result.returncode:
        raise VerificationError("git %s failed: %s" % (" ".join(args), result.stderr.strip()))
    return result


def _head_tree(repo: Path):
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    return head, tree


def _snapshot(repo: Path):
    head, tree = _head_tree(repo)
    tracked = _git(repo, "status", "--porcelain=v1", "--untracked-files=no").stdout
    untracked = [p for p in _git(repo, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0") if p]
    source = sorted(p for p in untracked if Path(p).suffix.lower() in SOURCE_SUFFIXES)
    return {"head": head, "tree": tree, "tracked_clean": not bool(tracked),
            "untracked_source": source}


def _load_shared(issue: Path, repo: Path):
    try:
        tc = _sibling("ticket_context")
        ac = _sibling("agents_config")
    except ImportError as exc:
        raise VerificationError("shared ticket_context/agents_config are required: %s" % exc)
    if not hasattr(tc, "parse_issue"):
        raise VerificationError("ticket_context.parse_issue(issue_path) is required")
    parsed = tc.parse_issue(issue)
    issue_id = _get(_get(parsed, "frontmatter", default={}), "issue-id")
    frozen = issue.parent.parent / "impl" / str(issue_id) / "ticket-context.json"
    if frozen.is_file() and hasattr(tc, "load_context"):
        context = tc.load_context(frozen)
    elif hasattr(tc, "context"):
        context = tc.context(issue, repo)
    elif hasattr(tc, "create_context"):
        context = tc.create_context(issue, repo)
    else:
        raise VerificationError("ticket_context.load_context/create_context is required")
    if context.get("dod") is not None and parsed.get("dod") != context.get("dod"):
        raise VerificationError("current ticket DoD differs from frozen ticket-context")
    root = _find_root(issue)
    config_path = _get(context, "config_path")
    if config_path:
        candidate = Path(config_path)
        config_path = candidate if candidate.is_absolute() else repo / candidate
        if not config_path.is_file():
            config_path = root / candidate
    else:
        config_path = root / "dev" / "agents-config.md"
    if hasattr(ac, "load_for_issue"):
        config = ac.load_for_issue(issue)
    elif hasattr(ac, "load"):
        config = ac.load(config_path)
    else:
        raise VerificationError("agents_config.load(config_path) is required")
    return parsed, context, config, root


def _find_root(issue: Path) -> Path:
    for parent in issue.resolve().parents:
        if (parent / "dev" / "agents-config.md").is_file():
            return parent
    raise VerificationError("cannot find dev/agents-config.md above %s" % issue)


def _issue_id(parsed, context, issue: Path) -> str:
    value = _get(context, "issue_id", "issue-id")
    if isinstance(value, dict):
        value = None
    value = value or _get(parsed, "issue_id", "issue-id")
    if not value:
        fm = _get(parsed, "frontmatter", "metadata", default={})
        value = _get(fm, "issue_id", "issue-id")
    if not value:
        raise VerificationError("ticket_context did not provide issue-id")
    return str(value)


def _base(context, repo: Path) -> str:
    diff = _get(context, "diff", "diff_context", default={})
    value = _get(context, "base", "base_commit") or _get(diff, "base", "base_commit")
    if not value or not re.fullmatch(r"[0-9a-f]{40}", str(value)):
        raise VerificationError("ticket_context.context must provide the exact 40-character base")
    return str(value)


def _impl_dir(context, issue: Path, issue_id: str) -> Path:
    value = _get(context, "impl_dir", "impl-dir")
    return Path(value).resolve() if value else (issue.parent.parent / "impl" / issue_id).resolve()


def _fast_command(config, ac=None) -> str:
    if ac is None:
        ac = _sibling("agents_config")
    value = None
    if hasattr(ac, "fast"):
        value = ac.fast(config)
    elif hasattr(ac, "quality_gate_fast"):
        value = ac.quality_gate_fast(config)
    else:
        value = _get(_get(config, "quality-gate", "quality_gate", default={}), "fast")
    if not isinstance(value, str) or not value.strip():
        raise VerificationError("quality-gate.fast is missing; verification is failed closed")
    if re.search(r"<[^\s<>|&;]+>", value):
        raise VerificationError("quality-gate.fast still contains a placeholder")
    return value.strip()


def _dod_items(parsed, context):
    value = _get(parsed, "dod", "dods", "definition_of_done")
    if value is None:
        value = _get(context, "dod", "dods", "definition_of_done")
    if not isinstance(value, (list, tuple)) or not value:
        raise VerificationError("ticket_context.parse_issue/context returned no structured DoD")
    tasks = []
    seen = set()
    for index, item in enumerate(value, 1):
        if isinstance(item, str):
            raise VerificationError("DoD %d is not structured by ticket_context (id/command/expected_exit/expected_output)" % index)
        ident = str(_get(item, "id", "dod_id", "dod-id", default="") or "").strip()
        command = _get(item, "command")
        if not ident or not isinstance(command, str) or not command.strip():
            raise VerificationError("DoD %d lacks a real id or command" % index)
        if ident in seen:
            raise VerificationError("duplicate DoD id: %s" % ident)
        seen.add(ident)
        expected_exit = _get(item, "expected_exit")
        expected_output = _get(item, "expected_output")
        if not isinstance(expected_exit, int) or isinstance(expected_exit, bool):
            raise VerificationError("%s expected exit must be an integer" % ident)
        if not isinstance(expected_output, str):
            raise VerificationError("%s expected output must be a string" % ident)
        categories = _get(item, "categories", "category", default=[])
        if isinstance(categories, str):
            categories = [categories]
        environment = _get(item, "requires_env", "required_env", "env", default=[])
        if isinstance(environment, dict):
            environment = list(environment)
        if isinstance(environment, str):
            environment = [environment]
        quarantine = _get(item, "quarantine", "quarantined", default=[])
        if isinstance(quarantine, str):
            quarantine = [quarantine]
        tasks.append({
            "id": ident, "kind": "dod", "command": command.strip(),
            "cwd": str(_get(item, "cwd", default=".")),
            "expected_exit": expected_exit, "expected_output": expected_output,
            "categories": list(categories or []), "environment": list(environment or []),
            "quarantine": list(quarantine or []),
            "test_paths": list(_get(item, "test_paths", "test-paths", default=[]) or []),
        })
    return tasks


def _apply_categories(tasks, config, root: Path) -> None:
    """Classify parsed DoD/fast entries through the shared strict YAML parser."""
    policy = _get(config, "verify-policy", "verify_policy", default={}) or {}
    gate = _get(policy, "gate-scope", "gate_scope", default={}) or {}
    relative = _get(gate, "categories-file", "categories_file")
    if not relative:
        return
    path = root / str(relative)
    if not path.is_file():
        raise VerificationError("gate-scope.categories-file does not exist: %s" % relative)
    ac = _sibling("agents_config")
    try:
        data = ac.parse_yaml_subset(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise VerificationError("cannot parse categories-file: %s" % exc)
    entries = _get(data, "categories", "tests", default=data)
    if isinstance(entries, list):
        entries = {str(_get(item, "id", "name", "command", default="")): item for item in entries}
    if not isinstance(entries, dict):
        raise VerificationError("categories-file must contain a mapping or list of test entries")
    for task in tasks:
        entry = entries.get(task["id"]) or entries.get(task["command"])
        if entry is None:
            continue
        if not isinstance(entry, dict):
            entry = {"categories": [entry]}
        categories = _get(entry, "categories", "category", default=[])
        if isinstance(categories, str):
            categories = [categories]
        environment = _get(entry, "requires-env", "requires_env", "env", default=[])
        if isinstance(environment, str):
            environment = [environment]
        quarantine = _get(entry, "quarantine", "quarantined", default=[])
        if isinstance(quarantine, str):
            quarantine = [quarantine]
        task["categories"] = list(categories or [])
        task["environment"] = list(environment or [])
        task["quarantine"] = list(quarantine or [])


def verification_tasks(parsed, context, config, root: Path):
    """Return the frozen ordered DoD+fast contract used by runner and validators."""
    tasks = _dod_items(parsed, context)
    tasks.append({
        "id": "fast", "kind": "fast", "command": _fast_command(config),
        "cwd": ".", "expected_exit": 0, "expected_output": "",
        "categories": [], "environment": [], "quarantine": [], "test_paths": [],
    })
    _apply_categories(tasks, config, root)
    policy = _get(config, "verify-policy", "verify_policy", default={}) or {}
    gate = _get(policy, "gate-scope", "gate_scope", default={}) or {}
    non_gating = set(_get(gate, "non-gating", "non_gating", default=[]) or [])
    env_skip_allowed = bool(_get(gate, "env-skip", "env_skip", default=False))
    for task in tasks:
        task["non_gating"] = bool(non_gating.intersection(task.get("categories", [])))
        task["env_skip_allowed"] = env_skip_allowed
        _reject_out_of_ticket_scope(task)
    return tasks


def _reject_out_of_ticket_scope(task) -> None:
    tier = str(_get(task, "tier", "scope", default="") or "").lower()
    command = task["command"]
    if tier in {"scoped", "full"} or re.search(r"(?:^|\s)--(?:tier|test-scope|scope)(?:=|\s+)(?:scoped|full)(?:\s|$)", command):
        raise VerificationError("%s attempts forbidden ticket-level scoped/full execution" % task["id"])
    if re.search(r"(?:^|\s)--(?:scoped|full)(?:\s|$)", command):
        raise VerificationError("%s must not select scoped/full suites" % task["id"])
    if task.get("kind") == "fast":
        try:
            tokens = shlex.split(command)
        except ValueError:
            tokens = command.split()
        for idx, tok in enumerate(tokens):
            if tok in {"--scoped", "--full"}:
                raise VerificationError("%s must not select scoped/full suites" % task["id"])
            if tok in {"scoped", "full"}:
                prev = tokens[idx - 1] if idx > 0 else ""
                if prev not in {"-m", "-k", "not"}:
                    raise VerificationError("%s must not select scoped/full suites" % task["id"])


def _environment(task):
    declared = task.get("environment", [])
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "variables": {name: os.environ.get(name, "") for name in declared},
    }


def _safe_cwd(repo: Path, relative: str) -> Path:
    cwd = (repo / relative).resolve() if not Path(relative).is_absolute() else Path(relative).resolve()
    try:
        cwd.relative_to(repo.resolve())
    except ValueError:
        raise VerificationError("command cwd escapes ticket worktree: %s" % relative)
    if not cwd.is_dir():
        raise VerificationError("command cwd does not exist: %s" % cwd)
    return cwd


def _no_symlink_relative(root: Path, relative: str, label: str = "raw artifact") -> Path:
    rel = Path(relative)
    if not relative or rel.is_absolute() or ".." in rel.parts:
        raise VerificationError("%s path must be relative without '..': %s" % (label, relative))
    cur = root
    for part in rel.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if cur.is_symlink():
            raise VerificationError("%s must not traverse or point to symlink: %s" % (label, relative))
    resolved = cur.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError:
        raise VerificationError("%s escapes impl directory: %s" % (label, relative))
    return resolved


def _artifact_path(impl_dir: Path, relative: str) -> Path:
    return _no_symlink_relative(impl_dir, relative, "raw artifact")


def _write_raw(impl_dir: Path, runner: str, ident: str, attempt: int, data: bytes, generation: str):
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", ident).strip("-") or "command"
    relative = "raw/%s/%s/%s-r%d.log" % (generation, runner, safe, attempt)
    path = _artifact_path(impl_dir, relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"path": relative, "sha256": hashlib.sha256(data).hexdigest()}


def _base_record(task, runner, head, tree, repo, attempt=1, generation=None):
    record = {
        "id": task["id"], "kind": task["kind"], "command": task["command"],
        "cwd": str(_safe_cwd(repo, task.get("cwd", "."))),
        "expected_exit": task.get("expected_exit", 0),
        "expected_output": task.get("expected_output", ""), "actual_exit": None,
        "duration_seconds": 0.0, "started_at": _utc_now(), "ended_at": _utc_now(),
        "raw_log": {"path": "raw/%s/pending" % (generation or "legacy"), "sha256": ""}, "runner": runner,
        "head": head, "tree": tree, "environment": _environment(task),
        "started": False, "timed_out": False, "output_matched": False,
        "gating": True, "status": "fail", "pass": False, "attempt": attempt,
        "test_paths": list(task.get("test_paths", [])),
        "skip_proof": {"kind": "none", "items": []},
    }
    selector = task.get("selector")
    if isinstance(selector, str) and selector.strip():
        record["selector"] = selector.strip()
    return record


def _finish_raw(record, impl_dir, data):
    record["raw_log"] = _write_raw(impl_dir, record["runner"], record["id"], record["attempt"], data,
                                   _record_generation(record))


def _output_matches(expected: str, output: str) -> bool:
    return not expected or expected in output


def _quarantine_names(config, root: Path, *, today=None):
    ac = _sibling("agents_config")
    policy = _get(config, "verify-policy", "verify_policy", default={}) or {}
    gov = _get(policy, "test-governance", "test_governance", default={}) or {}
    configured_rel = _get(gov, "quarantine-file", "quarantine_file")
    max_age_days = int(_get(policy, "quarantine-max-age-days", "quarantine_max_age_days", default=14) or 14)
    today_date = today or datetime.date.today()

    if hasattr(ac, "quarantine"):
        entries = ac.quarantine(config, root)
    elif hasattr(ac, "quarantine_entries"):
        entries = ac.quarantine_entries(config, root)
    else:
        rel = str(configured_rel).strip() if configured_rel else "dev/known-failures.yaml"
        qpath = Path(rel) if Path(rel).is_absolute() else (root / rel)
        if not qpath.is_file():
            raise VerificationError("quarantined DoD requires %s or agents_config.quarantine" % rel)
        try:
            th = _sibling("test_hygiene")
            entries = th.parse_quarantine_entries(qpath.read_text(encoding="utf-8"))
        except (ImportError, ValueError, OSError) as exc:
            raise VerificationError("cannot parse quarantine list: %s" % exc)

    result = {}
    for entry in entries or []:
        name = _get(entry, "name")
        raw_date = _get(entry, "registered-at", "registered_at", "first-seen", "first_seen")
        if (not name or not _get(entry, "signature") or not _get(entry, "owner")
                or not _get(entry, "destination") or raw_date is None):
            raise VerificationError(
                "quarantine entry lacks name/signature/owner/destination/registered-at(or first-seen)"
            )
        try:
            eff_date = datetime.date.fromisoformat(str(raw_date).strip())
        except ValueError:
            raise VerificationError("quarantine entry %s has invalid date: %r" % (name, raw_date))
        if eff_date > today_date:
            raise VerificationError("quarantine entry %s has future date %s" % (name, eff_date.isoformat()))
        age = (today_date - eff_date).days
        if age > max_age_days:
            raise VerificationError(
                "quarantine entry %s expired (%d days > %d, date=%s)" % (
                    name, age, max_age_days, eff_date.isoformat())
            )
        result[str(name)] = entry
    return result


CANDIDATE_FLOW_ENV = "AGENT_DEV_FROZEN_CANDIDATE_FLOW"


def _execute(task, *, runner, repo, impl_dir, head, tree, timeout, config, root,
             attempt=1, red=False, generation=None, candidate_flow=None):
    record = _base_record(task, runner, head, tree, repo, attempt, generation)
    policy = _get(config, "verify-policy", "verify_policy", default={}) or {}
    gate = _get(policy, "gate-scope", "gate_scope", default={}) or {}
    non_gating = set(_get(gate, "non-gating", "non_gating", default=[]) or [])
    if non_gating.intersection(task.get("categories", [])):
        record["gating"] = False
    missing = [name for name in task.get("environment", []) if not os.environ.get(name)]
    if missing and _get(gate, "env-skip", "env_skip", default=False):
        record["status"] = "env-skip"
        record["gating"] = False
        record["skip_proof"] = {"kind": "env-skip", "items": sorted(missing)}
        _finish_raw(record, impl_dir, ("ENV_SKIP missing=" + ",".join(sorted(missing)) + "\n").encode())
        return record
    quarantined = list(task.get("quarantine", []))
    if quarantined:
        known = _quarantine_names(config, root)
        unknown = sorted(set(quarantined) - set(known))
        if unknown:
            _finish_raw(record, impl_dir, ("quarantine entries not configured: " + ",".join(unknown)).encode())
            return record
        record["skip_proof"] = {"kind": "quarantine", "items": sorted(quarantined)}
    started = time.monotonic()
    record["started_at"] = _utc_now()
    output = b""
    environment = dict(os.environ)
    environment.pop(CANDIDATE_FLOW_ENV, None)
    if candidate_flow is not None:
        environment[CANDIDATE_FLOW_ENV] = candidate_flow
    try:
        process = subprocess.Popen(
            record["command"], cwd=record["cwd"], shell=True, env=environment,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=(os.name == "posix"),
        )
        record["started"] = True
        try:
            output, _ = process.communicate(timeout=timeout)
            record["actual_exit"] = process.returncode
        except subprocess.TimeoutExpired:
            record["timed_out"] = True
            record["actual_exit"] = 124
            if os.name == "posix":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
            output, _ = process.communicate()
            output += b"\nVERIFY_TIMEOUT\n"
    except OSError as exc:
        output = ("VERIFY_NOT_STARTED: %s\n" % exc).encode()
    record["ended_at"] = _utc_now()
    record["duration_seconds"] = round(time.monotonic() - started, 3)
    text = output.decode("utf-8", errors="replace")
    record["output_matched"] = _output_matches(record["expected_output"], text)
    _finish_raw(record, impl_dir, output)
    if red or record["expected_exit"] == "nonzero":
        assertion = bool(ASSERTION_RE.search(text))
        record["pass"] = (record["started"] and not record["timed_out"]
                          and record["actual_exit"] not in (None, 0)
                          and record["output_matched"] and assertion)
    else:
        record["pass"] = (record["started"] and not record["timed_out"]
                          and record["actual_exit"] == record["expected_exit"]
                          and record["output_matched"])
    if quarantined:
        proof = all(any(name in line and re.search(r"(?i)(?:skip|quarantin)", line)
                        for line in text.splitlines()) for name in quarantined)
        record["pass"] = bool(record["pass"] and proof)
        record["status"] = "quarantined" if record["pass"] else "fail"
    elif not record["gating"] and record["status"] != "env-skip":
        record["status"] = "non-gating"
    else:
        record["status"] = "pass" if record["pass"] else "fail"
    return record


def _invariants_hold(before, after) -> bool:
    return (before["tracked_clean"] and after["tracked_clean"]
            and not before["untracked_source"] and not after["untracked_source"]
            and before["head"] == after["head"] and before["tree"] == after["tree"])


def _compute_pass(document) -> bool:
    if not _invariants_hold(document["before"], document["after"]):
        return False
    records = document.get("records", [])
    if not records:
        return False
    for record in records:
        if record.get("status") in {"env-skip", "non-gating", "load-flake"}:
            continue
        if not record.get("gating", True):
            continue
        if (record.get("status") == "quarantined" or record.get("gating", True)
                or record.get("skip_proof", {}).get("kind") == "quarantine"):
            if not record.get("pass") is True:
                return False
    for record in document.get("red_records", []):
        if not record.get("pass") is True:
            return False
    bug = document.get("bug_regression")
    if bug is not None and bug.get("pass") is not True:
        return False
    return True


def _counts(document):
    records = document.get("records", [])
    return {
        "total": len(records),
        "passed": sum(r.get("pass") is True for r in records),
        "failed": sum((not r.get("pass") and r.get("status") not in {"env-skip", "non-gating", "load-flake"}) for r in records),
        "non_gating": sum(r.get("status") == "non-gating" for r in records),
        "env_skip": sum(r.get("status") == "env-skip" for r in records),
        "quarantined": sum(r.get("status") == "quarantined" for r in records),
        "load_flake": sum(r.get("status") == "load-flake" for r in records),
    }


def _identity(args, runner):
    source = {}
    if getattr(args, "identity_json", None):
        value = args.identity_json
        if isinstance(value, dict):
            source = value
        else:
            source = json.loads(Path(value).read_text(encoding="utf-8"))
    role = "development" if runner == "implementer" else "supervisor"
    result = {
        "host": getattr(args, "host", None) or source.get("host") or os.environ.get("AGENT_HOST") or "unspecified",
        "agent": getattr(args, "agent", None) or source.get("agent") or os.environ.get("AGENT_NAME") or runner,
        "session": getattr(args, "session", None) or source.get("session") or os.environ.get("AGENT_SESSION") or "unspecified",
        "model": getattr(args, "model", None) or source.get("model") or os.environ.get("AGENT_MODEL") or "unspecified",
        "effort": getattr(args, "effort", None) or source.get("effort") or os.environ.get("AGENT_EFFORT") or "unspecified",
        "role": role,
    }
    if result["host"] == "orca" and (runner == "implementer" or source.get("dispatch_id")):
        dispatch_id = source.get("dispatch_id")
        if not isinstance(dispatch_id, str) or not dispatch_id.startswith("ctx_"):
            raise VerificationError("Orca runner identity requires dispatch_id")
        result["dispatch_id"] = dispatch_id
    tier = getattr(args, "tier", None) or source.get("tier")
    if runner == "implementer":
        result["tier"] = tier or "default"
    return result


def generation_of(document) -> str:
    """Read generation from the schema-stable manifest pointer."""
    parts = Path(document.get("manifest", "")).parts
    if len(parts) != 3 or parts[0] != "raw" or parts[2] != MANIFEST_NAME or not parts[1]:
        raise VerificationError("invalid generation manifest path: %s" % document.get("manifest"))
    return parts[1]


def _record_generation(record) -> str:
    parts = Path((record.get("raw_log") or {}).get("path", "")).parts
    if len(parts) >= 2 and parts[0] == "raw" and parts[1]:
        return parts[1]
    return "legacy"


def _new_document(issue, runner, base, before, identity):
    generation = "%s-%s-%s" % (before["head"][:12], runner, uuid.uuid4().hex[:16])
    return {
        "schema": SCHEMA, "issue": issue, "runner": runner, "base": base,
        "head": before["head"], "tree": before["tree"], "before": before,
        "after": dict(before), "records": [], "red_records": [],
        "bug_regression": None, "pass": False,
        "counts": {"total": 0, "passed": 0, "failed": 0, "non_gating": 0,
                   "env_skip": 0, "quarantined": 0, "load_flake": 0},
        "identity": identity, "generated_at": _utc_now(),
        "manifest": "raw/%s/%s" % (generation, MANIFEST_NAME),
    }


def _load_red_records(path: Path):
    if not path.is_file():
        return []
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return value.get("red_records") or value.get("records") or []


def _load_bug(path: Path):
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value.get("bug_regression")
    except (OSError, ValueError):
        return None


def _task_cache_key(before: dict, repo: Path, task: dict, config=None) -> tuple:
    cwd = (repo / (task.get("cwd") or ".")).resolve()
    env_skip_allowed = task.get("env_skip_allowed")
    if env_skip_allowed is None and config is not None:
        policy = _get(config, "verify-policy", "verify_policy", default={}) or {}
        gate = _get(policy, "gate-scope", "gate_scope", default={}) or {}
        env_skip_allowed = bool(_get(gate, "env-skip", "env_skip", default=False))
    env_names = sorted(task.get("environment") or ())
    return (
        before["head"],
        before["tree"],
        task.get("kind"),
        task.get("command"),
        str(cwd),
        task.get("expected_exit"),
        task.get("expected_output") or "",
        tuple((name, os.environ.get(name, "")) for name in env_names),
        tuple(sorted(task.get("categories") or ())),
        tuple(sorted(task.get("quarantine") or ())),
        bool(task.get("non_gating", False)),
        bool(env_skip_allowed),
    )


def _clone_cached_record(cached_record: dict, raw_bytes: bytes, *, task: dict,
                         runner: str, impl_dir: Path, generation: str) -> dict:
    cloned = copy.deepcopy(cached_record)
    cloned["id"] = task["id"]
    cloned["runner"] = runner
    cloned["test_paths"] = list(task.get("test_paths") or [])
    selector = task.get("selector")
    if isinstance(selector, str) and selector.strip():
        cloned["selector"] = selector.strip()
    else:
        cloned.pop("selector", None)
    cloned["raw_log"] = _write_raw(impl_dir, runner, task["id"], cloned.get("attempt", 1),
                                   raw_bytes, generation)
    return cloned


def _run_tasks(*, issue_id, runner, base, repo, impl_dir, tasks, timeout, config, root,
               identity, prepare=None, candidate_flow=None, command_cache=None) -> dict:
    """Execute frozen tasks in *repo* and persist one self-contained generation."""
    before = _snapshot(repo)
    document = _new_document(issue_id, runner, base, before, identity)
    if candidate_flow is not None:
        try:
            document["candidate_flow"] = json.loads(candidate_flow)
        except (TypeError, ValueError) as exc:
            raise VerificationError("candidate flow binding is not valid JSON: %s" % exc)
    auxiliary_documents = {}
    if prepare is not None:
        prepare(document, auxiliary_documents)
    if before["tracked_clean"] and not before["untracked_source"]:
        gen = generation_of(document)
        for task in tasks:
            cache_key = _task_cache_key(before, repo, task, config=config) if command_cache is not None else None
            if cache_key is not None and cache_key in command_cache:
                cached_rec, cached_bytes = command_cache[cache_key]
                record = _clone_cached_record(cached_rec, cached_bytes, task=task,
                                              runner=runner, impl_dir=impl_dir, generation=gen)
                document["records"].append(record)
                continue
            record = _execute(task, runner=runner, repo=repo, impl_dir=impl_dir,
                              head=before["head"], tree=before["tree"], timeout=timeout,
                              config=config, root=root, generation=gen,
                              candidate_flow=candidate_flow)
            document["records"].append(record)
            if (cache_key is not None and not record["timed_out"]
                    and record["status"] not in {"load-flake"}):
                raw_path = _artifact_path(impl_dir, record["raw_log"]["path"])
                command_cache[cache_key] = (copy.deepcopy(record), raw_path.read_bytes())
            if record["timed_out"] and record["kind"] in {"dod", "fast"}:
                try:
                    loaded = os.getloadavg()[0] > (os.cpu_count() or 1)
                except (AttributeError, OSError):
                    loaded = False
                if loaded:
                    retry_task = dict(task, id=task["id"] + ":load-flake-retry")
                    retry = _execute(retry_task, runner=runner, repo=repo, impl_dir=impl_dir,
                                     head=before["head"], tree=before["tree"], timeout=timeout,
                                     config=config, root=root, attempt=2,
                                     generation=gen, candidate_flow=candidate_flow)
                    retry["retry_of"] = task["id"]
                    document["records"].append(retry)
                    if retry["pass"]:
                        record["status"] = "load-flake"
                        record["gating"] = False
    else:
        for task in tasks:
            record = _base_record(task, runner, before["head"], before["tree"], repo,
                                  generation=generation_of(document))
            _finish_raw(record, impl_dir, b"VERIFY_NOT_STARTED: dirty worktree or untracked source\n")
            document["records"].append(record)
    document["after"] = _snapshot(repo)
    document["head"] = before["head"]
    document["tree"] = before["tree"]
    document["counts"] = _counts(document)
    document["pass"] = _compute_pass(document)
    document["generated_at"] = _utc_now()
    output = impl_dir / ("verification-%s.json" % runner)
    is_full_run = any(record.get("kind") == "fast" for record in document.get("records", []))
    advance = bool(is_full_run and document.get("pass") is True)
    write_evidence_and_manifest(impl_dir, issue_id, primary=document,
                                auxiliary_documents=auxiliary_documents, advance=advance)
    if not advance and (document.get("candidate_flow") or not _root_is_passing(output)):
        _write_json(output, document)
    return document


def run_verification(args) -> dict:
    issue = Path(args.issue).resolve()
    repo = Path(args.repo).resolve()
    parsed, context, config, root = _load_shared(issue, repo)
    issue_id = _issue_id(parsed, context, issue)
    impl_dir = Path(args.output_dir).resolve() if args.output_dir else _impl_dir(context, issue, issue_id)
    tasks = verification_tasks(parsed, context, config, root)

    def prepare(document, auxiliary_documents):
        red_path = impl_dir / "verification-red.json"
        if red_path.is_file():
            red_document = _rehome_document(json.loads(red_path.read_text(encoding="utf-8")),
                                            impl_dir, generation_of(document))
            document["red_records"] = red_document.get("red_records", [])
            auxiliary_documents["verification-red.json"] = red_document
        bug_path = impl_dir / "bug-regression.json"
        document["bug_regression"] = None
        if bug_path.is_file():
            bug_document = _rehome_document(json.loads(bug_path.read_text(encoding="utf-8")),
                                            impl_dir, generation_of(document))
            document["bug_regression"] = bug_document.get("bug_regression")
            auxiliary_documents["bug-regression.json"] = bug_document

    return _run_tasks(issue_id=issue_id, runner=args.runner, base=_base(context, repo),
                      repo=repo, impl_dir=impl_dir, tasks=tasks, timeout=args.timeout,
                      config=config, root=root, identity=_identity(args, args.runner),
                      prepare=prepare)


def red_verification(args) -> dict:
    issue = Path(args.issue).resolve()
    repo = Path(args.repo).resolve()
    parsed, context, config, root = _load_shared(issue, repo)
    issue_id = _issue_id(parsed, context, issue)
    impl_dir = Path(args.output_dir).resolve() if args.output_dir else _impl_dir(context, issue, issue_id)
    before = _snapshot(repo)
    document = _new_document(issue_id, "implementer", _base(context, repo), before,
                             _identity(args, "implementer"))
    task = {"id": args.id, "kind": "red", "command": args.command, "cwd": args.cwd,
            "expected_exit": "nonzero", "expected_output": args.expected_output or "",
            "categories": [], "environment": [], "quarantine": [],
            "test_paths": list(args.test_path)}
    selector = getattr(args, "selector", None)
    if isinstance(selector, str) and selector.strip():
        task["selector"] = selector.strip()
    _reject_out_of_ticket_scope(task)
    if before["tracked_clean"] and not before["untracked_source"]:
        record = _execute(task, runner="implementer", repo=repo, impl_dir=impl_dir,
                          head=before["head"], tree=before["tree"], timeout=args.timeout,
                          config=config, root=root, red=True, generation=generation_of(document))
    else:
        record = _base_record(task, "implementer", before["head"], before["tree"], repo,
                              generation=generation_of(document))
        _finish_raw(record, impl_dir, b"VERIFY_NOT_STARTED: dirty worktree or untracked source\n")
    document["records"] = [record]
    red_path = impl_dir / "verification-red.json"
    previous_red = []
    if record["pass"] and red_path.is_file():
        previous_document = _rehome_document(json.loads(red_path.read_text(encoding="utf-8")),
                                             impl_dir, generation_of(document))
        previous_red = previous_document.get("red_records", [])
    document["red_records"] = [r for r in previous_red if r.get("id") != record["id"]] + [record]
    document["after"] = _snapshot(repo)
    document["counts"] = _counts(document)
    document["pass"] = _compute_pass(document)
    document["generated_at"] = _utc_now()
    write_evidence_and_manifest(impl_dir, issue_id, primary=document,
                                advance=False, document_name="verification-red.json")
    if document["pass"]:
        _write_json(red_path, document)
    return document


def bug_regression(args) -> dict:
    issue = Path(args.issue).resolve()
    repo = Path(args.repo).resolve()
    parsed, context, config, root = _load_shared(issue, repo)
    issue_id = _issue_id(parsed, context, issue)
    if _get(parsed, "type") != "bug":
        fm = _get(parsed, "frontmatter", "metadata", default={})
        if _get(fm, "type") != "bug":
            raise VerificationError("bug-regression is only valid for type: bug")
    impl_dir = Path(args.output_dir).resolve() if args.output_dir else _impl_dir(context, issue, issue_id)
    before = _snapshot(repo)
    if not before["tracked_clean"] or before["untracked_source"]:
        raise VerificationError("bug-regression requires a clean ticket worktree")
    document = _new_document(issue_id, args.runner, _base(context, repo), before,
                             _identity(args, args.runner))
    worktrees = tempfile.TemporaryDirectory(prefix="verify-bug-")
    temporary = Path(worktrees.name) / "worktree"
    try:
        _git(repo, "worktree", "add", "--detach", str(temporary), before["head"])
        revert_records = []
        for index, command in enumerate(args.revert_command, 1):
            task = {"id": "bug-revert-%d" % index, "kind": "bug-revert", "command": command,
                    "cwd": ".", "expected_exit": 0, "expected_output": "", "environment": [],
                    "categories": [], "quarantine": [], "test_paths": []}
            revert_records.append(_execute(task, runner=args.runner, repo=temporary, impl_dir=impl_dir,
                                           head=before["head"], tree=before["tree"], timeout=args.timeout,
                                           config=config, root=root, generation=generation_of(document)))
        changed_tracked = [p for p in _git(temporary, "diff", "--name-only", "-z", "HEAD").stdout.split("\0") if p]
        changed_untracked = [
            p for p in _git(temporary, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0") if p
        ]
        changed = sorted(set(changed_tracked) | set(changed_untracked))
        allowed = set(args.fix_path)
        scope_ok = bool(changed) and set(changed) <= allowed
        if not scope_ok and revert_records:
            revert_records[-1]["pass"] = False
            revert_records[-1]["status"] = "fail"
            extra = ("REVERT_SCOPE_FAIL changed=%s allowed=%s\n" % (changed, sorted(allowed))).encode()
            existing_raw = _artifact_path(impl_dir, revert_records[-1]["raw_log"]["path"]).read_bytes()
            sep = b"" if (not existing_raw or existing_raw.endswith(b"\n")) else b"\n"
            _finish_raw(revert_records[-1], impl_dir, existing_raw + sep + extra)
        test_task = {"id": "bug-red", "kind": "bug-red", "command": args.command, "cwd": args.cwd,
                     "expected_exit": "nonzero", "expected_output": args.expected_output or "",
                     "environment": [], "categories": [], "quarantine": [], "test_paths": list(args.test_path or [])}
        red = _execute(test_task, runner=args.runner, repo=temporary, impl_dir=impl_dir,
                       head=before["head"], tree=before["tree"], timeout=args.timeout,
                       config=config, root=root, red=True, generation=generation_of(document))
        red["pass"] = bool(red["pass"] and scope_ok and all(r["pass"] for r in revert_records))
        if not red["pass"]:
            red["status"] = "fail"
        restore_records = []
        for index, command in enumerate(args.restore_command, 1):
            task = {"id": "bug-restore-%d" % index, "kind": "bug-restore", "command": command,
                    "cwd": ".", "expected_exit": 0, "expected_output": "", "environment": [],
                    "categories": [], "quarantine": [], "test_paths": []}
            restore_records.append(_execute(task, runner=args.runner, repo=temporary, impl_dir=impl_dir,
                                            head=before["head"], tree=before["tree"], timeout=args.timeout,
                                            config=config, root=root, generation=generation_of(document)))
        restored = _snapshot(temporary)
        restore_ok = (restored["tracked_clean"] and not restored["untracked_source"]
                      and restored["head"] == before["head"] and restored["tree"] == before["tree"])
        if not restore_ok and restore_records:
            restore_records[-1]["pass"] = False
            restore_records[-1]["status"] = "fail"
        green_task = dict(test_task, id="bug-green", kind="bug-green", expected_exit=0,
                          expected_output="")
        green = _execute(green_task, runner=args.runner, repo=temporary, impl_dir=impl_dir,
                         head=before["head"], tree=before["tree"], timeout=args.timeout,
                         config=config, root=root, generation=generation_of(document))
        green["pass"] = bool(green["pass"] and restore_ok and all(r["pass"] for r in restore_records))
        if not green["pass"]:
            green["status"] = "fail"
        bug_pass = bool(red["pass"] and green["pass"] and scope_ok and restore_ok
                        and all(r["pass"] for r in revert_records + restore_records))
        document["bug_regression"] = {"pass": bug_pass, "revert": revert_records,
                                      "red": red, "restore": restore_records, "green": green}
        document["records"] = revert_records + [red] + restore_records + [green]
    finally:
        if temporary.exists():
            _git(repo, "worktree", "remove", "--force", str(temporary), check=False)
        worktrees.cleanup()
    document["after"] = _snapshot(repo)
    document["counts"] = _counts(document)
    document["pass"] = _compute_pass(document)
    document["generated_at"] = _utc_now()
    write_evidence_and_manifest(impl_dir, issue_id, primary=document,
                                advance=False, document_name="bug-regression.json")
    if document["pass"]:
        _write_json(impl_dir / "bug-regression.json", document)
    return document


def _md(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_evidence(document, issue_id=None) -> str:
    issue_id = issue_id or document["issue"]
    lines = [
        "# Evidence：%s" % issue_id, "",
        "> Generated deterministically by verify_issue.py; verification JSON and hashed raw logs are authoritative.",
        "", "- issue: `%s`" % issue_id,
        "- runner: `%s`" % document["runner"],
        "- head: `%s`" % document["head"], "- tree: `%s`" % document["tree"],
        "- pass: `%s`" % str(document["pass"]).lower(),
        "- verification: `verification-%s.json`" % document["runner"],
        "- artifact manifest: `%s`" % MANIFEST_NAME, "",
        "## 验收命令执行记录", "",
        "| ID | 类型 | 命令 | 预期退出 | 实际退出 | 输出匹配 | 状态 | raw log sha256 |",
        "|---|---|---|---:|---:|---|---|---|",
    ]
    for record in document.get("records", []):
        lines.append("| %s | %s | `%s` | %s | %s | %s | %s | `%s` |" % (
            _md(record["id"]), record["kind"], _md(record["command"]), record["expected_exit"],
            record["actual_exit"], str(record["output_matched"]).lower(), record["status"],
            record["raw_log"]["sha256"]))
    lines.extend(["", "## fast 质量门记录", ""])
    fast = [r for r in document.get("records", []) if r["kind"] == "fast"]
    lines.extend(("fast: `%s`" % fast[0]["status"],) if fast else ("fast: missing",))
    lines.extend(["", "## TDD 见红记录", ""])
    if document.get("red_records"):
        for record in document["red_records"]:
            sel = (" selector=`%s`" % _md(record["selector"])) if record.get("selector") else ""
            lines.append("- `%s` tests=%s%s exit=%s raw=`%s` sha256=`%s`" % (
                record["id"], ",".join(record.get("test_paths", [])), sel, record["actual_exit"],
                record["raw_log"]["path"], record["raw_log"]["sha256"]))
    else:
        lines.append("无")
    lines.extend(["", "## 回归有效性（结构化 bug 验证）", ""])
    bug = document.get("bug_regression")
    if bug:
        lines.append("- pass: `%s`；revert/red/restore/green 记录见 `bug-regression.json`" % str(bug["pass"]).lower())
    else:
        lines.append("无")
    lines.extend(["", "## 人工确认项（non-gating / env-skip）", ""])
    special = [r for r in document.get("records", []) if r["status"] in {"non-gating", "env-skip", "quarantined", "load-flake"}]
    if special:
        for record in special:
            lines.append("- `%s`: %s；proof=%s" % (record["id"], record["status"], json.dumps(record["skip_proof"], ensure_ascii=False, sort_keys=True)))
    else:
        lines.append("无")
    return "\n".join(lines) + "\n"


def _record_slots(document):
    for key in ("records", "red_records"):
        for record in document.get(key, []):
            yield record
    bug = document.get("bug_regression") or {}
    for key in ("revert", "restore"):
        for record in bug.get(key, []):
            yield record
    for key in ("red", "green"):
        if bug.get(key):
            yield bug[key]


def _rehome_document(document, impl_dir: Path, generation: str):
    """Copy historical evidence into a new self-contained generation."""
    document = copy.deepcopy(document)
    for record in _record_slots(document):
        raw = record.get("raw_log") or {}
        relative = raw.get("path")
        if not relative or relative.startswith("raw/%s/" % generation):
            continue
        source = _artifact_path(impl_dir, relative)
        if not source.is_file() or source.is_symlink():
            raise VerificationError("cannot rehome missing/symlink raw evidence: %s" % relative)
        data = source.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != raw.get("sha256"):
            raise VerificationError("historical raw evidence digest changed: %s" % relative)
        destination_relative = "raw/%s/history/%s.log" % (generation, digest)
        destination = _artifact_path(impl_dir, destination_relative)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if _sha(destination) != digest:
                raise VerificationError("historical archive digest mismatch: %s" % destination_relative)
        else:
            destination.write_bytes(data)
        raw["path"] = destination_relative
    document["manifest"] = "raw/%s/%s" % (generation, MANIFEST_NAME)
    return document


def _current_generation(impl_dir: Path, issue_id: str):
    matches = []
    raw = impl_dir / "raw"
    if not raw.is_dir():
        return None
    for path in sorted(raw.glob("*/" + MANIFEST_NAME)):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if value.get("subject") == issue_id and value.get("status") == "current":
            matches.append((path, value))
    if len(matches) > 1:
        raise VerificationError("multiple current artifact generations for %s" % issue_id)
    return matches[0] if matches else None


def _root_is_passing(path: Path) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(existing, dict) and existing.get("pass") is True


def _write_generation_manifest(impl_dir: Path, issue_id: str, document, documents,
                               status: str, supersedes=None, evidence=False,
                               evidence_bytes=None,
                               previous=None, update_roots: bool = False,
                               root_documents=None):
    generation_dir = _artifact_path(impl_dir, "raw/" + generation_of(document))
    generation_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    for name, value in documents.items():
        archived = generation_dir / name
        archived.parent.mkdir(parents=True, exist_ok=True)
        archived.write_bytes(_json_bytes(value))
        files[name] = "verification"
    if evidence:
        name = "evidence-%s.md" % issue_id
        data = evidence_bytes if evidence_bytes is not None else (impl_dir / name).read_bytes()
        archived = generation_dir / name
        archived.write_bytes(data)
        files[name] = "evidence"
    for value in documents.values():
        for record in _record_slots(value):
            raw = record.get("raw_log") or {}
            relative = raw.get("path")
            if not relative:
                continue
            source = _artifact_path(impl_dir, relative)
            try:
                archived_relative = source.relative_to(generation_dir).as_posix()
            except ValueError:
                raise VerificationError("raw evidence is not self-contained in generation: %s" % relative)
            if not source.is_file() or source.is_symlink():
                raise VerificationError("raw evidence missing/symlink: %s" % relative)
            files[archived_relative] = "raw"
    artifacts = []
    for relative in sorted(files):
        path = generation_dir / relative
        artifacts.append({"path": relative, "kind": files[relative],
                          "sha256": _sha(path), "size": path.stat().st_size})
    manifest = {
        "schema": "agent-dev.artifact-generation/v2", "subject": issue_id,
        "generation": generation_of(document), "candidate_tree": document["tree"],
        "status": status, "created_at": document["generated_at"], "artifacts": artifacts,
    }
    if supersedes:
        manifest["supersedes"] = supersedes
    if update_roots:
        if previous:
            previous_path, previous_manifest = previous
            previous_manifest["status"] = "superseded"
            _write_json(previous_path, previous_manifest)
        if evidence and evidence_bytes is not None:
            _write_bytes_atomic(impl_dir / ("evidence-%s.md" % issue_id), evidence_bytes)
        for name, value in (root_documents or {}).items():
            _write_json(impl_dir / name, value)
    _write_json(generation_dir / MANIFEST_NAME, manifest)
    return generation_dir / MANIFEST_NAME


def write_evidence_and_manifest(impl_dir: Path, issue_id: str, primary=None,
                                auxiliary_documents=None, advance=None, document_name=None):
    auxiliary_documents = dict(auxiliary_documents or {})
    view = primary
    if view is None:
        for name in ("verification-supervisor.json", "verification-implementer.json"):
            path = impl_dir / name
            if path.is_file():
                view = json.loads(path.read_text(encoding="utf-8"))
                break
    is_full_run = bool(primary and any(record.get("kind") == "fast" for record in primary.get("records", [])))
    render_md = is_full_run and not primary.get("candidate_flow")
    if advance is None:
        advance = is_full_run and primary.get("pass") is True
    evidence_bytes = render_evidence(primary, issue_id).encode("utf-8") if render_md else None
    if primary is None:
        # Auxiliary red/bug generation: archive only its own evidence bundle.
        return impl_dir / "raw"
    previous = _current_generation(impl_dir, issue_id) if advance else None
    primary_name = document_name or ("verification-%s.json" % primary["runner"])
    documents = {primary_name: primary}
    documents.update(auxiliary_documents)
    root_documents = None
    if advance:
        root_documents = {primary_name: primary}
        if not primary.get("candidate_flow"):
            root_documents.update(auxiliary_documents)
    status = "current" if advance else "superseded"
    supersedes = previous[1]["generation"] if previous else None
    manifest = _write_generation_manifest(
        impl_dir, issue_id, primary, documents, status, supersedes,
        evidence=render_md, evidence_bytes=evidence_bytes,
        previous=previous if advance else None,
        update_roots=bool(advance),
        root_documents=root_documents,
    )
    return manifest


def _resolve_raw(document_path: Path, relative: str) -> Path:
    return _no_symlink_relative(document_path.parent, relative, "raw log")


def record_semantic_errors(record, raw_bytes: bytes):
    """Recompute one record from its actual exit and immutable raw output."""
    errors = []
    text = raw_bytes.decode("utf-8", errors="replace")
    if record["status"] == "env-skip":
        items = (record.get("skip_proof") or {}).get("items") or []
        if record["started"] or record["pass"] or record["skip_proof"]["kind"] != "env-skip" or not items:
            errors.append("%s invalid env-skip semantics" % record["id"])
        for name in items:
            if name not in text:
                errors.append("%s env-skip proof lacks %s" % (record["id"], name))
        return errors
    observed_match = bool(record["started"] and _output_matches(record["expected_output"], text))
    if record["output_matched"] != observed_match:
        errors.append("%s output_matched differs from raw log" % record["id"])
    if record["expected_exit"] == "nonzero":
        expected_pass = (record["started"] and not record["timed_out"]
                         and record["actual_exit"] not in (None, 0) and observed_match)
        if record["kind"] in {"red", "bug-red"}:
            expected_pass = bool(expected_pass and ASSERTION_RE.search(text))
    else:
        expected_pass = (record["started"] and not record["timed_out"]
                         and record["actual_exit"] == record["expected_exit"] and observed_match)
    if record["skip_proof"]["kind"] == "quarantine":
        proof = all(any(name in line and re.search(r"(?i)(?:skip|quarantin)", line)
                        for line in text.splitlines())
                    for name in record["skip_proof"]["items"])
        expected_pass = bool(expected_pass and proof)
    if record["pass"] != expected_pass:
        errors.append("%s pass bit differs from actual exit/output/log" % record["id"])
    return errors


def _expected_tasks_for_document(document_path: Path):
    frozen = document_path.parent / "ticket-context.json"
    tc = _sibling("ticket_context")
    ac = _sibling("agents_config")
    context = tc.load_context(frozen)
    root = _find_root(frozen)
    issue = (root / context["issue_path"]).resolve()
    parsed = tc.parse_issue(issue)
    config = ac.load(root / context["config_path"])
    return verification_tasks(parsed, context, config, root)


def _task_shape_errors(record, task, repo: Path, expected_id=None):
    errors = []
    expected_id = expected_id or task["id"]
    expected = {
        "id": expected_id, "kind": task["kind"], "command": task["command"],
        "expected_exit": task["expected_exit"], "expected_output": task["expected_output"],
    }
    for key, value in expected.items():
        if record.get(key) != value:
            errors.append("%s %s differs from frozen DoD/fast contract" % (task["id"], key))
    try:
        expected_cwd = _safe_cwd(repo, task.get("cwd", "."))
        if Path(record.get("cwd", "")).resolve() != expected_cwd:
            errors.append("%s cwd differs from frozen DoD/fast contract" % task["id"])
    except VerificationError as exc:
        errors.append(str(exc))
    if record.get("status") in {"non-gating", "env-skip"} and record.get("gating"):
        errors.append("%s non-gating/env-skip record cannot remain gating" % task["id"])
    if (record.get("status") not in {"non-gating", "env-skip", "load-flake"}
            and not task.get("non_gating") and not record.get("gating")):
        errors.append("%s was incorrectly removed from gating" % task["id"])
    if record.get("status") == "non-gating" and not task.get("non_gating"):
        errors.append("%s was incorrectly marked non-gating" % task["id"])
    if task.get("non_gating") and record.get("status") not in {"non-gating", "env-skip", "load-flake"}:
        errors.append("%s lost its configured non-gating classification" % task["id"])
    if record.get("status") == "env-skip":
        items = (record.get("skip_proof") or {}).get("items") or []
        if not task.get("env_skip_allowed"):
            errors.append("%s env-skip is disallowed by gate-scope.env-skip" % task["id"])
        if not task.get("environment") or record.get("skip_proof", {}).get("kind") != "env-skip" or not items:
            errors.append("%s has no configured env-skip basis" % task["id"])
        elif not set(items).issubset(set(task.get("environment") or [])):
            errors.append("%s env-skip items are not declared in task environment" % task["id"])
    if record.get("status") == "quarantined":
        configured = sorted(task.get("quarantine", []))
        if not configured or record.get("skip_proof", {}).get("items") != configured:
            errors.append("%s quarantine differs from configured entries" % task["id"])
    return errors


def _task_sequence_errors(records, tasks, repo: Path):
    errors = []
    index = 0
    for task in tasks:
        if index >= len(records):
            errors.append("missing execution for %s" % task["id"])
            break
        record = records[index]
        index += 1
        if record.get("retry_of"):
            errors.append("%s is an unexpected replacement retry" % task["id"])
        if record.get("attempt") != 1:
            errors.append("%s first attempt must be attempt 1" % task["id"])
        errors.extend(_task_shape_errors(record, task, repo))
        if index < len(records) and records[index].get("retry_of") == task["id"]:
            retry = records[index]
            index += 1
            if not record.get("timed_out") or record.get("status") != "load-flake" or record.get("gating"):
                errors.append("%s retry lacks an original timed-out load-flake record" % task["id"])
            if retry.get("attempt") != 2:
                errors.append("%s load-flake retry must be attempt 2" % task["id"])
            errors.extend(_task_shape_errors(retry, task, repo, task["id"] + ":load-flake-retry"))
        elif record.get("status") == "load-flake":
            errors.append("%s load-flake has no bound retry" % task["id"])
    if index != len(records):
        errors.append("extra gating/unbound execution records are forbidden: %s" %
                      ", ".join(str(record.get("id")) for record in records[index:]))
    return errors


def validate_verification(document, document_path: Path, repo: Path,
                          expected_runner=None, expected_issue=None, require_fast=True,
                          expected_tasks=None, expected_candidate_flow=None,
                          expected_identity=None, allow_identity_change=False,
                          head_tree=None):
    """Return validation errors; never trust the supplied top-level pass bit."""
    repo = Path(repo).resolve()
    document_path = Path(document_path).resolve()
    errors = []
    try:
        js = _sibling("json_schema")
        errors.extend(js.load_validate(SCHEMA_PATH, document))
    except (ImportError, ValueError, OSError) as exc:
        return ["verification schema validation unavailable: %s" % exc]
    if errors:
        return errors
    if expected_runner and document["runner"] != expected_runner:
        errors.append("runner must be %s" % expected_runner)
    if expected_issue and document["issue"] != expected_issue:
        errors.append("issue mismatch")
    try:
        head, tree = head_tree if head_tree is not None else _head_tree(repo)
    except (VerificationError, OSError) as exc:
        return errors + [str(exc)]
    if document["head"] != head or document["tree"] != tree:
        errors.append("verification head/tree is stale")
    for side in ("before", "after"):
        snap = document[side]
        if snap["head"] != document["head"] or snap["tree"] != document["tree"]:
            errors.append("%s snapshot head/tree mismatch" % side)
        if not snap["tracked_clean"] or snap["untracked_source"]:
            errors.append("%s snapshot is not clean" % side)
    if require_fast:
        try:
            tasks = expected_tasks or _expected_tasks_for_document(document_path)
            errors.extend(_task_sequence_errors(document["records"], tasks, repo))
        except (VerificationError, ImportError, ValueError, OSError) as exc:
            errors.append("cannot reconcile frozen DoD/fast commands: %s" % exc)
    if require_fast and not any(r["kind"] == "fast" for r in document["records"]):
        errors.append("fast execution record is missing")
    if expected_candidate_flow is not None:
        if document.get("candidate_flow") != expected_candidate_flow:
            errors.append("candidate flow binding differs from the frozen candidate bytes/context")
        if not allow_identity_change and document.get("identity") != expected_identity:
            errors.append("supervisor identity differs from the requested candidate run")
        tasks_by_id = {task["id"]: task for task in (expected_tasks or [])}
        for record in document["records"]:
            task_id = str(record.get("id") or "").split(":load-flake-retry", 1)[0]
            task = tasks_by_id.get(task_id)
            if task is not None and record.get("environment") != _environment(task):
                errors.append("%s execution environment differs from the current candidate run" % task_id)
    ids = set()
    document_generation = None
    if require_fast:
        try:
            document_generation = generation_of(document)
        except VerificationError as exc:
            errors.append(str(exc))
    for record in document["records"]:
        if record["id"] in ids:
            errors.append("duplicate record id: %s" % record["id"])
        ids.add(record["id"])
        if record["head"] != document["head"] or record["tree"] != document["tree"]:
            errors.append("%s record head/tree mismatch" % record["id"])
        if record["runner"] != document["runner"]:
            errors.append("%s runner mismatch" % record["id"])
        if require_fast and document_generation and _record_generation(record) != document_generation:
            errors.append("%s generation differs from current verification generation" % record["id"])
        try:
            raw = _resolve_raw(document_path, record["raw_log"]["path"])
            if not raw.is_file():
                errors.append("%s raw log missing/symlink/hash mismatch" % record["id"])
            else:
                raw_bytes, digest = _read_bytes_and_sha(raw)
                if digest != record["raw_log"]["sha256"]:
                    errors.append("%s raw log missing/symlink/hash mismatch" % record["id"])
                else:
                    errors.extend(record_semantic_errors(record, raw_bytes))
        except (VerificationError, OSError) as exc:
            errors.append("%s raw log invalid: %s" % (record["id"], exc))
        if record["started"] and record["actual_exit"] is None:
            errors.append("%s missing actual exit" % record["id"])
        if (record["expected_output"] and not record["output_matched"]
                and record["status"] not in {"non-gating", "load-flake"}):
            errors.append("%s expected output mismatch" % record["id"])
        if record["timed_out"] and record["status"] not in {"non-gating", "load-flake"}:
            errors.append("%s timed out" % record["id"])
        if not record["started"] and record["status"] not in {"env-skip"}:
            errors.append("%s command did not start" % record["id"])
    computed = _compute_pass(document)
    if document["pass"] != computed:
        errors.append("pass bit does not match runner records")
    if not computed:
        errors.append("verification did not pass")
    return errors


def _candidate_location(path: Path):
    """Return (feature_dir, integration_dir) for integration/[round/]candidate.json."""
    path = Path(path).resolve()
    if path.name != "candidate.json":
        raise VerificationError("--candidate must name candidate.json")
    if path.parent.name == "integration":
        return path.parent.parent, path.parent
    if path.parent.parent.name == "integration":
        return path.parent.parent.parent, path.parent
    raise VerificationError("candidate must be under feature integration/[round]/candidate.json")


def _candidate_document(path: Path, data=None):
    """Load and structurally validate the frozen feature candidate."""
    try:
        value = json.loads(path.read_bytes() if data is None else data)
    except (OSError, UnicodeError, ValueError) as exc:
        raise VerificationError("cannot read candidate %s: %s" % (path, exc))
    if not isinstance(value, dict):
        raise VerificationError("candidate JSON root must be an object")
    for key in ("candidate", "candidate_tree"):
        if not isinstance(value.get(key), str) or not re.fullmatch(r"[0-9a-f]{40}", value[key]):
            raise VerificationError("candidate.%s must be a full 40-character Git OID" % key)
    if not isinstance(value.get("main_head"), str) or not re.fullmatch(r"[0-9a-f]{40}", value["main_head"]):
        raise VerificationError("candidate.main_head must be a full 40-character Git OID")
    plan = value.get("acceptance_plan")
    plan_sha = value.get("plan_sha256") or (_get(plan, "sha256") if isinstance(plan, dict) else None)
    if not isinstance(plan_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", plan_sha):
        raise VerificationError("candidate.acceptance_plan.sha256 must be a SHA256")
    issues = value.get("issues")
    if not isinstance(issues, list) or not issues:
        raise VerificationError("candidate.issues must be a non-empty array")
    seen = set()
    for index, item in enumerate(issues, 1):
        if not isinstance(item, dict):
            raise VerificationError("candidate.issues[%d] must be an object" % index)
        ident = item.get("id")
        if not isinstance(ident, str) or not re.fullmatch(r"issue-[0-9]+[a-z]?", ident):
            raise VerificationError("candidate.issues[%d].id must be an issue id" % index)
        if ident in seen:
            raise VerificationError("candidate.issues contains duplicate id %s" % ident)
        seen.add(ident)
    scope = _sibling("artifact_scope")
    feature_dir, _ = _candidate_location(path)
    if scope.campaign_id(feature_dir) and value.get("feature") != scope.scope_key(feature_dir):
        raise VerificationError("candidate belongs to another campaign directory")
    return value, plan_sha


def _candidate_repo_error(repo: Path, candidate) -> str:
    """Require the integration worktree to sit exactly on the frozen clean candidate."""
    try:
        head, tree = _head_tree(repo)
    except (VerificationError, OSError) as exc:
        return "cannot inspect candidate repo: %s" % exc
    if head != candidate["candidate"]:
        return "candidate repo HEAD %s differs from frozen %s" % (head, candidate["candidate"])
    if tree != candidate["candidate_tree"]:
        return "candidate repo tree %s differs from frozen %s" % (tree, candidate["candidate_tree"])
    try:
        dirty = _git(repo, "status", "--porcelain=v1").stdout.strip()
    except (VerificationError, OSError) as exc:
        return "cannot inspect candidate repo status: %s" % exc
    if dirty:
        return "candidate repo is not clean"
    return ""


def _candidate_context(feature_dir: Path, root: Path, issue_id: str):
    """Load the ticket's frozen context and the config whose hash it froze."""
    path = feature_dir / "impl" / issue_id / "ticket-context.json"
    if not path.is_file():
        raise VerificationError("missing ticket-context: %s" % path)
    tc = _sibling("ticket_context")
    try:
        context = tc.load_candidate_context(path)
    except (ValueError, OSError) as exc:
        raise VerificationError("cannot load ticket-context %s: %s" % (path, exc))
    if str(context.get("issue_id")) != issue_id:
        raise VerificationError("ticket-context issue_id %r does not match %s" %
                                (context.get("issue_id"), issue_id))
    if (root / context["feature_dir"]).resolve() != feature_dir.resolve():
        raise VerificationError("ticket-context belongs to another feature/campaign")
    issue_path = (root / context["issue_path"]).resolve()
    if issue_path.parent != (feature_dir / "issues").resolve():
        raise VerificationError("ticket-context issue_path is outside this campaign")
    if not isinstance(context.get("dod"), list) or not context["dod"]:
        raise VerificationError("ticket-context %s has no frozen DoD" % issue_id)
    config_path = (root / str(context["config_path"])).resolve()
    try:
        config_path.relative_to(root.resolve())
    except ValueError:
        raise VerificationError("ticket-context config_path escapes the main workspace")
    if not config_path.is_file():
        raise VerificationError("ticket-context config does not exist: %s" % context["config_path"])
    config_bytes = config_path.read_bytes()
    ac = _sibling("agents_config")
    try:
        if hashlib.sha256(config_bytes).hexdigest() != context["hashes"]["config"]:
            config_path, config = tc.load_archived_config(feature_dir, context["hashes"]["config"])
        else:
            config = ac.load(config_path)
    except (ValueError, OSError) as exc:
        raise VerificationError("cannot load frozen agents-config: %s" % exc)
    print("candidate config %s source=%s sha256=%s" %
          (issue_id, config_path, context["hashes"]["config"]))
    return context, config


def _candidate_output_dir(candidate_path: Path, candidate_oid: str, output_dir) -> Path:
    if output_dir:
        return Path(output_dir).resolve()
    generation = "%s-candidate-%s" % (candidate_oid[:12], uuid.uuid4().hex[:16])
    return (candidate_path.parent / "raw" / generation).resolve()


def _candidate_relative(base: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return os.path.relpath(path.resolve(), base.resolve()).replace(os.sep, "/")


def _candidate_entry(issue_id: str):
    return {
        "issue": issue_id, "pass": False, "verification_path": None,
        "verification_sha256": None, "head": None, "tree": None,
    }


def _candidate_entry_from_evidence(issue_id, path, repo, candidate_oid, candidate_tree,
                                   base_dir, tasks, expected_flow=None, identity=None,
                                   allow_identity_change=False):
    """Read back one real verification and trust it only after full validation."""
    entry = _candidate_entry(issue_id)
    if not path.is_file():
        return entry, "verification JSON was not written"
    data = path.read_bytes()
    entry["verification_path"] = _candidate_relative(base_dir, path)
    entry["verification_sha256"] = hashlib.sha256(data).hexdigest()
    try:
        document = json.loads(data)
    except (UnicodeError, ValueError) as exc:
        return entry, "verification JSON is unreadable: %s" % exc
    if not isinstance(document, dict):
        return entry, "verification JSON root is not an object"
    entry["head"] = document.get("head") if isinstance(document.get("head"), str) else None
    entry["tree"] = document.get("tree") if isinstance(document.get("tree"), str) else None
    errors = validate_verification(document, path, repo, expected_runner="supervisor",
                                   expected_issue=issue_id, expected_tasks=tasks,
                                   expected_candidate_flow=expected_flow,
                                   expected_identity=identity,
                                   allow_identity_change=allow_identity_change)
    if errors:
        return entry, "; ".join(errors)
    if document.get("pass") is not True:
        return entry, "verification did not pass"
    if entry["head"] != candidate_oid or entry["tree"] != candidate_tree:
        return entry, "verification head/tree differs from the frozen candidate"
    entry["pass"] = True
    return entry, ""


def _candidate_flow(candidate_path, candidate_sha, issue_id, frozen, plan_sha):
    return {
        "candidate_path": str(candidate_path), "candidate_sha256": candidate_sha,
        "issue_id": issue_id, "candidate": frozen["candidate"],
        "candidate_tree": frozen["candidate_tree"], "main_head": frozen["main_head"],
        "plan_sha256": plan_sha,
    }


def _candidate_phase(feature_dir, repo, frozen, action):
    """Best-effort timing must never change a real verification verdict."""
    try:
        closeout = _sibling("feature_closeout")
    except (ImportError, OSError, ValueError) as exc:
        print("verify-issue run-candidate: phase timing unavailable (%s); verification continues" % exc,
              file=sys.stderr)
        return
    try:
        closeout.record_phase(feature_dir, repo, "candidate-verification", action,
                              round=frozen.get("round"))
    except (closeout.InputError, ImportError, OSError, ValueError) as exc:
        print("verify-issue run-candidate: phase timing unavailable (%s); verification continues" % exc,
              file=sys.stderr)


def _candidate_prior(base_dir: Path, frozen, plan_sha, output_dir):
    """Locate only the standard aggregate for this exact frozen candidate."""
    if output_dir:
        return None, None
    path = base_dir / "candidate-verification.json"
    if not path.is_file() or path.is_symlink():
        return None, None
    try:
        previous = json.loads(path.read_bytes())
        if not isinstance(previous, dict):
            return None, None
        if _sibling("json_schema").load_validate(CANDIDATE_SCHEMA_PATH, previous):
            return None, None
    except (ImportError, OSError, UnicodeError, ValueError):
        return None, None
    if any(previous.get(key) != value for key, value in (
            ("schema", CANDIDATE_SCHEMA), ("candidate", frozen["candidate"]),
            ("candidate_tree", frozen["candidate_tree"]),
            ("main_head", frozen["main_head"]), ("plan_sha256", plan_sha))):
        return None, None
    generation = previous.get("generated")
    if (not isinstance(generation, str) or Path(generation).name != generation
            or generation in ("", ".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", generation)):
        return None, None
    output = (base_dir / "raw" / generation).resolve()
    if output.parent != (base_dir / "raw").resolve() or not output.is_dir() or output.is_symlink():
        return None, None
    return previous, output


def _candidate_reuse_entry(previous, output, issue_id, tasks, repo, frozen, base_dir,
                           expected_flow, identity, allow_identity_change=False):
    """Return a prior entry only after recomputing its complete evidence chain."""
    if not isinstance(previous, dict) or output is None:
        return None, "no prior candidate generation"
    entries = previous.get("issues") or []
    matches = [item for item in entries if isinstance(item, dict) and item.get("issue") == issue_id]
    if len(matches) != 1 or len(entries) != len(frozen["issues"]):
        return None, "prior candidate ticket set is incomplete or ambiguous"
    old = matches[0]
    if not old.get("pass"):
        return None, "prior ticket verification did not pass"
    path = output / issue_id / "verification-supervisor.json"
    expected_relative = _candidate_relative(base_dir, path)
    if old.get("verification_path") != expected_relative:
        return None, "prior verification path differs from its candidate generation"
    try:
        if not path.is_file() or path.is_symlink() or _sha(path) != old.get("verification_sha256"):
            return None, "prior verification missing, symlinked or hash-mismatched"
    except OSError as exc:
        return None, "prior verification unreadable: %s" % exc
    entry, error = _candidate_entry_from_evidence(
        issue_id, path, repo, frozen["candidate"], frozen["candidate_tree"], base_dir, tasks,
        expected_flow=expected_flow, identity=identity,
        allow_identity_change=allow_identity_change)
    if error:
        return None, error
    if entry != old:
        return None, "prior aggregate entry differs from revalidated evidence"
    return entry, ""


def run_candidate(candidate=None, repo=None, output_dir=None, timeout=120.0, *,
                  identity_json=None, host=None, agent=None, session=None,
                  model=None, effort=None, tier=None, resume=False, args=None) -> dict:
    """Run every frozen ticket at one candidate, with exact-candidate recovery.

    A complete prior aggregate is returned only after every ticket's raw evidence,
    frozen context, environment, candidate bytes and supervisor identity revalidate.
    ``resume`` reuses each passing ticket independently and re-runs all others.
    """
    if isinstance(candidate, argparse.Namespace) and repo is None:
        args, candidate = candidate, None
    if args is not None:
        candidate = getattr(args, "candidate", candidate)
        repo = getattr(args, "repo", repo)
        output_dir = output_dir if output_dir is not None else getattr(args, "output_dir", None)
        if getattr(args, "timeout", None) is not None:
            timeout = args.timeout
        identity_json = identity_json if identity_json is not None else getattr(args, "identity_json", None)
        host = host if host is not None else getattr(args, "host", None)
        agent = agent if agent is not None else getattr(args, "agent", None)
        session = session if session is not None else getattr(args, "session", None)
        model = model if model is not None else getattr(args, "model", None)
        effort = effort if effort is not None else getattr(args, "effort", None)
        tier = tier if tier is not None else getattr(args, "tier", None)
        resume = bool(getattr(args, "resume", resume))
    if candidate is None or repo is None:
        raise VerificationError("run_candidate requires candidate and repo")
    if resume and output_dir:
        raise VerificationError("--resume uses the standard candidate generation; do not combine --output-dir")
    candidate_path = Path(candidate).resolve()
    repo = Path(repo).resolve()
    feature_dir, _integration_dir = _candidate_location(candidate_path)
    try:
        candidate_bytes = candidate_path.read_bytes()
    except OSError as exc:
        raise VerificationError("cannot read candidate %s: %s" % (candidate_path, exc)) from exc
    frozen, plan_sha = _candidate_document(candidate_path, candidate_bytes)
    candidate_sha = hashlib.sha256(candidate_bytes).hexdigest()
    base_dir = candidate_path.parent
    previous, prior_output = _candidate_prior(base_dir, frozen, plan_sha, output_dir)
    output = prior_output if resume and prior_output is not None else _candidate_output_dir(
        candidate_path, frozen["candidate"], output_dir)
    identity_args = argparse.Namespace(
        identity_json=identity_json, host=host, agent=agent, session=session,
        model=model, effort=effort, tier=tier)
    identity = _identity(identity_args, "supervisor")
    try:
        root = _find_root(candidate_path)
    except VerificationError as exc:
        root = None
        print("verify-issue run-candidate: %s" % exc, file=sys.stderr)
    repo_error = _candidate_repo_error(repo, frozen)
    if repo_error:
        print("verify-issue run-candidate: %s" % repo_error, file=sys.stderr)
    complete_prior = bool(previous and previous.get("all-passed") is True)
    _candidate_phase(feature_dir, repo, frozen, "start")
    if complete_prior and not resume:
        try:
            revalidated = []
            for item in frozen["issues"]:
                issue_id = item["id"]
                if repo_error or root is None:
                    raise VerificationError(repo_error or "cannot locate project root")
                context, config = _candidate_context(feature_dir, root, issue_id)
                tasks = verification_tasks({"frontmatter": {}, "dod": context["dod"]},
                                           context, config, root)
                flow = _candidate_flow(candidate_path, candidate_sha, issue_id, frozen, plan_sha)
                entry, error = _candidate_reuse_entry(
                    previous, prior_output, issue_id, tasks, repo, frozen, base_dir, flow, identity)
                if error:
                    raise VerificationError("%s: %s" % (issue_id, error))
                revalidated.append(entry)
            if len(revalidated) != len(frozen["issues"]):
                raise VerificationError("candidate ticket coverage changed during revalidation")
            print("verify-issue run-candidate: exact candidate evidence revalidated; no commands re-executed")
            _candidate_phase(feature_dir, repo, frozen, "finish")
            return previous
        except (VerificationError, ImportError, OSError, ValueError) as exc:
            print("verify-issue run-candidate: prior evidence not reusable; fresh full run (%s)" % exc,
                  file=sys.stderr)
        complete_prior = False
    entries = []
    reused = 0
    command_cache = {}
    for item in frozen["issues"]:
        issue_id = item["id"]
        entry = _candidate_entry(issue_id)
        entries.append(entry)
        if repo_error or root is None:
            complete_prior = False
            continue
        try:
            context, config = _candidate_context(feature_dir, root, issue_id)
            tasks = verification_tasks({"frontmatter": {}, "dod": context["dod"]},
                                       context, config, root)
            if not tasks:
                raise VerificationError("ticket %s has no verification tasks" % issue_id)
            issue_dir = output / issue_id
            flow = _candidate_flow(candidate_path, candidate_sha, issue_id, frozen, plan_sha)
            candidate_flow = json.dumps(flow, sort_keys=True)
            if resume and previous is not None:
                reused_entry, reuse_error = _candidate_reuse_entry(
                    previous, prior_output, issue_id, tasks, repo, frozen, base_dir, flow, identity,
                    allow_identity_change=True)
                if reused_entry is not None:
                    entries[-1] = reused_entry
                    reused += 1
                    print("verify-issue run-candidate %s: revalidated existing evidence" % issue_id)
                    continue
                print("verify-issue run-candidate %s: re-run (%s)" % (issue_id, reuse_error),
                      file=sys.stderr)
            _run_tasks(issue_id=issue_id, runner="supervisor", base=context["base"],
                       repo=repo, impl_dir=issue_dir, tasks=tasks, timeout=timeout,
                       config=config, root=root, identity=identity, candidate_flow=candidate_flow,
                       command_cache=command_cache)
            state_error = _candidate_repo_error(repo, frozen)
            entry, error = _candidate_entry_from_evidence(
                issue_id, issue_dir / "verification-supervisor.json", repo,
                frozen["candidate"], frozen["candidate_tree"], base_dir, tasks,
                expected_flow=flow, identity=identity)
            if state_error:
                entry["pass"] = False
                error = state_error
                repo_error = state_error
            entries[-1] = entry
            if error:
                print("verify-issue run-candidate %s: %s" % (issue_id, error), file=sys.stderr)
        except Exception as exc:
            complete_prior = False
            # A ticket that cannot execute must fail the aggregate, never abort
            # evidence collection for the remaining candidate tickets.
            print("verify-issue run-candidate %s: %s" % (issue_id, exc), file=sys.stderr)
    if complete_prior and previous is not None and reused == len(frozen["issues"]):
        print("verify-issue run-candidate: exact candidate evidence revalidated; no commands re-executed")
        _candidate_phase(feature_dir, repo, frozen, "finish")
        return previous
    if resume:
        print("verify-issue run-candidate: resumed %d ticket(s), re-executed %d" % (
            reused, len(frozen["issues"]) - reused))
    aggregate = {
        "schema": CANDIDATE_SCHEMA,
        "candidate": frozen["candidate"],
        "candidate_tree": frozen["candidate_tree"],
        "main_head": frozen["main_head"],
        "plan_sha256": plan_sha,
        "issues": entries,
        "all-passed": bool(entries) and all(item["pass"] is True for item in entries),
        "generated": output.name or output.as_posix(),
    }
    stacked = frozen.get("stack_base")
    if isinstance(stacked, dict):
        pin = stacked.get("commit")
        if not isinstance(pin, str) or not re.fullmatch(r"[a-f0-9]{40}", pin):
            raise VerificationError("candidate.stack_base.commit must be a full 40-character Git OID")
        if not _git(repo, "merge-base", "--is-ancestor", pin, frozen["candidate"], check=False).returncode == 0:
            raise VerificationError("stacked candidate does not descend from its pinned predecessor")
        aggregate["stack_base"] = {
            "predecessor_scope": stacked.get("predecessor_scope"),
            "predecessor_ref": stacked.get("predecessor_ref"),
            "commit": pin,
            "declaration_sha256": stacked.get("declaration_sha256"),
        }
    try:
        schema_errors = _sibling("json_schema").load_validate(CANDIDATE_SCHEMA_PATH, aggregate)
    except (ImportError, ValueError, OSError) as exc:
        raise VerificationError("candidate verification schema validation unavailable: %s" % exc)
    if schema_errors:
        raise VerificationError("candidate verification schema validation failed:\n  "
                                + "\n  ".join(schema_errors))
    _write_json(base_dir / "candidate-verification.json", aggregate)
    _candidate_phase(feature_dir, repo, frozen, "finish")
    return aggregate


def _add_identity_arguments(parser):
    parser.add_argument("--identity-json")
    parser.add_argument("--host")
    parser.add_argument("--agent")
    parser.add_argument("--session")
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument("--tier", choices=("default", "escalated"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command_name", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--issue", required=True)
    common.add_argument("--repo", required=True)
    common.add_argument("--output-dir")
    common.add_argument("--timeout", type=float, default=120.0)
    _add_identity_arguments(common)

    run_p = sub.add_parser("run", parents=[common])
    run_p.add_argument("runner", choices=("implementer", "supervisor"))

    candidate_p = sub.add_parser("run-candidate")
    candidate_p.add_argument("--candidate", required=True)
    candidate_p.add_argument("--repo", required=True)
    candidate_p.add_argument("--output-dir")
    candidate_p.add_argument("--timeout", type=float, default=120.0)
    candidate_p.add_argument("--resume", action="store_true",
                             help="复验同 candidate 的通过票，只补跑缺失/失败票；不跨候选复用")
    _add_identity_arguments(candidate_p)

    red_p = sub.add_parser("red", parents=[common])
    red_p.add_argument("--id", required=True)
    red_p.add_argument("--command", required=True)
    red_p.add_argument("--cwd", default=".")
    red_p.add_argument("--expected-output")
    red_p.add_argument("--test-path", action="append", required=True)
    red_p.add_argument("--selector", help="可选：追加到既有测试文件的具体用例/nodeid 选择器")

    bug_p = sub.add_parser("bug-regression", parents=[common])
    bug_p.add_argument("runner", choices=("implementer", "supervisor"))
    bug_p.add_argument("--command", required=True)
    bug_p.add_argument("--cwd", default=".")
    bug_p.add_argument("--expected-output")
    bug_p.add_argument("--test-path", action="append")
    bug_p.add_argument("--fix-path", action="append", required=True)
    bug_p.add_argument("--revert-command", action="append", required=True)
    bug_p.add_argument("--restore-command", action="append", required=True)
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        if args.command_name == "run":
            document = run_verification(args)
        elif args.command_name == "run-candidate":
            document = run_candidate(
                args.candidate, args.repo, output_dir=args.output_dir, timeout=args.timeout,
                identity_json=args.identity_json, host=args.host, agent=args.agent,
                session=args.session, model=args.model, effort=args.effort, tier=args.tier,
                resume=args.resume)
        elif args.command_name == "red":
            document = red_verification(args)
        else:
            document = bug_regression(args)
    except (VerificationError, ImportError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print("verify-issue: %s" % exc, file=sys.stderr)
        return 2
    if args.command_name == "run-candidate":
        print("verify-issue run-candidate %s head=%s all-passed=%s" % (
            document["candidate"], document["candidate"], str(document["all-passed"]).lower()))
        for entry in document["issues"]:
            print("  [%s] %s verification=%s" % (
                "PASS" if entry["pass"] else "FAIL", entry["issue"],
                entry["verification_path"] or "<not-executed>"))
        return 0 if document["all-passed"] else 1
    print("verify-issue %s %s head=%s pass=%s" % (
        args.command_name, document["issue"], document["head"], str(document["pass"]).lower()))
    for record in document.get("records", []):
        print("  [%s] %s exit=%s raw=%s" % (
            record["status"].upper(), record["id"], record["actual_exit"], record["raw_log"]["path"]))
    return 0 if document["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
