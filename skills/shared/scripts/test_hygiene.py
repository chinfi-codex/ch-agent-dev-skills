#!/usr/bin/env python3
"""Deterministic anti-bloat test governance engine (stdlib-only, python3 -I safe).

Shared by ``ticket_context.py`` (gate-2 plan check), ``process_check.py``
(ticket semantic test-change gate), ``feature_closeout.py`` (candidate freeze /
check hygiene gate), and runnable directly as a fast static CLI check.

Public API:
    governance_policy(verify_policy) -> dict
    is_transient_path(path, transient_dir) -> bool
    is_append_only_change(repo, base, head, path) -> (bool, str)
    classify_test_changes(repo, base, head, files, policy, spec_entries=None) -> dict
    check_plan_tests(spec_entries, active_scopes, dependencies, policy) -> dict
    check_quarantine_diff(repo, base, head, quarantine_path, max_age_days, today=None) -> list[dict]
    check_quarantine_file(repo, head, quarantine_path, max_age_days, today=None) -> list[dict]
    check_candidate_hygiene(repo, review_base, candidate, spec_entries, policy, today=None) -> dict

CLI:
    python3 test_hygiene.py check --repo REPO [--base REV] [--head HEAD]
                                  [--config dev/agents-config.md]
                                  [--python-ast] [--json]
"""
from __future__ import annotations

import argparse
import ast
import copy
import datetime as _dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agents_config
from globmatch import match_any


DEFAULT_TEST_PATTERNS = [
    "tests/**", "**/tests/**", "test/**", "**/test/**", "**/test_*", "**/*_test.*",
    "**/*.test.*", "**/*.spec.*",
]
_TEST_FILE_SUFFIXES = (".py", ".sh", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs", ".java", ".kt")
_SKIP_LINE_RE = re.compile(
    r"(?:\b(?:xit|xdescribe|xtest|it\.skip|test\.skip|describe\.skip|t\.Skip)\b|@Disabled|#\[ignore\])"
)
_DOC_ASSERT_RE = re.compile(r"""(?:docs/[^\s'"]+\.md|AGENTS\.md|CLAUDE\.md|GLOSSARY\.md)""")
_LOCAL_MD_PATH_RE = re.compile(r"((?:dev|docs)/[^\s,;)'\"`]+\.md)")


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-c", "core.quotepath=off", "-C", str(repo), *args],
        capture_output=True, text=True,
    )
    if check and result.returncode != 0:
        raise ValueError("git %s failed: %s" % (" ".join(args), result.stderr.strip()))
    return result


def _git_blob(repo: Path, rev: str, path: str) -> Optional[str]:
    result = _git(repo, "show", "%s:%s" % (rev, path), check=False)
    if result.returncode != 0:
        return None
    return result.stdout


def _git_path_exists(repo: Path, rev: str, path: str) -> bool:
    result = _git(repo, "cat-file", "-e", "%s:%s" % (rev, path), check=False)
    return result.returncode == 0


def _normalize_prefix(value: Optional[str]) -> Optional[str]:
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip().rstrip("/")
    return cleaned or None


def is_transient_path(path: str, transient_dir: Optional[str]) -> bool:
    prefix = _normalize_prefix(transient_dir)
    if not prefix:
        return False
    return path == prefix or path.startswith(prefix + "/")


def governance_policy(verify_policy: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return merged test-governance settings with safe legacy defaults."""
    base = copy.deepcopy(agents_config._TEST_GOVERNANCE_DEFAULTS)
    raw = (verify_policy or {}).get("test-governance")
    if isinstance(raw, dict):
        for key, value in raw.items():
            base[key] = copy.deepcopy(value)
    return base


def _test_patterns(verify_policy: Optional[Dict[str, Any]]) -> List[str]:
    patterns = (verify_policy or {}).get("test-change")
    return list(patterns) if patterns else list(DEFAULT_TEST_PATTERNS)


def _matches_test(path: Optional[str], patterns: Sequence[str]) -> bool:
    return bool(path) and bool(match_any(path, patterns))


# ---------- AST / Diff strict append-only detector ----------


def _dump(node: ast.AST) -> str:
    return ast.dump(node, include_attributes=False)


def _is_parametrize_call(decorator: ast.expr) -> bool:
    if not isinstance(decorator, ast.Call):
        return False
    func = decorator.func
    if isinstance(func, ast.Name) and func.id == "parametrize":
        return True
    if isinstance(func, ast.Attribute) and func.attr == "parametrize":
        return True
    return False


def _parametrize_append_only(base_dec: ast.expr, head_dec: ast.expr) -> Tuple[bool, bool]:
    """Return (compatible, added_any) for a single decorator pair."""
    if _dump(base_dec) == _dump(head_dec):
        return True, False
    if not (_is_parametrize_call(base_dec) and _is_parametrize_call(head_dec)):
        return False, False
    assert isinstance(base_dec, ast.Call) and isinstance(head_dec, ast.Call)
    if _dump(base_dec.func) != _dump(head_dec.func):
        return False, False
    if len(base_dec.args) < 2 or len(base_dec.args) != len(head_dec.args):
        return False, False
    if _dump(base_dec.args[0]) != _dump(head_dec.args[0]):
        return False, False
    for idx in range(2, len(base_dec.args)):
        if _dump(base_dec.args[idx]) != _dump(head_dec.args[idx]):
            return False, False
    if [_dump(k) for k in base_dec.keywords] != [_dump(k) for k in head_dec.keywords]:
        return False, False
    base_vals, head_vals = base_dec.args[1], head_dec.args[1]
    if not (isinstance(base_vals, (ast.List, ast.Tuple)) and type(base_vals) is type(head_vals)):
        return False, False
    if len(head_vals.elts) < len(base_vals.elts):
        return False, False
    base_prefix = [_dump(e) for e in base_vals.elts]
    head_prefix = [_dump(e) for e in head_vals.elts[:len(base_vals.elts)]]
    if base_prefix != head_prefix:
        return False, False
    return True, len(head_vals.elts) > len(base_vals.elts)


def _function_append_only(base_fn: ast.AST, head_fn: ast.AST) -> Tuple[bool, bool]:
    """Return (compatible, added_any) for two functions with the same name."""
    if _dump(base_fn) == _dump(head_fn):
        return True, False
    if type(base_fn) is not type(head_fn):
        return False, False
    assert isinstance(base_fn, (ast.FunctionDef, ast.AsyncFunctionDef))
    assert isinstance(head_fn, (ast.FunctionDef, ast.AsyncFunctionDef))
    if not base_fn.name.startswith("test"):
        return False, False
    if (_dump(base_fn.args) != _dump(head_fn.args)
            or [_dump(s) for s in base_fn.body] != [_dump(s) for s in head_fn.body]
            or (base_fn.returns is None) != (head_fn.returns is None)
            or (base_fn.returns is not None and _dump(base_fn.returns) != _dump(head_fn.returns))):
        return False, False
    if len(base_fn.decorator_list) != len(head_fn.decorator_list):
        return False, False
    added_any = False
    for b_dec, h_dec in zip(base_fn.decorator_list, head_fn.decorator_list):
        ok, grew = _parametrize_append_only(b_dec, h_dec)
        if not ok:
            return False, False
        added_any = added_any or grew
    return True, added_any


def _collection_append_only(base_val: ast.expr, head_val: ast.expr) -> Tuple[bool, bool]:
    """Allow strict prefix-preserving append to list/tuple/dict data tables."""
    if _dump(base_val) == _dump(head_val):
        return True, False
    if isinstance(base_val, (ast.List, ast.Tuple)) and type(base_val) is type(head_val):
        if len(head_val.elts) < len(base_val.elts):
            return False, False
        if [_dump(e) for e in base_val.elts] != [_dump(e) for e in head_val.elts[:len(base_val.elts)]]:
            return False, False
        return True, len(head_val.elts) > len(base_val.elts)
    if isinstance(base_val, ast.Dict) and isinstance(head_val, ast.Dict):
        if any(k is None for k in base_val.keys) or any(k is None for k in head_val.keys):
            return False, False
        base_items = {(_dump(k)): _dump(v) for k, v in zip(base_val.keys, base_val.values)}
        head_items = {(_dump(k)): _dump(v) for k, v in zip(head_val.keys, head_val.values)}
        if len(base_items) != len(base_val.keys) or len(head_items) != len(head_val.keys):
            return False, False
        for key, value in base_items.items():
            if head_items.get(key) != value:
                return False, False
        return True, len(head_items) > len(base_items)
    return False, False


def _assign_key(stmt: ast.stmt) -> Optional[Tuple[str, Optional[ast.expr]]]:
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
        return ("assign:" + _dump(stmt.targets[0]), stmt.value)
    if isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
        return ("ann:" + _dump(stmt.target) + ":" + _dump(stmt.annotation), stmt.value)
    return None


def _body_append_only(base_body: Sequence[ast.stmt], head_body: Sequence[ast.stmt],
                      scope_label: str) -> Tuple[bool, bool, str]:
    """Verify every statement in *base_body* is preserved unmodified in *head_body*."""
    head_funcs: Dict[str, List[ast.stmt]] = {}
    head_classes: Dict[str, List[ast.ClassDef]] = {}
    head_assigns: Dict[str, List[ast.expr]] = {}
    head_other_counts: Dict[str, int] = {}

    for stmt in head_body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            head_funcs.setdefault(stmt.name, []).append(stmt)
        elif isinstance(stmt, ast.ClassDef):
            head_classes.setdefault(stmt.name, []).append(stmt)
        else:
            ak = _assign_key(stmt)
            if ak is not None:
                head_assigns.setdefault(ak[0], []).append(ak[1])  # type: ignore[arg-type]
            else:
                key = _dump(stmt)
                head_other_counts[key] = head_other_counts.get(key, 0) + 1

    base_func_names = set()
    base_class_names = set()
    base_assign_keys = set()
    base_other_counts: Dict[str, int] = {}
    added_any = False

    for stmt in base_body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if stmt.name in base_func_names:
                return False, False, "%s has duplicate function %s" % (scope_label, stmt.name)
            base_func_names.add(stmt.name)
            candidates = head_funcs.get(stmt.name) or []
            if len(candidates) != 1:
                return False, False, "%s function %s removed or duplicated" % (scope_label, stmt.name)
            ok, grew = _function_append_only(stmt, candidates[0])
            if not ok:
                return False, False, "%s existing function %s modified" % (scope_label, stmt.name)
            added_any = added_any or grew
        elif isinstance(stmt, ast.ClassDef):
            if stmt.name in base_class_names:
                return False, False, "%s has duplicate class %s" % (scope_label, stmt.name)
            base_class_names.add(stmt.name)
            candidates = head_classes.get(stmt.name) or []
            if len(candidates) != 1:
                return False, False, "%s class %s removed or duplicated" % (scope_label, stmt.name)
            h_cls = candidates[0]
            if ([_dump(b) for b in stmt.bases] != [_dump(b) for b in h_cls.bases]
                    or [_dump(k) for k in stmt.keywords] != [_dump(k) for k in h_cls.keywords]
                    or [_dump(d) for d in stmt.decorator_list] != [_dump(d) for d in h_cls.decorator_list]):
                return False, False, "%s class %s header modified" % (scope_label, stmt.name)
            ok, grew, reason = _body_append_only(stmt.body, h_cls.body, "%s.%s" % (scope_label, stmt.name))
            if not ok:
                return False, False, reason
            added_any = added_any or grew
        else:
            ak = _assign_key(stmt)
            if ak is not None:
                key, base_val = ak
                if key in base_assign_keys:
                    # Fallback to exact count match for re-assigned variables
                    raw_key = _dump(stmt)
                    base_other_counts[raw_key] = base_other_counts.get(raw_key, 0) + 1
                    continue
                base_assign_keys.add(key)
                candidates = head_assigns.get(key) or []
                if len(candidates) != 1:
                    return False, False, "%s assignment %s removed or re-assigned" % (scope_label, key)
                ok, grew = _collection_append_only(base_val, candidates[0])  # type: ignore[arg-type]
                if not ok:
                    return False, False, "%s existing assignment %s modified" % (scope_label, key)
                added_any = added_any or grew
            else:
                raw_key = _dump(stmt)
                base_other_counts[raw_key] = base_other_counts.get(raw_key, 0) + 1

    for raw_key, count in base_other_counts.items():
        if head_other_counts.get(raw_key, 0) < count:
            return False, False, "%s existing statement modified or removed" % scope_label

    if (len(head_funcs) > len(base_func_names)
            or len(head_classes) > len(base_class_names)
            or len(head_assigns) > len(base_assign_keys)
            or sum(head_other_counts.values()) > sum(base_other_counts.values())):
        added_any = True

    return True, added_any, "python-ast append-only"


def is_append_only_change(repo: Path, base: str, head: str, path: str) -> Tuple[bool, str]:
    """Conservatively check whether *path* only appends new test cases without weakening."""
    if path.endswith(".py"):
        base_text = _git_blob(repo, base, path)
        head_text = _git_blob(repo, head, path)
        if base_text is None or head_text is None:
            return False, "cannot read git blobs for Python AST comparison"
        try:
            base_tree = ast.parse(base_text, filename=path)
            head_tree = ast.parse(head_text, filename=path)
        except SyntaxError as exc:
            return False, "cannot parse Python AST: %s" % exc
        ok, added_any, reason = _body_append_only(base_tree.body, head_tree.body, path)
        if not ok:
            return False, reason
        if not added_any:
            return False, "no new test additions detected"
        return True, reason

    diff = _git(repo, "diff", "-U0", base, head, "--", path, check=False)
    if diff.returncode != 0:
        return False, "git diff failed for %s" % path
    added_lines: List[str] = []
    for line in diff.stdout.splitlines():
        if line.startswith(("--- ", "+++ ", "@@ ", "diff ", "index ")):
            continue
        if line.startswith("-"):
            return False, "non-python diff removes or modifies existing lines"
        if line.startswith("+"):
            added_lines.append(line[1:])
    if not added_lines:
        return False, "non-python diff has no additions"
    if any(_SKIP_LINE_RE.search(line) for line in added_lines):
        return False, "non-python diff introduces skip/ignore marker"
    return True, "non-python pure-addition diff"


# ---------- Ticket semantic test-change classification ----------


def _matches_forbidden_name(path: str, patterns: Sequence[str]) -> Optional[str]:
    name = Path(path).name
    for pattern in patterns:
        if re.search(pattern, name, re.I):
            return pattern
    return None


def classify_test_changes(
    repo: Path,
    base: str,
    head: str,
    files: Sequence[Dict[str, Any]],
    verify_policy: Dict[str, Any],
    spec_entries: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Classify test file changes into semantic tiers and emit ticket-gate findings."""
    gov = governance_policy(verify_policy)
    patterns = _test_patterns(verify_policy)
    transient_dir = _normalize_prefix(gov.get("transient-dir"))
    forbid_globs = list(gov.get("forbid-added-globs") or [])
    forbid_names = list(gov.get("forbid-added-name-patterns") or [])
    max_new = int(gov.get("max-new-test-files-per-ticket", 1))
    allow_append = bool(gov.get("allow-append-without-review", True))
    allow_declared = bool(gov.get("allow-declared-retire", True))
    spec_by_path = {entry["path"]: entry for entry in (spec_entries or [])}

    changed = [
        f for f in files
        if _matches_test(f.get("path"), patterns) or _matches_test(f.get("old_path"), patterns)
    ]
    added: List[str] = []
    appended: List[str] = []
    review_queue: List[str] = []
    disposition: List[Dict[str, Any]] = []
    items: List[Dict[str, str]] = []
    metrics = {
        "new_persistent": 0,
        "new_transient": 0,
        "appended": 0,
        "modified_declared": 0,
        "modified_undeclared": 0,
        "deleted_declared": 0,
        "deleted_unauthorized": 0,
        "renamed": 0,
    }

    for entry in changed:
        status = str(entry.get("status") or "")
        path = str(entry.get("path") or "")
        old_path = entry.get("old_path")

        if status == "A":
            spec_item = spec_by_path.get(path)
            is_temp = is_transient_path(path, transient_dir) or (
                spec_item is not None and spec_item.get("action") == "临时"
            )
            added.append(path)
            if is_temp:
                metrics["new_transient"] += 1
                if spec_item and spec_item.get("action") == "临时" and transient_dir and not is_transient_path(path, transient_dir):
                    items.append({
                        "check": "test-hygiene",
                        "level": "FAIL",
                        "msg": "[临时] test %s must reside under transient-dir %s" % (path, transient_dir),
                    })
                disposition.append({
                    "path": path, "old_path": None, "status": status, "category": "transient-add",
                    "spec_action": spec_item.get("action") if spec_item else None,
                    "spec_note": spec_item.get("note") if spec_item else None,
                })
                continue

            metrics["new_persistent"] += 1
            hit_glob = match_any(path, forbid_globs) if forbid_globs else None
            if hit_glob:
                items.append({
                    "check": "test-hygiene",
                    "level": "FAIL",
                    "msg": "new persistent test %s hits forbidden added glob %s (flat root frozen)" % (path, hit_glob),
                })
            hit_name = _matches_forbidden_name(path, forbid_names)
            if hit_name:
                items.append({
                    "check": "test-hygiene",
                    "level": "FAIL",
                    "msg": "new persistent test %s hits forbidden ticket/stage/tombstone name pattern %r" % (path, hit_name),
                })
            disposition.append({
                "path": path, "old_path": None, "status": status, "category": "new-persistent",
                "spec_action": spec_item.get("action") if spec_item else None,
                "spec_note": spec_item.get("note") if spec_item else None,
            })
            continue

        if status == "D":
            del_path = str(old_path or path)
            spec_item = spec_by_path.get(del_path)
            if allow_declared and spec_item and spec_item.get("action") in ("删除", "临时"):
                metrics["deleted_declared"] += 1
                disposition.append({
                    "path": del_path, "old_path": del_path, "status": status, "category": "declared-retire",
                    "spec_action": spec_item["action"], "spec_note": spec_item["note"],
                })
                items.append({
                    "check": "test-change",
                    "level": "INFO",
                    "msg": "declared [%s] test deletion queued for feature review coverage check: %s" % (
                        spec_item["action"], del_path),
                })
            else:
                metrics["deleted_unauthorized"] += 1
                disposition.append({
                    "path": del_path, "old_path": del_path, "status": status, "category": "unauthorized-delete",
                    "spec_action": spec_item.get("action") if spec_item else None,
                    "spec_note": spec_item.get("note") if spec_item else None,
                })
                items.append({
                    "check": "test-change",
                    "level": "FAIL",
                    "msg": "existing test deletion is denied unless declared [删除]/[临时] in frozen tech-spec §3.1: %s" % del_path,
                })
            continue

        if status.startswith("R"):
            metrics["renamed"] += 1
            old_spec = spec_by_path.get(str(old_path or ""))
            new_spec = spec_by_path.get(path)
            hit_glob = match_any(path, forbid_globs) if (forbid_globs and not is_transient_path(path, transient_dir)) else None
            if hit_glob:
                items.append({
                    "check": "test-hygiene",
                    "level": "FAIL",
                    "msg": "renamed test %s hits forbidden added glob %s" % (path, hit_glob),
                })
            hit_name = _matches_forbidden_name(path, forbid_names) if not is_transient_path(path, transient_dir) else None
            if hit_name:
                items.append({
                    "check": "test-hygiene",
                    "level": "FAIL",
                    "msg": "renamed test %s hits forbidden name pattern %r" % (path, hit_name),
                })
            declared_move = bool(
                allow_declared and old_spec and old_spec.get("action") in ("删除", "临时")
                and new_spec and new_spec.get("action") in ("新增", "修改")
            )
            category = "declared-consolidate" if declared_move else "contract-evolve"
            disposition.append({
                "path": path, "old_path": old_path, "status": status, "category": category,
                "spec_action": new_spec.get("action") if new_spec else None,
                "spec_note": new_spec.get("note") if new_spec else None,
            })
            if not declared_move:
                review_queue.append(path)
            continue

        # Modified ("M" or similar)
        spec_item = spec_by_path.get(path)
        is_append, reason = is_append_only_change(repo, base, head, path)
        if is_append and allow_append:
            metrics["appended"] += 1
            appended.append(path)
            disposition.append({
                "path": path, "old_path": None, "status": status, "category": "append-only",
                "reason": reason,
                "spec_action": spec_item.get("action") if spec_item else None,
                "spec_note": spec_item.get("note") if spec_item else None,
            })
        elif spec_item and spec_item.get("action") == "修改":
            metrics["modified_declared"] += 1
            disposition.append({
                "path": path, "old_path": None, "status": status, "category": "declared-consolidate",
                "reason": reason,
                "spec_action": spec_item["action"], "spec_note": spec_item["note"],
            })
            review_queue.append(path)
        else:
            metrics["modified_undeclared"] += 1
            disposition.append({
                "path": path, "old_path": None, "status": status, "category": "contract-evolve",
                "reason": reason,
                "spec_action": spec_item.get("action") if spec_item else None,
                "spec_note": spec_item.get("note") if spec_item else None,
            })
            review_queue.append(path)

    if metrics["new_persistent"] > max_new:
        items.append({
            "check": "test-budget",
            "level": "WARN",
            "msg": "new persistent test files %d > max %d (prefer extending existing domain test files)" % (
                metrics["new_persistent"], max_new),
        })

    return {
        "changed": changed,
        "added": sorted(added),
        "appended": sorted(appended),
        "review_queue": sorted(review_queue),
        "disposition": disposition,
        "items": items,
        "metrics": metrics,
    }


# ---------- Gate-2 plan-phase test check ----------


def _reaches(start: str, target: str, dependencies: Dict[str, List[str]],
             active_ids: set, seen: Optional[set] = None) -> bool:
    if start == target:
        return True
    seen = set() if seen is None else seen
    if start in seen or start not in active_ids:
        return False
    seen.add(start)
    return any(_reaches(dep, target, dependencies, active_ids, seen) for dep in dependencies.get(start, []))


def check_plan_tests(
    spec_entries: Sequence[Dict[str, Any]],
    active_scopes: Dict[str, List[str]],
    dependencies: Dict[str, List[str]],
    verify_policy: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Validate [临时] consolidation closure and summarize planned test asset delta."""
    gov = governance_policy(verify_policy)
    patterns = _test_patterns(verify_policy)
    transient_dir = _normalize_prefix(gov.get("transient-dir"))
    forbid_globs = list(gov.get("forbid-added-globs") or [])
    forbid_names = list(gov.get("forbid-added-name-patterns") or [])
    enforce_governance = gov.get("mode") == "semantic-tiered"

    errors: List[str] = []
    warnings: List[str] = []
    new_persistent: List[str] = []
    modified: List[str] = []
    deleted: List[str] = []
    transient: List[str] = []
    active_ids = set(active_scopes.keys())

    for entry in spec_entries:
        path = entry["path"]
        action = entry["action"]
        is_test = _matches_test(path, patterns) or action == "临时" or is_transient_path(path, transient_dir)
        if not is_test:
            continue
        if action == "临时":
            transient.append(path)
            if transient_dir and not is_transient_path(path, transient_dir):
                errors.append("[临时] path %s must be placed under transient-dir %s" % (path, transient_dir))
            owners = sorted(ident for ident, scope in active_scopes.items() if match_any(path, scope))
            if len(owners) < 2:
                errors.append(
                    "[临时] path %s requires both a creator ticket and a downstream consolidation/cleanup ticket "
                    "in declared-scope (currently covered by: %s)" % (path, ", ".join(owners) or "none")
                )
            else:
                consolidators = [
                    candidate for candidate in owners
                    if all(_reaches(candidate, other, dependencies, active_ids) for other in owners if other != candidate)
                ]
                if not consolidators:
                    errors.append(
                        "[临时] path %s lacks a single downstream consolidation ticket blocked-by all creators (%s)"
                        % (path, ", ".join(owners))
                    )
        elif action == "新增":
            if is_transient_path(path, transient_dir):
                errors.append("path %s under transient-dir must use [临时], not [新增]" % path)
            else:
                new_persistent.append(path)
                if enforce_governance:
                    hit_glob = match_any(path, forbid_globs) if forbid_globs else None
                    if hit_glob:
                        errors.append("planned new test %s hits forbidden added glob %s" % (path, hit_glob))
                    hit_name = _matches_forbidden_name(path, forbid_names)
                    if hit_name:
                        errors.append("planned new test %s hits forbidden name pattern %r" % (path, hit_name))
        elif action == "修改":
            modified.append(path)
        elif action == "删除":
            deleted.append(path)

    max_new = int(gov.get("max-new-test-files-per-ticket", 1))
    if enforce_governance and len(active_scopes) > 0:
        for ident, scope in sorted(active_scopes.items()):
            ticket_new = [p for p in new_persistent if match_any(p, scope)]
            if len(ticket_new) > max_new:
                warnings.append("%s plans %d new persistent test files (> %d): %s" % (
                    ident, len(ticket_new), max_new, ", ".join(ticket_new)))

    return {
        "errors": errors,
        "warnings": warnings,
        "summary": {
            "new_persistent": new_persistent,
            "modified": modified,
            "deleted": deleted,
            "transient": transient,
            "net_delta": len(new_persistent) - len(deleted),
        },
    }


# ---------- Quarantine immutable clock & validity ----------


def _parse_iso_date(value: Any) -> Optional[_dt.date]:
    if not isinstance(value, str):
        return None
    try:
        return _dt.date.fromisoformat(value.strip())
    except ValueError:
        return None


_BLOCK_HEADER_RE = re.compile(r"^([|>])(?:([+-])([1-9])?|([1-9])([+-])?)?$")


def _fold_block_lines(block_lines: List[str], style: str) -> str:
    if style == "|":
        return "\n".join(block_lines)
    # YAML folded scalar (>): fold single newlines between normal non-blank lines into spaces,
    # keeping blank lines (paragraph breaks) and more-indented lines intact.
    pieces: List[str] = []
    prev_kind: Optional[str] = None  # "normal" | "indented"
    blank_run = 0
    for line in block_lines:
        if line == "":
            blank_run += 1
            continue
        kind = "indented" if line.startswith((" ", "\t")) else "normal"
        if prev_kind is not None:
            if blank_run > 0:
                if prev_kind == "indented" or kind == "indented":
                    pieces.append("\n" * (blank_run + 1))
                else:
                    pieces.append("\n" * blank_run)
            elif prev_kind == "normal" and kind == "normal":
                pieces.append(" ")
            else:
                pieces.append("\n")
        elif blank_run > 0:
            pieces.append("\n" * blank_run)
        blank_run = 0
        pieces.append(line)
        prev_kind = kind
    return "".join(pieces)


def _normalize_quarantine_yaml(text: str) -> str:
    """Convert YAML block scalars (|, |-, |+, >, >-, >+) into JSON double-quoted strings."""
    lines = text.splitlines()
    out: List[str] = []
    i = 0
    seen_content = False
    while i < len(lines):
        raw = lines[i]
        stripped = raw.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            out.append(raw)
            i += 1
            continue
        if not seen_content and stripped.strip() == "---":
            i += 1
            continue
        if stripped.strip() == "...":
            break
        seen_content = True
        indent = len(raw) - len(stripped)
        prefix = None
        rhs = None
        parent_indent = indent
        if stripped.startswith("- "):
            rest = stripped[2:]
            colon = agents_config._mapping_colon(rest)
            if colon >= 0:
                rhs = agents_config._strip_comment(rest[colon + 1:]).strip()
                prefix = raw[:indent + 2 + colon + 1] + " "
                parent_indent = indent + 2
            else:
                rhs = agents_config._strip_comment(rest).strip()
                prefix = raw[:indent + 2]
                parent_indent = indent
        else:
            colon = agents_config._mapping_colon(stripped)
            if colon >= 0:
                rhs = agents_config._strip_comment(stripped[colon + 1:]).strip()
                prefix = raw[:indent + colon + 1] + " "
                parent_indent = indent
        match = _BLOCK_HEADER_RE.fullmatch(rhs) if rhs else None
        if not match or prefix is None:
            out.append(raw)
            i += 1
            continue
        style = match.group(1)
        chomp = match.group(2) or match.group(5) or ""
        explicit_digit = match.group(3) or match.group(4)
        j = i + 1
        collected: List[str] = []
        while j < len(lines):
            nxt = lines[j]
            if not nxt.strip():
                collected.append("")
                j += 1
                continue
            nxt_indent = len(nxt) - len(nxt.lstrip(" "))
            if nxt_indent > parent_indent:
                collected.append(nxt)
                j += 1
            else:
                break
        trailing_blanks = 0
        while collected and collected[-1] == "":
            collected.pop()
            trailing_blanks += 1
        if explicit_digit:
            content_indent = parent_indent + int(explicit_digit)
        else:
            indents = [len(x) - len(x.lstrip(" ")) for x in collected if x]
            content_indent = min(indents) if indents else parent_indent
        dedented = [
            ("" if not x else x[min(content_indent, len(x) - len(x.lstrip(" "))):])
            for x in collected
        ]
        body = _fold_block_lines(dedented, style)
        if chomp == "-":
            value = body
        elif chomp == "+":
            value = (body + "\n" * (1 + trailing_blanks)) if body else ("\n" * trailing_blanks)
        else:
            value = (body + "\n") if body else ""
        out.append(prefix + json.dumps(value, ensure_ascii=False))
        i = j
    return "\n".join(out)


def parse_quarantine_entries(text: str) -> List[Dict[str, Any]]:
    """Parse failures list from a quarantine YAML document (including block scalars)."""
    data = agents_config.parse_yaml_subset(_normalize_quarantine_yaml(text))
    if not isinstance(data, dict):
        raise ValueError("quarantine file root must be a mapping")
    entries = data.get("failures")
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise ValueError("quarantine failures must be a list")
    result: List[Dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError("each quarantine entry must be a mapping")
        result.append(item)
    return result


def _entry_date(entry: Dict[str, Any]) -> Tuple[Optional[_dt.date], str]:
    raw_reg = entry.get("registered-at", entry.get("registered_at"))
    if raw_reg is not None:
        return _parse_iso_date(str(raw_reg)), "registered-at"
    raw_first = entry.get("first-seen", entry.get("first_seen"))
    if raw_first is not None:
        return _parse_iso_date(str(raw_first)), "first-seen"
    return None, "missing"


def check_quarantine_diff(
    repo: Path,
    base: str,
    head: str,
    quarantine_path: str,
    max_age_days: int = 14,
    today: Optional[_dt.date] = None,
) -> List[Dict[str, str]]:
    """Reject quarantine clock tampering (moving registered-at forward or delete-reinsert)."""
    today = today or _dt.date.today()
    items: List[Dict[str, str]] = []
    head_text = _git_blob(repo, head, quarantine_path)
    if head_text is None:
        return items
    try:
        head_entries = parse_quarantine_entries(head_text)
    except (ValueError, agents_config.ConfigError) as exc:
        return [{"check": "quarantine-clock", "level": "FAIL",
                 "msg": "cannot parse %s at HEAD: %s" % (quarantine_path, exc)}]
    base_text = _git_blob(repo, base, quarantine_path)
    base_entries: List[Dict[str, Any]] = []
    if base_text is not None:
        try:
            base_entries = parse_quarantine_entries(base_text)
        except (ValueError, agents_config.ConfigError):
            base_entries = []

    base_by_name = {str(e.get("name") or ""): e for e in base_entries if e.get("name")}
    head_names = {str(e.get("name") or "") for e in head_entries if e.get("name")}
    removed_overdue_sigs: Dict[str, Tuple[str, _dt.date]] = {}
    for b_name, b_entry in base_by_name.items():
        if b_name not in head_names:
            b_date, _ = _entry_date(b_entry)
            sig = str(b_entry.get("signature") or "").strip()
            if b_date and sig and (today - b_date).days > max_age_days:
                removed_overdue_sigs[sig] = (b_name, b_date)

    for entry in head_entries:
        name = str(entry.get("name") or "").strip()
        if not name:
            items.append({"check": "quarantine-clock", "level": "FAIL",
                          "msg": "quarantine entry lacks name in %s" % quarantine_path})
            continue
        for req in ("owner", "destination", "signature"):
            if not str(entry.get(req) or "").strip():
                items.append({"check": "quarantine-clock", "level": "FAIL",
                              "msg": "quarantine entry %s lacks required field %s" % (name, req)})
        h_date, field_used = _entry_date(entry)
        if h_date is None:
            items.append({"check": "quarantine-clock", "level": "FAIL",
                          "msg": "quarantine entry %s lacks valid YYYY-MM-DD registered-at" % name})
            continue
        if h_date > today:
            items.append({"check": "quarantine-clock", "level": "FAIL",
                          "msg": "quarantine entry %s has future %s=%s" % (name, field_used, h_date.isoformat())})
        if name in base_by_name:
            b_date, _ = _entry_date(base_by_name[name])
            if b_date is not None and h_date > b_date:
                items.append({
                    "check": "quarantine-clock",
                    "level": "FAIL",
                    "msg": "quarantine clock tamper: %s %s moved forward from %s to %s" % (
                        name, field_used, b_date.isoformat(), h_date.isoformat()),
                })
        else:
            if field_used != "registered-at":
                items.append({
                    "check": "quarantine-clock",
                    "level": "FAIL",
                    "msg": "new quarantine entry %s must use immutable registered-at (not only first-seen)" % name,
                })
            sig = str(entry.get("signature") or "").strip()
            if sig in removed_overdue_sigs:
                old_name, old_date = removed_overdue_sigs[sig]
                if h_date > old_date:
                    items.append({
                        "check": "quarantine-clock",
                        "level": "FAIL",
                        "msg": "quarantine clock reset evasion: %s re-inserts overdue signature from %s (%s -> %s)" % (
                            name, old_name, old_date.isoformat(), h_date.isoformat()),
                    })
    return items


def _candidate_test_token(name: str) -> Optional[str]:
    token = name.strip().split()[0] if name.strip() else ""
    if "::" in token:
        token = token.split("::", 1)[0]
    if token.endswith(_TEST_FILE_SUFFIXES):
        return token
    return None


def check_quarantine_file(
    repo: Path,
    head: str,
    quarantine_path: str,
    max_age_days: int = 14,
    today: Optional[_dt.date] = None,
) -> List[Dict[str, str]]:
    """Validate quarantine TTL (by immutable registered-at), dangling paths, and closed destination tickets."""
    today = today or _dt.date.today()
    text = _git_blob(repo, head, quarantine_path)
    if text is None:
        return []
    try:
        entries = parse_quarantine_entries(text)
    except (ValueError, agents_config.ConfigError) as exc:
        return [{"check": "quarantine", "level": "FAIL",
                 "msg": "cannot parse %s at %s: %s" % (quarantine_path, head[:8], exc)}]

    items: List[Dict[str, str]] = []
    for entry in entries:
        name = str(entry.get("name") or "").strip()
        if not name:
            items.append({"check": "quarantine", "level": "FAIL",
                          "msg": "quarantine entry lacks name in %s" % quarantine_path})
            continue
        eff_date, field_used = _entry_date(entry)
        if eff_date is None:
            items.append({"check": "quarantine", "level": "FAIL",
                          "msg": "quarantine entry %s lacks valid registered-at/first-seen date" % name})
        else:
            if field_used != "registered-at":
                items.append({
                    "check": "quarantine",
                    "level": "WARN",
                    "msg": "quarantine entry %s uses legacy first-seen=%s; migrate to immutable registered-at" % (
                        name, eff_date.isoformat()),
                })
            age = (today - eff_date).days
            if age > max_age_days:
                items.append({
                    "check": "quarantine",
                    "level": "FAIL",
                    "msg": "quarantine entry %s overdue (%d days > %d, %s=%s)" % (
                        name, age, max_age_days, field_used, eff_date.isoformat()),
                })

        token = _candidate_test_token(name)
        if token is not None:
            exists = _git_path_exists(repo, head, token) or _git_path_exists(repo, head, "tests/" + token)
            if not exists:
                items.append({
                    "check": "quarantine",
                    "level": "FAIL",
                    "msg": "quarantine entry %s points to non-existent test file at %s" % (name, head[:8]),
                })

        dest = str(entry.get("destination") or "")
        for match in _LOCAL_MD_PATH_RE.finditer(dest):
            rel = match.group(1)
            local_file = repo / rel
            if local_file.is_file():
                try:
                    fm = agents_config.read_frontmatter(local_file)
                    status = str(fm.get("status") or "").strip().lower()
                    if status in ("done", "cancelled"):
                        items.append({
                            "check": "quarantine",
                            "level": "FAIL",
                            "msg": "quarantine entry %s destination %s is already %s" % (name, rel, status),
                        })
                except (agents_config.ConfigError, OSError, UnicodeError):
                    pass
    return items


# ---------- Feature candidate hygiene gate ----------


def _diff_entries(repo: Path, base: str, head: str) -> List[Dict[str, Any]]:
    status_tokens = _git(repo, "diff", "--name-status", "-z", "-M", base, head, "--").stdout.split("\0")
    statuses: Dict[Tuple[Optional[str], str], Dict[str, Any]] = {}
    index = 0
    while index < len(status_tokens):
        status = status_tokens[index]
        if not status:
            break
        if status.startswith("R"):
            old, new = status_tokens[index + 1], status_tokens[index + 2]
            statuses[(old, new)] = {"status": status, "old_path": old, "path": new}
            index += 3
        else:
            path = status_tokens[index + 1]
            statuses[(None, path)] = {"status": status, "old_path": None, "path": path}
            index += 2
    num_tokens = _git(repo, "diff", "--numstat", "-z", "-M", base, head, "--").stdout.split("\0")
    files: List[Dict[str, Any]] = []
    index = 0
    while index < len(num_tokens):
        if not num_tokens[index]:
            break
        added, deleted, path = num_tokens[index].split("\t", 2)
        if path == "":
            old, new = num_tokens[index + 1], num_tokens[index + 2]
            key = (old, new)
            index += 3
        else:
            key = (None, path)
            index += 1
        meta = statuses.get(key)
        if meta is None:
            matches = [v for (old, new), v in statuses.items() if new == path and old is None]
            meta = matches[0] if matches else {"status": "M", "old_path": None, "path": path}
        files.append({
            "status": meta["status"], "old_path": meta["old_path"], "path": meta["path"],
            "added": 0 if added == "-" else int(added),
            "deleted": 0 if deleted == "-" else int(deleted),
        })
    return sorted(files, key=lambda item: (item["path"], item["old_path"] or ""))


def check_candidate_hygiene(
    repo: Path,
    review_base: str,
    candidate: str,
    spec_entries: Optional[Sequence[Dict[str, Any]]],
    verify_policy: Dict[str, Any],
    today: Optional[_dt.date] = None,
) -> Dict[str, Any]:
    """Run deterministic feature-candidate test hygiene checks for freeze / check."""
    gov = governance_policy(verify_policy)
    patterns = _test_patterns(verify_policy)
    transient_dir = _normalize_prefix(gov.get("transient-dir"))
    quarantine_file = gov.get("quarantine-file")
    max_age_days = int((verify_policy or {}).get("quarantine-max-age-days", 14))
    enforce = gov.get("mode") == "semantic-tiered"

    files = _diff_entries(repo, review_base, candidate)
    test_files = [
        f for f in files
        if _matches_test(f.get("path"), patterns) or _matches_test(f.get("old_path"), patterns)
        or is_transient_path(str(f.get("path") or ""), transient_dir)
    ]

    added = [f["path"] for f in test_files if f["status"] == "A"]
    modified = [f["path"] for f in test_files if f["status"] == "M"]
    deleted = [str(f.get("old_path") or f["path"]) for f in test_files if f["status"] == "D"]
    renamed = [{"from": f["old_path"], "to": f["path"]} for f in test_files if f["status"].startswith("R")]
    net_loc = sum(int(f["added"]) - int(f["deleted"]) for f in test_files)

    items: List[Dict[str, str]] = []

    # 1. All [临时] entries in spec §3.1 must be absent at candidate HEAD (always enforced!)
    for entry in (spec_entries or []):
        path = entry["path"]
        if entry["action"] == "临时" and _git_path_exists(repo, candidate, path):
            items.append({
                "check": "test-hygiene",
                "level": "FAIL",
                "msg": "uncleaned [临时] test still exists at candidate %s: %s" % (candidate[:8], path),
            })
        elif (enforce and entry["action"] == "删除" and _matches_test(path, patterns)
              and _git_path_exists(repo, candidate, path)):
            items.append({
                "check": "test-hygiene",
                "level": "FAIL",
                "msg": "declared [删除] test still exists at candidate %s: %s" % (candidate[:8], path),
            })

    # 2. No newly added file under transient_dir may remain at candidate HEAD
    if transient_dir:
        for path in added:
            if is_transient_path(path, transient_dir) and _git_path_exists(repo, candidate, path):
                items.append({
                    "check": "test-hygiene",
                    "level": "FAIL",
                    "msg": "transient test leaked into candidate %s under %s: %s" % (
                        candidate[:8], transient_dir, path),
                })

    # 3. Quarantine TTL & validity check (when quarantine-file is configured)
    if quarantine_file:
        items.extend(check_quarantine_file(repo, candidate, quarantine_file, max_age_days, today=today))
        if any(f["path"] == quarantine_file or f.get("old_path") == quarantine_file for f in files):
            items.extend(check_quarantine_diff(repo, review_base, candidate, quarantine_file,
                                               max_age_days, today=today))

    # 4. Aggregate disposition across candidate diff
    classified = classify_test_changes(repo, review_base, candidate, files, verify_policy, spec_entries)
    if enforce:
        for item in classified["items"]:
            if item["level"] in ("FAIL", "WARN") and item["check"] == "test-hygiene":
                items.append(item)

    return {
        "items": items,
        "test_delta": {
            "added": added,
            "modified": modified,
            "deleted": deleted,
            "renamed": renamed,
            "net_files": len(added) - len(deleted),
            "net_loc": net_loc,
        },
        "test_disposition": classified["disposition"],
    }


# ---------- Optional Python AST static hygiene checks (fast CLI) ----------


def check_python_test_ast(path: str, text: str) -> List[Dict[str, str]]:
    """Detect silent zero-collection TestCase files and fragile doc-prose assertions."""
    findings: List[Dict[str, str]] = []
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as exc:
        return [{"check": "test-hygiene-ast", "level": "FAIL", "msg": "%s syntax error: %s" % (path, exc)}]

    has_testcase = False
    has_pytest_fn = False
    has_main_guard = False
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                if (isinstance(base, ast.Name) and base.id == "TestCase") or (
                        isinstance(base, ast.Attribute) and base.attr == "TestCase"):
                    has_testcase = True
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            has_pytest_fn = True
        elif isinstance(node, ast.If):
            test_dump = _dump(node.test)
            if "'__main__'" in test_dump and "__name__" in test_dump:
                has_main_guard = True

    stem = Path(path).name
    pytest_named = stem.startswith("test_") or stem.endswith("_test.py")
    if has_testcase and not has_main_guard and not pytest_named:
        findings.append({
            "check": "test-hygiene-ast",
            "level": "FAIL",
            "msg": "%s defines unittest.TestCase without __main__ guard or test_*.py pytest name (silent zero-collection risk)" % path,
        })
    if has_pytest_fn and not has_main_guard and not pytest_named:
        findings.append({
            "check": "test-hygiene-ast",
            "level": "WARN",
            "msg": "%s defines test_* functions without test_*.py name or __main__ entry" % path,
        })
    if _DOC_ASSERT_RE.search(text) and ("read_text" in text or "open(" in text):
        findings.append({
            "check": "test-hygiene-ast",
            "level": "WARN",
            "msg": "%s appears to read Markdown docs directly; prefer structural lint over prose assertions" % path,
        })
    return findings


# ---------- Standalone CLI ----------


def _load_verify_policy(repo: Path, config_rel: Optional[str]) -> Dict[str, Any]:
    candidate = Path(config_rel) if config_rel else (repo / "dev" / "agents-config.md")
    if not candidate.is_absolute():
        candidate = repo / candidate
    if not candidate.is_file():
        return {"test-change": list(DEFAULT_TEST_PATTERNS), "quarantine-max-age-days": 14,
                "test-governance": dict(agents_config._TEST_GOVERNANCE_DEFAULTS, mode="semantic-tiered")}
    config = agents_config.load(candidate)
    return dict(config.get("verify-policy") or {})


def cli_check(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    repo = Path(_git(Path(args.repo).resolve(), "rev-parse", "--show-toplevel").stdout.strip()).resolve()
    policy = _load_verify_policy(repo, args.config)
    gov = governance_policy(policy)
    patterns = _test_patterns(policy)
    transient_dir = _normalize_prefix(gov.get("transient-dir"))
    forbid_globs = list(gov.get("forbid-added-globs") or [])
    forbid_names = list(gov.get("forbid-added-name-patterns") or [])
    quarantine_file = gov.get("quarantine-file")
    max_age_days = int(policy.get("quarantine-max-age-days", 14))
    head = args.head or "HEAD"

    items: List[Dict[str, str]] = []
    added_paths: List[str] = []
    if args.base:
        files = _diff_entries(repo, args.base, head)
        for f in files:
            if f["status"] == "A" and _matches_test(f["path"], patterns):
                added_paths.append(f["path"])
        if quarantine_file and any(f["path"] == quarantine_file or f.get("old_path") == quarantine_file for f in files):
            items.extend(check_quarantine_diff(repo, args.base, head, quarantine_file, max_age_days))

    for path in added_paths:
        if is_transient_path(path, transient_dir):
            continue
        hit_glob = match_any(path, forbid_globs) if forbid_globs else None
        if hit_glob:
            items.append({"check": "test-hygiene", "level": "FAIL",
                          "msg": "new test %s hits forbidden glob %s" % (path, hit_glob)})
        hit_name = _matches_forbidden_name(path, forbid_names)
        if hit_name:
            items.append({"check": "test-hygiene", "level": "FAIL",
                          "msg": "new test %s hits forbidden name pattern %r" % (path, hit_name)})
        if args.python_ast and path.endswith(".py"):
            blob = _git_blob(repo, head, path)
            if blob is not None:
                items.extend(check_python_test_ast(path, blob))

    if quarantine_file:
        items.extend(check_quarantine_file(repo, head, quarantine_file, max_age_days))

    failed = any(item["level"] == "FAIL" for item in items)
    payload = {
        "ok": not failed,
        "repo": str(repo),
        "base": args.base,
        "head": head,
        "checked_added_tests": added_paths,
        "items": items,
    }
    return (1 if failed else 0), payload


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    chk = sub.add_parser("check", help="Run fast static test-hygiene and quarantine checks")
    chk.add_argument("--repo", required=True)
    chk.add_argument("--base", help="Base git revision for incremental added-test checks")
    chk.add_argument("--head", default="HEAD")
    chk.add_argument("--config", help="Optional path to agents-config.md")
    chk.add_argument("--python-ast", action="store_true",
                     help="Enable Python AST checks (zero-collection TestCase, doc-prose assertions)")
    chk.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    try:
        code, payload = cli_check(args)
    except (ValueError, agents_config.ConfigError, OSError) as exc:
        print("test-hygiene: error: %s" % exc, file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print("test-hygiene check -> %s (%d item(s))" % ("PASS" if payload["ok"] else "FAIL", len(payload["items"])))
        for item in payload["items"]:
            print("  [%s] %s: %s" % (item["level"], item["check"], item["msg"]))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
