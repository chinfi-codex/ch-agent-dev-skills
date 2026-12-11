#!/usr/bin/env python3
"""Deterministic Python ARCH-CHECK.

The single machine-readable architecture contract is ``docs/ARCH-CHECK.json``;
``docs/ARCHITECTURE.md`` is a directly maintainable architecture overview/guide
(optionally seeded via ``render write`` without JSON drift blocking).  Checks
are Python-AST based and run at the feature candidate gate or from the local
pre-push hook.  There is deliberately no ticket-level architecture gate.

CLI:
    arch_check.py check   --repo REPO [--head REV|--worktree] [--rules PATH]
    arch_check.py validate --repo REPO [--rules PATH]
    arch_check.py render write|check --repo REPO [--head REV|--worktree]
    arch_check.py init    --repo REPO
    arch_check.py install-hook --repo REPO

Exit codes: 0 pass, 1 violations/mismatch, 2 input or rules error.
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import tokenize
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import globmatch  # noqa: E402
import json_schema as js  # noqa: E402

SCHEMA_NAME = "agent-dev.arch-check/v1"
SCHEMA_PATH = Path(__file__).resolve().parent.parent / "references" / "arch-check.schema.json"
RULES_REL = "docs/ARCH-CHECK.json"
GUIDE_REL = "docs/ARCHITECTURE.md"
LEGACY_GRAPH_REL = "docs/architecture"
SEVERITIES = ("error", "warn")
UNIMPLEMENTED_RULE_CATEGORIES = ("methods", "types", "comments", "duplication")
COMMENT_KINDS = ("commented_code", "placeholder", "restating", "long_line", "long_docstring")
ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
RULE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
STEP_RE = re.compile(r"Step\s*1", re.I)
STEP2_RE = re.compile(r"Step\s*2", re.I)
PYTHON_SUFFIX = ".py"
SKIP_DIRS = {".git", ".hg", ".svn", ".worktrees", "__pycache__", ".venv", "venv", "node_modules", "dev", "tests", "test", "build", "dist"}


class InputError(Exception):
    pass


# ---------- deterministic helpers ----------


def _dedup(items: Iterable[str]) -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _pretty_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _git(repo: Path, *args: str, text: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "core.quotepath=off", "-C", str(repo), *args],
        capture_output=True,
        text=text,
        check=False,
    )


def _resolve_repo(repo: Path) -> Path:
    path = Path(repo).expanduser().resolve()
    if not path.is_dir():
        raise InputError("repository directory does not exist: %s" % repo)
    return path


def _safe_relative_path(value: str, label: str) -> Optional[PurePosixPath]:
    if not isinstance(value, str) or not value or "\x00" in value or "\n" in value or "\r" in value or "\\" in value:
        raise InputError("%s must be a non-empty POSIX relative path: %r" % (label, value))
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise InputError("%s must be a canonical repository-relative path: %s" % (label, value))
    return path


def _safe_glob(value: str, label: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\n" in value or "\r" in value or "\\" in value:
        raise InputError("%s must be a non-empty POSIX glob: %r" % (label, value))
    path = PurePosixPath(value.replace("**/", ""))
    if path.is_absolute() or any(part == ".." for part in path.parts):
        raise InputError("%s must stay inside the repository: %s" % (label, value))
    return value


def _glob_to_regex(pattern: str) -> "re.Pattern[str]":
    return globmatch.glob_to_regex(pattern)


def _match_path(path: str, pattern: str) -> bool:
    return bool(globmatch.match_any(path, (pattern,)))


def _matches_any(path: str, patterns: Sequence[str]) -> bool:
    return bool(globmatch.match_any(path, patterns))


def _read_worktree(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _skip_dir(name: str) -> bool:
    return name in SKIP_DIRS or name.startswith(".")


def _revision_all_files(repo: Path, revision: str) -> List[str]:
    result = _git(repo, "ls-tree", "-r", "--name-only", "-z", revision)
    if result.returncode != 0:
        raise InputError("cannot list revision %s: %s" % (revision, result.stderr.decode("utf-8", "replace").strip()))
    files = []
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        path = raw.decode("utf-8", "replace")
        if any(_skip_dir(part) for part in PurePosixPath(path).parts[:-1]):
            continue
        files.append(path)
    return sorted(files)


def _worktree_all_files(repo: Path) -> List[str]:
    files = []
    for directory, dirs, names in os.walk(str(repo), followlinks=False):
        dirs[:] = [name for name in dirs if not _skip_dir(name)]
        for name in names:
            path = Path(directory) / name
            if path.is_file():
                files.append(path.relative_to(repo).as_posix())
    return sorted(files)


def _revision_python_files(repo: Path, revision: str) -> List[str]:
    return [path for path in _revision_all_files(repo, revision) if path.endswith(PYTHON_SUFFIX)]


def _worktree_python_files(repo: Path) -> List[str]:
    return [path for path in _worktree_all_files(repo) if path.endswith(PYTHON_SUFFIX)]


def _read_blobs(repo: Path, revision: str, paths: Sequence[str]) -> Dict[str, bytes]:
    if not paths:
        return {}
    proc = subprocess.Popen(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None
    out: Dict[str, bytes] = {}
    try:
        for path in paths:
            proc.stdin.write(("%s:%s\n" % (revision, path)).encode("utf-8"))
            proc.stdin.flush()
            header = proc.stdout.readline()
            if not header:
                break
            parts = header.split()
            if len(parts) == 3 and parts[1] == b"blob":
                size = int(parts[2])
                data = proc.stdout.read(size)
                proc.stdout.read(1)
                out[path] = data
            elif len(parts) == 2 and parts[1] == b"missing":
                continue
            else:
                break
    finally:
        proc.stdin.close()
        proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
    return out


def read_blob(repo: Path, revision: str, path: str) -> Optional[bytes]:
    """Read one repository-relative file at a revision (None when missing)."""
    _safe_relative_path(path, "path")
    result = _git(repo, "show", "%s:%s" % (revision, path))
    if result.returncode != 0:
        return None
    return result.stdout


# ---------- rules ----------


def _load_rules_bytes(raw: bytes, label: str) -> Dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise InputError("%s: invalid JSON (%s)" % (label, type(exc).__name__))
    if not isinstance(value, dict):
        raise InputError("%s: rules must be a JSON object" % label)
    return value


def load_rules_file(path: Path) -> Dict[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise InputError("cannot read rules %s: %s" % (path, exc))
    return _load_rules_bytes(raw, path.name)


def _validate_paths(value: str, label: str) -> None:
    _safe_relative_path(value, label)


def _validate_group_selector(selector: Any, groups: Set[str], label: str, allow_empty: bool = False) -> List[str]:
    errors = []
    if not isinstance(selector, list):
        return ["%s must be a list" % label]
    if not selector and not allow_empty:
        errors.append("%s must not be empty" % label)
    for item in selector:
        if not isinstance(item, str) or item not in groups:
            errors.append("%s references unknown group: %s" % (label, item))
    return errors


def _validate_overview(overview: Dict[str, Any]) -> List[str]:
    errors = []
    for field in ("structure", "diagram"):
        if "```" in str(overview.get(field) or ""):
            errors.append("architecture.overview.%s must not contain a triple-backtick fence" % field)
    notes = overview.get("notes") or {}
    if isinstance(notes, dict):
        for key, value in notes.items():
            if "```" in str(value or ""):
                errors.append("architecture.overview.notes.%s must not contain a triple-backtick fence" % key)
    return errors


def validate_rules(rules: Dict[str, Any]) -> List[str]:
    try:
        errors = list(js.load_validate(SCHEMA_PATH, rules))
    except js.SchemaError as exc:
        return ["rules schema is invalid: %s" % exc]
    if errors:
        return errors
    errors.extend(_validate_overview(rules["architecture"].get("overview") or {}))
    groups = set()
    layers = {layer.get("name") for layer in rules["architecture"]["layers"] if isinstance(layer, dict)}
    for group in rules["groups"]:
        ident = group["id"]
        if ident in groups:
            errors.append("duplicate group id: %s" % ident)
        groups.add(ident)
        if group["layer"] not in layers:
            errors.append("group %s references unknown layer: %s" % (ident, group["layer"]))
        for pattern in group["paths"]:
            try:
                _safe_glob(pattern, "group %s path" % ident)
            except InputError as exc:
                errors.append(str(exc))
        lifecycle = group.get("lifecycle", "active")
        if lifecycle == "deprecated" and not (group.get("replaced_by") or group.get("tombstone_reason")):
            errors.append("group %s has lifecycle=deprecated and must specify replaced_by or tombstone_reason" % ident)
        if lifecycle == "removed" and not group.get("tombstone_reason"):
            errors.append("group %s has lifecycle=removed and must specify tombstone_reason" % ident)
    for group in rules["groups"]:
        if "allow_importers" in group:
            errors.extend(_validate_group_selector(
                group["allow_importers"], groups, "group %s allow_importers" % group["id"], allow_empty=True,
            ))
    for root in rules["source_roots"]:
        if root == ".":
            continue
        try:
            _validate_paths(root, "source_roots entry")
        except InputError as exc:
            errors.append(str(exc))
    seen_rules = set()
    for category in ("forbidden", "cycles", "banned_calls", "methods", "types", "comments", "duplication"):
        for rule in rules["rules"][category]:
            ident = rule["id"]
            if not RULE_ID_RE.fullmatch(ident):
                errors.append("invalid rule id: %s" % ident)
            if ident in seen_rules:
                errors.append("duplicate rule id: %s" % ident)
            seen_rules.add(ident)
            if category == "forbidden":
                errors.extend(_validate_group_selector(rule["from"], groups, "rule %s from" % ident))
                errors.extend(_validate_group_selector(rule["to"], groups, "rule %s to" % ident))
            elif category == "cycles":
                errors.extend(_validate_group_selector(rule["groups"], groups, "rule %s groups" % ident, allow_empty=True))
            elif category == "banned_calls":
                errors.extend(_validate_group_selector(rule["from"], groups, "rule %s from" % ident, allow_empty=True))
                for pattern in rule["calls"]:
                    if not isinstance(pattern, str) or not pattern:
                        errors.append("rule %s has an empty call pattern" % ident)
            elif category in {"methods", "types", "comments", "duplication"}:
                for pattern in rule.get("exclude", []):
                    try:
                        _safe_glob(pattern, "rule %s exclude" % ident)
                    except InputError as exc:
                        errors.append(str(exc))
                for pattern in rule.get("allow", []):
                    try:
                        re.compile(pattern)
                    except re.error as exc:
                        errors.append("rule %s allow pattern is invalid: %s" % (ident, exc))
    return _dedup(errors)


# ---------- Python analysis ----------


def _module_name_for_root(path: str, root: str) -> Optional[str]:
    pure = PurePosixPath(path)
    if pure.suffix != PYTHON_SUFFIX:
        return None
    parts = list(pure.parts)
    root_parts = [] if root == "." else list(PurePosixPath(root).parts)
    if root_parts and parts[: len(root_parts)] != root_parts:
        return None
    rest = parts[len(root_parts):]
    if not rest:
        return None
    if rest[-1] == "__init__.py":
        rest = rest[:-1]
    elif rest[-1].endswith(PYTHON_SUFFIX):
        rest[-1] = rest[-1][: -len(PYTHON_SUFFIX)]
    else:
        return None
    return ".".join(rest) if rest else None


def _module_name(path: str, source_roots: Sequence[str]) -> Optional[str]:
    for root in sorted(source_roots, key=lambda value: (-len(value), value)):
        name = _module_name_for_root(path, root)
        if name:
            return name
    return None


def _module_index(files: Sequence[str], source_roots: Sequence[str]) -> Dict[str, str]:
    index: Dict[str, str] = {}
    for path in sorted(files):
        for root in source_roots:
            name = _module_name_for_root(path, root)
            if name:
                index.setdefault(name, path)
    return index


def _current_module(path: str, source_roots: Sequence[str]) -> Optional[str]:
    return _module_name(path, source_roots)


def _package_parts(path: str, source_roots: Sequence[str]) -> List[str]:
    module = _current_module(path, source_roots)
    if module is None:
        return []
    parts = module.split(".")
    if PurePosixPath(path).name != "__init__.py":
        parts = parts[:-1]
    return parts


def _longest_prefix(index: Dict[str, str], name: str) -> Optional[str]:
    parts = name.split(".")
    while parts:
        candidate = ".".join(parts)
        if candidate in index:
            return index[candidate]
        parts.pop()
    return None


def _resolve_import(
    node: ast.AST,
    path: str,
    source_roots: Sequence[str],
    index: Dict[str, str],
) -> List[Tuple[str, int, str]]:
    """Return (target_path, line, imported_module_name) for internal imports."""
    targets: List[Tuple[str, int, str]] = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            name = alias.name
            target = _longest_prefix(index, name)
            if target:
                targets.append((target, getattr(node, "lineno", 1), name))
    elif isinstance(node, ast.ImportFrom):
        base: List[str] = []
        if node.level:
            package = _package_parts(path, source_roots)
            if node.level > len(package) + 1:
                return targets
            base = package[: len(package) - (node.level - 1)] if node.level > 1 else package
        if node.module:
            base.extend(node.module.split("."))
        for alias in node.names:
            if alias.name == "*":
                candidate_parts = list(base)
            else:
                candidate_parts = list(base) + [alias.name]
            target = _longest_prefix(index, ".".join(candidate_parts))
            if target is None and base:
                target = _longest_prefix(index, ".".join(base))
            if target:
                targets.append((target, getattr(node, "lineno", 1), ".".join(candidate_parts)))
    return targets


def _alias_map(tree: ast.AST, path: str, source_roots: Sequence[str]) -> Dict[str, str]:
    aliases: Dict[str, str] = {}
    package = ".".join(_package_parts(path, source_roots))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
                else:
                    head = alias.name.split(".")[0]
                    aliases.setdefault(head, head)
        elif isinstance(node, ast.ImportFrom):
            base_parts: List[str] = []
            if node.level:
                parts = _package_parts(path, source_roots)
                if node.level > len(parts) + 1:
                    continue
                base_parts = parts[: len(parts) - (node.level - 1)] if node.level > 1 else parts
            if node.module:
                base_parts.extend(node.module.split("."))
            base = ".".join(base_parts)
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                aliases[bound] = (base + "." + alias.name) if base else alias.name
    if package:
        aliases.setdefault("__package__", package)
    return aliases


def _call_name(node: ast.AST, aliases: Dict[str, str]) -> Optional[str]:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = _call_name(node.value, aliases)
        if base is None:
            return None
        return base + "." + node.attr
    return None



def _finding(rule: str, severity: str, path: str, line: int, message: str, remediation: str) -> Dict[str, Any]:
    return {
        "rule": rule, "severity": severity, "path": path,
        "line": line, "message": message, "remediation": remediation,
    }


def _scan_file_ast(
    path: str,
    tree: ast.AST,
    source_roots: Sequence[str],
    index: Dict[str, str],
    collect_calls: bool,
) -> Tuple[List[Tuple[str, str, int, str]], Dict[str, str], List[ast.Call]]:
    """Single-pass AST walk collecting import edges and (optionally) call aliases + call nodes."""
    edges: List[Tuple[str, str, int, str]] = []
    aliases: Dict[str, str] = {}
    calls: List[ast.Call] = []
    pkg_parts: Optional[List[str]] = None
    Import = ast.Import
    ImportFrom = ast.ImportFrom
    Call = ast.Call

    for node in ast.walk(tree):
        node_type = type(node)
        if node_type is Import:
            for target, line, name in _resolve_import(node, path, source_roots, index):
                edges.append((path, target, line, name))
            if collect_calls:
                for alias in node.names:
                    if alias.asname:
                        aliases[alias.asname] = alias.name
                    else:
                        head = alias.name.split(".")[0]
                        aliases.setdefault(head, head)
        elif node_type is ImportFrom:
            for target, line, name in _resolve_import(node, path, source_roots, index):
                edges.append((path, target, line, name))
            if collect_calls:
                base_parts: List[str] = []
                if node.level:
                    if pkg_parts is None:
                        pkg_parts = _package_parts(path, source_roots)
                    if node.level > len(pkg_parts) + 1:
                        continue
                    base_parts = pkg_parts[: len(pkg_parts) - (node.level - 1)] if node.level > 1 else list(pkg_parts)
                if node.module:
                    base_parts.extend(node.module.split("."))
                base = ".".join(base_parts)
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    bound = alias.asname or alias.name
                    aliases[bound] = (base + "." + alias.name) if base else alias.name
        elif collect_calls and node_type is Call:
            calls.append(node)

    if collect_calls:
        if pkg_parts is None:
            pkg_parts = _package_parts(path, source_roots)
        if pkg_parts:
            aliases.setdefault("__package__", ".".join(pkg_parts))
    return edges, aliases, calls


def _call_findings_from_scan(
    path: str,
    calls: Sequence[ast.Call],
    aliases: Dict[str, str],
    rules: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    if not calls or not rules:
        return findings
    for node in calls:
        name = _call_name(node.func, aliases)
        if name is None:
            continue
        lineno = getattr(node, "lineno", 1)
        for rule in rules:
            if any(fnmatch.fnmatchcase(name, pattern) for pattern in rule["calls"]):
                findings.append(_finding(rule["id"], rule["severity"], path, lineno,
                                         "banned call: %s" % name, rule["comment"]))
    return findings


def _edges_for_file(
    path: str,
    tree: ast.AST,
    source_roots: Sequence[str],
    index: Dict[str, str],
) -> List[Tuple[str, str, int, str]]:
    edges, _, _ = _scan_file_ast(path, tree, source_roots, index, collect_calls=False)
    return edges


def _pattern_specificity(pattern: str) -> Tuple[int, int, int, int, int, int]:
    """Return a comparison key where larger tuples represent more specific globs."""
    norm = pattern.strip("/")
    has_glob = any(ch in norm for ch in "*?[")
    parts = [p for p in norm.split("/") if p]
    static_prefix_segments = 0
    static_prefix_chars = 0
    for part in parts:
        if any(ch in part for ch in "*?["):
            break
        static_prefix_segments += 1
        static_prefix_chars += len(part)
    double_stars = sum(1 for p in parts if p == "**")
    single_wildcards = norm.replace("**", "").count("*") + norm.count("?") + norm.count("[")
    literal_chars = len(re.sub(r"\[[^\]]*\]|[*?]", "", norm))
    return (
        0 if has_glob else 1,
        static_prefix_segments,
        static_prefix_chars,
        -double_stars,
        literal_chars,
        -single_wildcards,
    )


def _group_for_path(path: str, groups: Sequence[Dict[str, Any]]) -> Optional[str]:
    best_group: Optional[str] = None
    best_spec: Optional[Tuple[int, int, int, int, int, int]] = None
    for group in sorted(groups, key=lambda item: item["id"]):
        for pattern in group["paths"]:
            if _match_path(path, pattern):
                spec = _pattern_specificity(pattern)
                if best_spec is None or spec > best_spec:
                    best_spec = spec
                    best_group = group["id"]
    return best_group


def _tarjan_sccs(adjacency: Dict[str, Sequence[str]]) -> List[List[str]]:
    """O(V + E) iterative Tarjan strongly connected components."""
    nodes = sorted(set(adjacency) | {t for targets in adjacency.values() for t in targets})
    index_counter = 0
    indices: Dict[str, int] = {}
    lowlink: Dict[str, int] = {}
    on_stack: Set[str] = set()
    tarjan_stack: List[str] = []
    sccs: List[List[str]] = []

    for root in nodes:
        if root in indices:
            continue
        call_stack: List[Tuple[str, int]] = [(root, 0)]
        indices[root] = lowlink[root] = index_counter
        index_counter += 1
        tarjan_stack.append(root)
        on_stack.add(root)
        while call_stack:
            node, edge_idx = call_stack[-1]
            neighbors = adjacency.get(node, ())
            if edge_idx < len(neighbors):
                call_stack[-1] = (node, edge_idx + 1)
                neighbor = neighbors[edge_idx]
                if neighbor not in indices:
                    indices[neighbor] = lowlink[neighbor] = index_counter
                    index_counter += 1
                    tarjan_stack.append(neighbor)
                    on_stack.add(neighbor)
                    call_stack.append((neighbor, 0))
                elif neighbor in on_stack:
                    if indices[neighbor] < lowlink[node]:
                        lowlink[node] = indices[neighbor]
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[node] < lowlink[parent]:
                        lowlink[parent] = lowlink[node]
                if lowlink[node] == indices[node]:
                    comp: List[str] = []
                    while True:
                        member = tarjan_stack.pop()
                        on_stack.discard(member)
                        comp.append(member)
                        if member == node:
                            break
                    sccs.append(sorted(comp))
    sccs.sort(key=lambda comp: comp[0])
    return sccs


def _enumerate_cycles(adjacency: Dict[str, Set[str]], limit: int = 50) -> List[Tuple[str, ...]]:
    """Find up to *limit* canonical elementary cycles via Tarjan SCC + Johnson's algorithm."""
    sorted_adj: Dict[str, List[str]] = {u: sorted(vs) for u, vs in adjacency.items()}
    cycles: List[Tuple[str, ...]] = []
    seen_cycles: Set[Tuple[str, ...]] = set()

    for scc in _tarjan_sccs(sorted_adj):
        if len(cycles) >= limit:
            break
        for node in scc:
            if len(cycles) >= limit:
                break
            if node in adjacency.get(node, ()):
                cyc = (node,)
                if cyc not in seen_cycles:
                    seen_cycles.add(cyc)
                    cycles.append(cyc)
        if len(scc) < 2 or len(cycles) >= limit:
            continue

        for idx, start in enumerate(scc):
            if len(cycles) >= limit:
                break
            sub_nodes = set(scc[idx:])
            raw_sub_adj: Dict[str, List[str]] = {
                u: [v for v in sorted_adj.get(u, ()) if v in sub_nodes and v != u]
                for u in scc[idx:]
            }
            start_scc: Optional[Set[str]] = None
            for comp in _tarjan_sccs(raw_sub_adj):
                if start in comp:
                    if len(comp) >= 2:
                        start_scc = set(comp)
                    break
            if not start_scc:
                continue
            sub_adj: Dict[str, List[str]] = {
                u: [v for v in raw_sub_adj[u] if v in start_scc]
                for u in sorted(start_scc)
            }

            blocked: Set[str] = set()
            block_map: Dict[str, Set[str]] = {}
            path_stack: List[str] = []

            def unblock(u: str) -> None:
                queue = [u]
                while queue:
                    curr = queue.pop()
                    if curr in blocked:
                        blocked.remove(curr)
                        queue.extend(block_map.pop(curr, ()))

            def circuit(v: str) -> bool:
                if len(cycles) >= limit:
                    return False
                found = False
                path_stack.append(v)
                blocked.add(v)
                for w in sub_adj.get(v, ()):
                    if len(cycles) >= limit:
                        break
                    if w == start:
                        cyc = tuple(path_stack)
                        if cyc not in seen_cycles:
                            seen_cycles.add(cyc)
                            cycles.append(cyc)
                        found = True
                    elif w not in blocked:
                        if circuit(w):
                            found = True
                if found:
                    unblock(v)
                else:
                    for w in sub_adj.get(v, ()):
                        block_map.setdefault(w, set()).add(v)
                path_stack.pop()
                return found

            circuit(start)

    cycles.sort()
    return cycles[:limit]


def _cycle_findings(
    edges: Sequence[Tuple[str, str]],
    edge_example: Dict[Tuple[str, str], Tuple[str, int]],
    rules: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    for rule in rules:
        allowed = set(rule["groups"]) if rule["groups"] else None
        adjacency: Dict[str, Set[str]] = {}
        for source, target in edges:
            if allowed is not None and (source not in allowed or target not in allowed):
                continue
            adjacency.setdefault(source, set()).add(target)
        for cycle in _enumerate_cycles(adjacency, limit=50):
            path = list(cycle) + [cycle[0]]
            examples = []
            first = None
            for left, right in zip(cycle, list(cycle[1:]) + [cycle[0]]):
                example = edge_example.get((left, right))
                if example:
                    first = first or example
                    examples.append("%s -> %s (%s:%d)" % (left, right, example[0], example[1]))
            findings.append(_finding(
                rule["id"], rule["severity"], first[0] if first else "", first[1] if first else 1,
                "dependency cycle: %s%s" % (" -> ".join(path),
                                            ("; " + "; ".join(examples)) if examples else ""),
                rule["comment"],
            ))
    return findings


def _call_findings(
    path: str,
    tree: ast.AST,
    group: Optional[str],
    source_roots: Sequence[str],
    rules: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    aliases = _alias_map(tree, path, source_roots)
    for rule in rules:
        if rule["from"] and (group is None or group not in set(rule["from"])):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _call_name(node.func, aliases)
            if name is None:
                continue
            if any(fnmatch.fnmatchcase(name, pattern) for pattern in rule["calls"]):
                findings.append(_finding(rule["id"], rule["severity"], path, getattr(node, "lineno", 1),
                                         "banned call: %s" % name, rule["comment"]))
    return findings



def _diff_changes_since_base(repo: Path, base: str, head: str, worktree: bool) -> Tuple[List[str], List[str]]:
    """Return (added_paths, modified_paths) relative to base."""
    args = ["diff", "--name-status", "-z", base] if worktree else ["diff", "--name-status", "-z", base, head]
    result = _git(repo, *args)
    if result.returncode != 0:
        raise InputError("cannot diff against base %s: %s" % (base, result.stderr.decode("utf-8", "replace").strip()))
    added: List[str] = []
    modified: List[str] = []
    tokens = result.stdout.split(b"\0")
    i = 0
    while i < len(tokens):
        status_b = tokens[i]
        i += 1
        if not status_b:
            continue
        status = status_b.decode("utf-8", "replace")
        if status.startswith(("R", "C")):
            if i + 1 < len(tokens):
                new_path = tokens[i + 1].decode("utf-8", "replace")
                added.append(new_path)
            i += 2
        else:
            if i < len(tokens):
                path = tokens[i].decode("utf-8", "replace")
                if status == "A":
                    added.append(path)
                elif status == "M":
                    modified.append(path)
            i += 1
    if worktree:
        untracked = _git(repo, "ls-files", "--others", "--exclude-standard", "-z")
        if untracked.returncode == 0:
            for raw in untracked.stdout.split(b"\0"):
                if raw:
                    added.append(raw.decode("utf-8", "replace"))
    return sorted(set(added)), sorted(set(modified))


def _lifecycle_findings(
    repo: Path,
    all_files: Sequence[str],
    forwarded: Sequence[Tuple[str, str, int, str]],
    group_by_path: Dict[str, Optional[str]],
    groups: Sequence[Dict[str, Any]],
    head: str,
    worktree: bool,
    base: Optional[str] = None,
) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    groups_by_id = {g["id"]: g for g in groups}

    # 1. Removed group tombstone resurrection (language-agnostic)
    for group in groups:
        if group.get("lifecycle", "active") != "removed":
            continue
        reason = group.get("tombstone_reason") or "module removed"
        replaced = group.get("replaced_by")
        remediation = "Step 1: delete the resurrected file under removed group `%s` (%s).\nStep 2: %s" % (
            group["id"],
            reason,
            ("migrate to `%s` instead." % replaced) if replaced else "do not recreate removed modules.",
        )
        for path in all_files:
            if _matches_any(path, group["paths"]):
                findings.append(_finding(
                    "lifecycle-removed", "error", path, 1,
                    "removed group %s resurrected (%s)" % (group["id"], reason),
                    remediation,
                ))

    # 2. Deprecated & frozen cross-group imports
    for source, target, line, name in forwarded:
        from_group = group_by_path.get(source)
        to_group = group_by_path.get(target)
        if not to_group or from_group == to_group:
            continue
        target_meta = groups_by_id.get(to_group) or {}
        lifecycle = target_meta.get("lifecycle", "active")
        if lifecycle not in ("deprecated", "frozen"):
            continue
        allowed = set(target_meta.get("allow_importers") or ())
        if from_group and from_group in allowed:
            continue
        replaced = target_meta.get("replaced_by")
        reason = target_meta.get("tombstone_reason") or ""
        hint = ("migrate import to `%s`" % replaced) if replaced else (reason or "avoid adding dependencies on this group")
        if lifecycle == "deprecated":
            findings.append(_finding(
                "lifecycle-deprecated", "error", source, line,
                "%s imports deprecated group %s (%s)%s" % (
                    from_group or "<ungrouped>", to_group, name,
                    ("; replaced_by: %s" % replaced) if replaced else "",
                ),
                "Step 1: remove import of deprecated group `%s`.\nStep 2: %s." % (to_group, hint),
            ))
        elif lifecycle == "frozen":
            findings.append(_finding(
                "lifecycle-frozen", "warn", source, line,
                "%s imports frozen group %s (%s)" % (from_group or "<ungrouped>", to_group, name),
                "Step 1: confirm whether dependency on frozen group `%s` is strictly required.\nStep 2: %s." % (to_group, hint),
            ))

    # 3. Frozen group incremental diff guard when --base is supplied
    if base:
        frozen_groups = [g for g in groups if g.get("lifecycle", "active") == "frozen"]
        if frozen_groups:
            added, modified = _diff_changes_since_base(repo, base, head, worktree)
            for path in added:
                for group in frozen_groups:
                    if _matches_any(path, group["paths"]):
                        replaced = group.get("replaced_by")
                        findings.append(_finding(
                            "lifecycle-frozen-add", "error", path, 1,
                            "new file added inside frozen group %s" % group["id"],
                            "Step 1: remove the new file from frozen group `%s`.\nStep 2: %s" % (
                                group["id"],
                                ("add new functionality in `%s` instead." % replaced) if replaced else "frozen groups only accept critical bugfixes.",
                            ),
                        ))
                        break
            for path in modified:
                for group in frozen_groups:
                    if _matches_any(path, group["paths"]):
                        findings.append(_finding(
                            "lifecycle-frozen-mod", "warn", path, 1,
                            "existing file modified inside frozen group %s" % group["id"],
                            "Step 1: verify this change is a critical bugfix only.\nStep 2: move new features to the replacement module.",
                        ))
                        break
    return findings


def _analyze(
    repo: Path,
    files: Sequence[str],
    blobs: Dict[str, bytes],
    rules: Dict[str, Any],
    revision_label: str,
    all_files: Optional[Sequence[str]] = None,
    head: str = "HEAD",
    worktree: bool = False,
    base: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    findings: List[Dict[str, Any]] = []
    infos: List[str] = []
    parsed: Dict[str, ast.AST] = {}
    sources: Dict[str, str] = {}
    for path in files:
        raw = blobs.get(path)
        if raw is None:
            infos.append("%s: file disappeared at %s" % (path, revision_label))
            continue
        try:
            source = raw.decode("utf-8")
        except UnicodeError:
            infos.append("%s: not UTF-8; skipped" % path)
            continue
        try:
            tree = ast.parse(source, filename=path)
        except SyntaxError as exc:
            infos.append("%s:%s: syntax error; skipped (%s)" % (path, exc.lineno or 1, exc.msg))
            continue
        sources[path] = source
        parsed[path] = tree
    source_roots = rules["source_roots"]
    index = _module_index(list(parsed), source_roots)
    groups = rules["groups"]
    group_by_path: Dict[str, Optional[str]] = {path: _group_for_path(path, groups) for path in parsed}
    banned_calls = rules["rules"]["banned_calls"]
    banned_by_group: Dict[Optional[str], List[Dict[str, Any]]] = {}
    global_banned_calls: List[Dict[str, Any]] = []
    for rule in banned_calls:
        if not rule["from"]:
            global_banned_calls.append(rule)
        else:
            for fg in rule["from"]:
                banned_by_group.setdefault(fg, []).append(rule)

    edges: List[Tuple[str, str]] = []
    edge_example: Dict[Tuple[str, str], Tuple[str, int]] = {}
    forwarded: List[Tuple[str, str, int, str]] = []
    for path, tree in parsed.items():
        group = group_by_path.get(path)
        applicable_calls = (
            (global_banned_calls + banned_by_group.get(group, []))
            if banned_calls else ()
        )
        file_edges, aliases, call_nodes = _scan_file_ast(
            path, tree, source_roots, index, collect_calls=bool(applicable_calls),
        )
        for source, target, line, name in file_edges:
            from_group = group_by_path.get(source)
            to_group = group_by_path.get(target)
            if from_group and to_group and from_group != to_group:
                edges.append((from_group, to_group))
                edge_example.setdefault((from_group, to_group), (source, line))
            forwarded.append((source, target, line, name))
        if applicable_calls:
            findings.extend(_call_findings_from_scan(path, call_nodes, aliases, applicable_calls))

    forbidden_index: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for rule in rules["rules"]["forbidden"]:
        for fg in rule["from"]:
            for tg in rule["to"]:
                forbidden_index.setdefault((fg, tg), []).append(rule)
    if forbidden_index:
        for source, target, line, name in forwarded:
            from_group = group_by_path.get(source)
            to_group = group_by_path.get(target)
            if from_group and to_group:
                for rule in forbidden_index.get((from_group, to_group), ()):
                    findings.append(_finding(
                        rule["id"], rule["severity"], source, line,
                        "%s imports %s (%s -> %s)" % (from_group, to_group, name, to_group),
                        rule["comment"],
                    ))
    findings.extend(_cycle_findings(edges, edge_example, rules["rules"]["cycles"]))
    findings.extend(_lifecycle_findings(
        repo,
        all_files if all_files is not None else files,
        forwarded,
        group_by_path,
        groups,
        head,
        worktree,
        base=base,
    ))
    for category in UNIMPLEMENTED_RULE_CATEGORIES:
        for rule in rules["rules"].get(category) or ():
            findings.append(_finding(
                rule["id"],
                "warn",
                RULES_REL,
                1,
                "rule category '%s' is not enforced by arch_check.py (legacy/unimplemented rule ignored)" % category,
                "Step 1: remove unimplemented '%s' rule `%s` from %s or enforce it in a dedicated linter.\n"
                "Step 2: use supported categories (forbidden, cycles, banned_calls, lifecycle) for blocking gates."
                % (category, rule["id"], RULES_REL),
            ))
    findings = _sort_findings(findings)
    return findings, infos


def _sort_findings(findings: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    unique: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    for item in findings:
        key = (item["severity"], item["rule"], item["path"], item["line"], item["message"])
        unique.setdefault(key, item)
    return [unique[key] for key in sorted(unique)]


# ---------- checking ----------


def _revision_blobs(repo: Path, head: str, files: Sequence[str], worktree: bool) -> Dict[str, bytes]:
    if worktree:
        blobs = {}
        for path in files:
            data = _read_worktree(repo / path)
            if data is not None:
                blobs[path] = data
        return blobs
    return _read_blobs(repo, head, files)


def check_repo(
    repo: Path,
    head: str = "HEAD",
    rules: Optional[Dict[str, Any]] = None,
    worktree: bool = False,
    base: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[str], Dict[str, Any]]:
    repo = _resolve_repo(repo)
    if rules is None:
        raw = _read_worktree(repo / RULES_REL) if worktree else read_blob(repo, head, RULES_REL)
        if raw is None:
            return [], ["%s: rules not found; arch-check skipped" % RULES_REL], {}
        rules = _load_rules_bytes(raw, RULES_REL)
    errors = validate_rules(rules)
    if errors:
        raise InputError("; ".join(errors))
    all_files = _worktree_all_files(repo) if worktree else _revision_all_files(repo, head)
    files = [path for path in all_files if path.endswith(PYTHON_SUFFIX)]
    has_lifecycle_groups = any(g.get("lifecycle", "active") in ("removed", "frozen") for g in rules.get("groups") or ())
    has_unimplemented_rules = any(rules["rules"].get(cat) for cat in UNIMPLEMENTED_RULE_CATEGORIES)
    if not files and not has_lifecycle_groups and not has_unimplemented_rules:
        return [], ["no Python files found; arch-check skipped"], rules
    blobs = _revision_blobs(repo, head, files, worktree)
    findings, infos = _analyze(
        repo, files, blobs, rules, "working tree" if worktree else head,
        all_files=all_files, head=head, worktree=worktree, base=base,
    )
    if not files:
        infos.append("no Python files found; ran language-agnostic lifecycle checks only")
    if not worktree:
        if _git(repo, "cat-file", "-e", "%s:%s" % (head, LEGACY_GRAPH_REL)).returncode == 0:
            infos.append("%s exists but is no longer read; delete it after creating %s" % (LEGACY_GRAPH_REL, RULES_REL))
    return findings, _dedup(infos), rules


# ---------- guide rendering ----------



def render_guide(rules: Dict[str, Any]) -> bytes:
    """Render a concise dependency-boundary summary (ARCHITECTURE.md may be edited directly)."""
    arch = rules.get("architecture") or {}
    lines = [
        "# %s" % (arch.get("title") or "项目架构"),
        "",
        arch.get("summary") or "按层分包：上层可以调用下层，下层不得反向依赖上层。",
        "",
        "## 层级与依赖边界（源自 `docs/ARCH-CHECK.json`）",
        "",
    ]
    layers = arch.get("layers") or []
    if layers:
        lines.extend(["| 层级 | 说明 |", "|---|---|"])
        for layer in layers:
            lines.append("| `%s` | %s |" % (layer.get("name", ""), layer.get("description") or layer.get("summary", "")))
        lines.append("")
    groups = rules.get("groups") or []
    if groups:
        has_lifecycle = any(g.get("lifecycle", "active") != "active" for g in groups)
        if has_lifecycle:
            lines.extend(["| 模块组 | 层级 | 状态 | 路径 | 替代 / 说明 |", "|---|---|---|---|---|"])
            for g in groups:
                note_parts = []
                if g.get("replaced_by"):
                    note_parts.append("replaced_by: `%s`" % g["replaced_by"])
                if g.get("tombstone_reason"):
                    note_parts.append(str(g["tombstone_reason"]))
                lines.append("| `%s` | `%s` | `%s` | `%s` | %s |" % (
                    g.get("id", ""), g.get("layer", ""), g.get("lifecycle", "active"),
                    ", ".join(g.get("paths") or []), "; ".join(note_parts) or "—",
                ))
        else:
            lines.extend(["| 模块组 | 层级 | 路径 |", "|---|---|---|"])
            for g in groups:
                lines.append("| `%s` | `%s` | `%s` |" % (g.get("id", ""), g.get("layer", ""), ", ".join(g.get("paths") or [])))
        lines.append("")
    forbidden = (rules.get("rules") or {}).get("forbidden") or []
    if forbidden:
        lines.append("## 禁止依赖")
        lines.append("")
        for r in forbidden:
            lines.append("- `%s` (`%s`): `%s` -> `%s` — %s" % (
                r.get("id", ""), r.get("severity", "error"),
                ",".join(r.get("from") or []), ",".join(r.get("to") or []),
                str(r.get("comment", "")).splitlines()[0]))
        lines.append("")
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


def render_guide_check(repo: Path, head: str, rules: Dict[str, Any], worktree: bool = False) -> List[str]:
    """Non-blocking: docs/ARCHITECTURE.md is directly maintainable without JSON drift failures."""
    return []


# ---------- init / hook ----------


def _template_rules() -> Dict[str, Any]:
    return {
        "schema": SCHEMA_NAME,
        "version": 1,
        "language": "python",
        "source_roots": ["."],
        "architecture": {
            "title": "项目架构",
            "summary": "按层分包：上层可以调用下层，下层不得反向依赖上层；跨层共享能力下沉到更低的层。",
            "layers": [],
            "placement": [],
            "overview": {
                "project": {"name": "", "repository": "", "team": "", "updated": ""},
                "structure": "",
                "diagram": "",
                "components": [],
                "data_stores": [],
                "integrations": [],
                "deployment": {"cloud": "", "services": [], "ci_cd": "", "monitoring": ""},
                "security": {"authentication": "", "authorization": "", "encryption": "", "practices": []},
                "development": {"setup": "", "test_frameworks": [], "quality_tools": []},
                "roadmap": [],
                "notes": {},
            },
        },
        "groups": [],
        "rules": {
            "forbidden": [],
            "cycles": [],
            "banned_calls": [],
            "methods": [],
            "types": [],
            "comments": [],
            "duplication": [],
        },
    }


def init_repo(repo: Path) -> Path:
    repo = _resolve_repo(repo)
    rules_path = repo / RULES_REL
    if rules_path.exists():
        raise InputError("%s already exists; refusing to overwrite" % RULES_REL)
    rules = _template_rules()
    guide_path = repo / GUIDE_REL
    rules_path.parent.mkdir(parents=True, exist_ok=True)
    rules_path.write_bytes(_pretty_json(rules))
    if not guide_path.exists():
        guide_path.write_bytes(render_guide(rules))
    return rules_path


MARK_BEGIN = "# >>> arch-check (managed) >>>"
MARK_END = "# <<< arch-check (managed) <<<"


def _hook_block() -> str:
    python = shlex.quote(sys.executable)
    script = shlex.quote(str(Path(__file__).resolve()))
    return "\n".join([
        MARK_BEGIN,
        'if git cat-file -e "HEAD:docs/ARCH-CHECK.json" 2>/dev/null; then',
        '  %s %s check --repo "$(git rev-parse --show-toplevel)" --head HEAD --rules docs/ARCH-CHECK.json' % (python, script),
        '  status=$?',
        '  if [ "$status" -ne 0 ]; then',
        '    echo "arch-check blocked this push." >&2',
        '    echo "Step 1: fix the violations above; if a rule is wrong, update docs/ARCH-CHECK.json (and docs/ARCHITECTURE.md if needed)." >&2',
        '    echo "Step 2: commit the fix and push again. The feature candidate gate enforces the same rules." >&2',
        '    exit "$status"',
        '  fi',
        'elif [ -f "docs/ARCH-CHECK.json" ]; then',
        '  echo "arch-check: docs/ARCH-CHECK.json is present but not committed; commit it to enable the pre-push check." >&2',
        'fi',
        MARK_END,
    ])


def install_hook(repo: Path) -> Path:
    repo = _resolve_repo(repo)
    result = _git(repo, "rev-parse", "--git-path", "hooks")
    if result.returncode != 0:
        raise InputError("not a git repository: %s" % repo)
    hooks_dir = Path(result.stdout.decode("utf-8", "replace").strip())
    if not hooks_dir.is_absolute():
        hooks_dir = (repo / hooks_dir).resolve()
    hook = hooks_dir / "pre-push"
    existing = ""
    if hook.exists():
        try:
            existing = hook.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise InputError("cannot read existing pre-push hook: %s" % exc)
        first = existing.splitlines()[0] if existing.splitlines() else ""
        if first.startswith("#!") and "sh" not in first:
            raise InputError("existing pre-push hook is not a POSIX shell script; refusing to modify it")
    block = _hook_block()
    has_begin = MARK_BEGIN in existing
    has_end = MARK_END in existing
    if has_begin != has_end:
        raise InputError("existing pre-push hook has mismatched arch-check markers")
    if has_begin and has_end:
        if existing.index(MARK_END) < existing.index(MARK_BEGIN):
            raise InputError("existing pre-push hook has inverted arch-check markers (end before begin)")
        before, rest = existing.split(MARK_BEGIN, 1)
        _old, after = rest.split(MARK_END, 1)
        content = before.rstrip("\n") + "\n" + block + after
    else:
        content = (existing.rstrip("\n") + "\n\n" if existing.strip() else "#!/bin/sh\n\n") + block + "\n"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook.write_text(content, encoding="utf-8")
    hook.chmod(0o755)
    return hook


# ---------- reporting ----------


def _print_findings(findings: Sequence[Dict[str, Any]], infos: Sequence[str]) -> None:
    for item in findings:
        label = {"error": "FAIL", "warn": "WARN", "info": "INFO"}.get(item["severity"], "INFO")
        print("%s [%s] %s:%d — %s" % (label, item["rule"], item["path"], item["line"], item["message"]))
        for line in str(item["remediation"]).splitlines():
            print("  " + line.strip())
    for info in infos:
        print("INFO " + info)


def _summary(findings: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    return {
        "errors": sum(1 for item in findings if item["severity"] == "error"),
        "warnings": sum(1 for item in findings if item["severity"] == "warn"),
        "infos": sum(1 for item in findings if item["severity"] == "info"),
    }


def _rules_digest(raw: bytes) -> str:
    return _sha256(raw)


def _load_rules_for_cli(repo: Path, head: str, rules_path: str, worktree: bool) -> Tuple[Dict[str, Any], bytes]:
    relative = PurePosixPath(rules_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise InputError("rules path must stay inside the repository: %s" % rules_path)
    raw = _read_worktree(repo / relative) if worktree else read_blob(repo, head, relative.as_posix())
    if raw is None:
        raise InputError("rules not found at %s: %s" % ("working tree" if worktree else head, rules_path))
    return _load_rules_bytes(raw, rules_path), raw


def _run_check(args) -> int:
    try:
        repo = _resolve_repo(Path(args.repo))
        rules, raw = _load_rules_for_cli(repo, args.head, args.rules, args.worktree)
        errors = validate_rules(rules)
        if errors:
            print("ERROR: " + "; ".join(errors), file=sys.stderr)
            return 2
        findings, infos, _ = check_repo(repo, args.head, rules=rules, worktree=args.worktree, base=args.base)
        guide_errors = render_guide_check(repo, args.head, rules, worktree=args.worktree)
        for error in guide_errors:
            findings.append(_finding(
                "architect-guide", "error", GUIDE_REL, 1, error,
                "Step 1: update docs/ARCHITECTURE.md (or run `arch_check.py render write` for a starter summary).\n"
                "Step 2: commit docs/ARCHITECTURE.md.",
            ))
        findings = _sort_findings(findings)
        _print_findings(findings, infos)
        summary = _summary(findings)
        summary["infos"] += len(infos)
        print("arch-check: %d error(s), %d warning(s); rules %s" % (
            summary["errors"], summary["warnings"], args.rules))
        if args.json:
            report = {
                "schema": "agent-dev.arch-check-report/v1",
                "rules_sha256": _rules_digest(raw),
                "findings": findings,
                "infos": list(infos),
                "summary": summary,
            }
            json_out = Path(args.json)
            json_out.parent.mkdir(parents=True, exist_ok=True)
            json_out.write_bytes(_pretty_json(report))
        if summary["errors"]:
            return 1
        if args.strict and summary["warnings"]:
            return 1
        return 0
    except (InputError, OSError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2


def _run_validate(args) -> int:
    try:
        repo = _resolve_repo(Path(args.repo))
        rules, _raw = _load_rules_for_cli(repo, args.head, args.rules, args.worktree)
        errors = validate_rules(rules)
    except InputError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    if errors:
        for error in errors:
            print("FAIL " + error)
        print("rules errors=%d" % len(errors))
        return 2
    print("rules OK: %s" % args.rules)
    return 0


def _run_render(args) -> int:
    try:
        repo = _resolve_repo(Path(args.repo))
        worktree = True if args.action == "write" else args.worktree
        rules, _raw = _load_rules_for_cli(repo, args.head, args.rules, worktree)
        errors = validate_rules(rules)
        if errors:
            print("ERROR: " + "; ".join(errors), file=sys.stderr)
            return 2
        expected = render_guide(rules)
        path = repo / GUIDE_REL
        if args.action == "write":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(expected)
            print("guide written: %s" % GUIDE_REL)
            return 0
        check_errors = render_guide_check(repo, args.head, rules, worktree=args.worktree)
        if check_errors:
            for err in check_errors:
                print("FAIL " + err)
            return 1
        print("guide ok (directly maintainable): %s" % GUIDE_REL)
        return 0
    except (InputError, OSError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2


def _run_init(args) -> int:
    try:
        path = init_repo(Path(args.repo))
    except (InputError, OSError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    print("created %s and %s; edit rules and maintain %s directly (render write is optional)" % (
        path.name, GUIDE_REL, GUIDE_REL))
    return 0


def _run_install_hook(args) -> int:
    try:
        path = install_hook(Path(args.repo))
    except InputError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    print("installed arch-check pre-push hook: %s" % path)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="deterministic Python ARCH-CHECK")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(target, *, head=True, rules=True):
        target.add_argument("--repo", required=True)
        if head:
            target.add_argument("--head", default="HEAD")
            target.add_argument("--worktree", action="store_true")
        if rules:
            target.add_argument("--rules", default=RULES_REL)

    check_p = sub.add_parser("check")
    common(check_p)
    check_p.add_argument("--base", default=None, help="基准 revision，用于检测 frozen 组增量新增/修改")
    check_p.add_argument("--json")
    check_p.add_argument("--strict", action="store_true")
    check_p.set_defaults(func=_run_check)

    validate_p = sub.add_parser("validate")
    common(validate_p)
    validate_p.set_defaults(func=_run_validate)

    render_p = sub.add_parser("render")
    render_p.add_argument("action", choices=("write", "check"))
    common(render_p)
    render_p.set_defaults(func=_run_render)

    init_p = sub.add_parser("init")
    init_p.add_argument("--repo", required=True)
    init_p.set_defaults(func=_run_init)

    hook_p = sub.add_parser("install-hook")
    hook_p.add_argument("--repo", required=True)
    hook_p.set_defaults(func=_run_install_hook)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
