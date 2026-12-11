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
    r"(?:\b(?:xit|xdescribe|xtest|it\.skip|test\.skip|describe\.skip|"
    r"it\.only|test\.only|describe\.only|context\.only|suite\.only|"
    r"t\.Skip|t\.SkipNow|t\.Skipf)\b|\b(?:fit|fdescribe)\s*\(|@Disabled|@Ignore|#\[ignore\])"
)
_BLOCK_COMMENT_RE = re.compile(r"/\*|\*/|\"\"\"|'''")
_DEPTH0_EXIT_RE = re.compile(r"^\s*(?:return|exit)\b")
_DANGLING_CONTROL_RE = re.compile(
    r"(?:^\s*(?:if|else\s+if|elif|while|for|switch|catch)\s*\(.*\)\s*$|"
    r"^\s*(?:else|try|finally|do|then)\s*$|"
    r"(?:&&|\|\||\\)\s*$|"
    r"\b(?:then|do)\s*$)"
)
_FORBIDDEN_HOOK_NAMES = {
    "setUp", "tearDown", "setUpClass", "tearDownClass", "setUpModule", "tearDownModule",
    "setup_method", "teardown_method", "setup_class", "teardown_class",
    "setup_module", "teardown_module", "setup_function", "teardown_function",
    "setUpTestData", "load_tests", "run", "debug", "skipTest", "subTest",
    "addCleanup", "addClassCleanup", "doCleanups", "doClassCleanups",
    "shortDescription", "id", "countTestCases", "defaultTestResult",
}
_FORBIDDEN_ASSIGN_NAMES = {"pytestmark", "__all__", "__test__"}
_FORBIDDEN_NEW_CLASS_DUNDERS = {
    "__init_subclass__", "__prepare__", "__set_name__", "__class_getitem__",
}
_BUILTIN_SAFE_DECORATORS = {"staticmethod", "classmethod", "property"}
_SAFE_DECORATOR_EXACT = {
    "staticmethod", "classmethod", "property",
    "abc.abstractmethod",
    "pytest.fixture",
    "unittest.expectedFailure",
    "unittest.mock.patch", "unittest.mock.patch.object",
    "unittest.mock.patch.dict", "unittest.mock.patch.multiple",
    "mock.patch", "mock.patch.object", "mock.patch.dict", "mock.patch.multiple",
    "dataclasses.dataclass",
    "contextlib.contextmanager",
    "functools.wraps",
    "typing.overload",
}
_SAFE_DECORATOR_PREFIXES = ("pytest.mark.",)
_SAFE_PARAM_CALLS = {"pytest.param"}
_SHELL_HEREDOC_RE = re.compile(r"(?<!<)<<(?!<)-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")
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


def _git_tree_paths(repo: Path, rev: str) -> Optional[set]:
    """Return the set of all file paths in *rev* via a single ls-tree call (None on error)."""
    result = subprocess.run(
        ["git", "-c", "core.quotepath=off", "-C", str(repo), "ls-tree", "-r", "--name-only", "-z", rev],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return {raw.decode("utf-8", "replace") for raw in result.stdout.split(b"\0") if raw}


_CAT_FILE_HEADER_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})? (blob|tree|commit|tag) ([0-9]+)\Z")


def _git_read_blobs(repo: Path, specs: Sequence[Tuple[str, str]]) -> Dict[Tuple[str, str], Optional[str]]:
    """Batch-read multiple (rev, path) blobs in a single `git cat-file --batch` call."""
    unique = list(dict.fromkeys(specs))
    if not unique:
        return {}
    out: Dict[Tuple[str, str], Optional[str]] = {spec: None for spec in unique}
    batch_specs: List[Tuple[str, str]] = []
    for rev, path in unique:
        if "\n" in rev or "\r" in rev or "\n" in path or "\r" in path:
            out[(rev, path)] = _git_blob(repo, rev, path)
        else:
            batch_specs.append((rev, path))
    if not batch_specs:
        return out
    payload = "".join("%s:%s\n" % (rev, path) for rev, path in batch_specs).encode("utf-8")
    result = subprocess.run(
        ["git", "-c", "core.quotepath=off", "-C", str(repo), "cat-file", "--batch"],
        input=payload,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return out
    buf = result.stdout
    total = len(buf)
    pos = 0
    for spec in batch_specs:
        nl = buf.find(b"\n", pos)
        if nl < 0:
            break
        header = buf[pos:nl].decode("utf-8", "replace")
        pos = nl + 1
        match = _CAT_FILE_HEADER_RE.match(header)
        if not match:
            out[spec] = None
            continue
        obj_type = match.group(1)
        size = int(match.group(2))
        if pos + size > total:
            break
        if obj_type == "blob":
            out[spec] = buf[pos:pos + size].decode("utf-8", "replace")
        else:
            out[spec] = None
        pos += size + 1
    return out


def _git_commit_oid(repo: Path, rev: str) -> Optional[str]:
    res = _git(repo, "rev-parse", "--verify", "--quiet", rev + "^{commit}", check=False)
    if res.returncode != 0:
        return None
    return res.stdout.strip() or None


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


def _extract_target_names(target: ast.AST) -> List[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        out: List[str] = []
        for elt in target.elts:
            out.extend(_extract_target_names(elt))
        return out
    if isinstance(target, ast.Starred):
        return _extract_target_names(target.value)
    return []


def _stmt_bound_names(stmt: ast.stmt) -> List[str]:
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [stmt.name]
    if isinstance(stmt, ast.Assign):
        names: List[str] = []
        for target in stmt.targets:
            names.extend(_extract_target_names(target))
        return names
    if isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
        return _extract_target_names(stmt.target)
    if isinstance(stmt, ast.Import):
        return [alias.asname or alias.name.split(".")[0] for alias in stmt.names]
    if isinstance(stmt, ast.ImportFrom):
        return [alias.asname or alias.name for alias in stmt.names if alias.name != "*"]
    return []


def _is_dunder(name: str) -> bool:
    return len(name) >= 4 and name.startswith("__") and name.endswith("__")


def _dotted_name(expr: ast.expr) -> Optional[str]:
    parts: List[str] = []
    cur: ast.expr = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name):
        return None
    parts.append(cur.id)
    parts.reverse()
    return ".".join(parts)


def _is_dotted_name(expr: ast.expr) -> bool:
    return _dotted_name(expr) is not None


def _is_safe_annotation(expr: ast.expr) -> bool:
    """Allow type annotations that cannot execute arbitrary calls at import time."""
    if isinstance(expr, ast.Constant):
        return True
    if _is_dotted_name(expr):
        return True
    if isinstance(expr, (ast.Tuple, ast.List)):
        return all(_is_safe_annotation(elt) for elt in expr.elts)
    if isinstance(expr, ast.Subscript):
        return _is_safe_annotation(expr.value) and _is_safe_annotation(expr.slice)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
        return _is_safe_annotation(expr.left) and _is_safe_annotation(expr.right)
    return False


def _collect_import_aliases(body: Sequence[ast.stmt]) -> Dict[str, str]:
    """Map imported local names to their canonical dotted target paths."""
    aliases: Dict[str, str] = {}
    for stmt in body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
                else:
                    head = alias.name.split(".")[0]
                    aliases[head] = head
        elif isinstance(stmt, ast.ImportFrom):
            if stmt.level:
                # Relative imports target repo-local modules, never trusted stdlib/pytest decorators.
                for alias in stmt.names:
                    if alias.name != "*":
                        aliases[alias.asname or alias.name] = "<relative>." + alias.name
                continue
            mod = stmt.module or ""
            for alias in stmt.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                aliases[bound] = (mod + "." + alias.name) if mod else alias.name
    return aliases


def _resolve_dotted(name: str, local_defs: set, import_aliases: Dict[str, str]) -> Optional[str]:
    parts = name.split(".")
    root = parts[0]
    if root in local_defs:
        return None
    if root in import_aliases:
        resolved_root = import_aliases[root]
        return ".".join([resolved_root] + parts[1:])
    if name in _BUILTIN_SAFE_DECORATORS:
        return name
    return None


def _is_safe_decorator_arg(expr: ast.expr, local_defs: set, import_aliases: Dict[str, str]) -> bool:
    if _is_pure_data_expr(expr):
        return True
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_safe_decorator_arg(elt, local_defs, import_aliases) for elt in expr.elts)
    if isinstance(expr, ast.Call):
        callee = _dotted_name(expr.func)
        resolved = _resolve_dotted(callee, local_defs, import_aliases) if callee else None
        if resolved in _SAFE_PARAM_CALLS:
            if any(isinstance(a, ast.Starred) for a in expr.args):
                return False
            if any(kw.arg is None for kw in expr.keywords):
                return False
            return (
                all(_is_pure_data_expr(a) for a in expr.args)
                and all(_is_pure_data_expr(kw.value) for kw in expr.keywords)
            )
    return False


def _has_autouse_fixture(decorators: Sequence[ast.expr]) -> bool:
    for dec in decorators:
        if isinstance(dec, ast.Call):
            for kw in dec.keywords:
                if kw.arg is None:
                    return True
                if kw.arg == "autouse":
                    if not (isinstance(kw.value, ast.Constant) and kw.value.value is False):
                        return True
    return False


def _decorator_is_safe(dec: ast.expr, local_defs: set, import_aliases: Dict[str, str]) -> bool:
    if _has_autouse_fixture([dec]):
        return False
    if isinstance(dec, ast.Call):
        raw_name = _dotted_name(dec.func)
        resolved = _resolve_dotted(raw_name, local_defs, import_aliases) if raw_name else None
        if resolved is None:
            return False
        if resolved not in _SAFE_DECORATOR_EXACT and not resolved.startswith(_SAFE_DECORATOR_PREFIXES):
            return False
        if any(isinstance(a, ast.Starred) for a in dec.args):
            return False
        if any(kw.arg is None for kw in dec.keywords):
            return False
        if not all(_is_safe_decorator_arg(a, local_defs, import_aliases) for a in dec.args):
            return False
        if not all(_is_safe_decorator_arg(kw.value, local_defs, import_aliases) for kw in dec.keywords):
            return False
        return True
    raw_name = _dotted_name(dec)
    resolved = _resolve_dotted(raw_name, local_defs, import_aliases) if raw_name else None
    if resolved is None:
        return False
    return resolved in _SAFE_DECORATOR_EXACT or resolved.startswith(_SAFE_DECORATOR_PREFIXES)


def _validate_function_signature(fn: ast.AST, label: str) -> Optional[str]:
    """Reject arbitrary calls in default arguments or annotations (evaluated at import time)."""
    assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
    args = fn.args
    for default in args.defaults:
        if not _is_pure_data_expr(default):
            return "%s function %s has non-pure default argument" % (label, fn.name)
    for default in args.kw_defaults:
        if default is not None and not _is_pure_data_expr(default):
            return "%s function %s has non-pure kwonly default argument" % (label, fn.name)
    all_args: List[ast.arg] = list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)
    if args.vararg is not None:
        all_args.append(args.vararg)
    if args.kwarg is not None:
        all_args.append(args.kwarg)
    for arg in all_args:
        if arg.annotation is not None and not _is_safe_annotation(arg.annotation):
            return "%s function %s parameter %s has unsafe annotation" % (label, fn.name, arg.arg)
    if fn.returns is not None and not _is_safe_annotation(fn.returns):
        return "%s function %s has unsafe return annotation" % (label, fn.name)
    return None


def _is_safe_class_base(expr: ast.expr) -> bool:
    if _is_dotted_name(expr):
        return True
    if isinstance(expr, ast.Subscript):
        return _is_safe_annotation(expr)
    return False


def _validate_class_header(
    cls: ast.ClassDef, label: str, local_defs: set, import_aliases: Dict[str, str],
) -> Optional[str]:
    if not all(_decorator_is_safe(d, local_defs, import_aliases) for d in cls.decorator_list):
        return "%s class %s has unsafe/autouse decorator" % (label, cls.name)
    if not all(_is_safe_class_base(b) for b in cls.bases):
        return "%s class %s has non-pure base" % (label, cls.name)
    if cls.keywords:
        return "%s class %s defines disallowed class keyword (e.g. metaclass/**kwargs)" % (label, cls.name)
    return None


def _is_pure_data_expr(expr: ast.expr) -> bool:
    if isinstance(expr, ast.Constant):
        return True
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_pure_data_expr(elt) for elt in expr.elts)
    if isinstance(expr, ast.Dict):
        return all(
            (k is not None and _is_pure_data_expr(k) and _is_pure_data_expr(v))
            for k, v in zip(expr.keys, expr.values)
        )
    if isinstance(expr, ast.UnaryOp):
        return isinstance(expr.op, (ast.UAdd, ast.USub, ast.Not, ast.Invert)) and _is_pure_data_expr(expr.operand)
    if isinstance(expr, ast.BinOp):
        return _is_pure_data_expr(expr.left) and _is_pure_data_expr(expr.right)
    if isinstance(expr, ast.JoinedStr):
        return all(_is_pure_data_expr(v) for v in expr.values)
    if isinstance(expr, ast.FormattedValue):
        return _is_pure_data_expr(expr.value)
    if _is_dotted_name(expr):
        return True
    return False


def _new_assign_target_name(stmt: ast.stmt) -> Optional[str]:
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        return stmt.targets[0].id
    if isinstance(stmt, ast.AnnAssign) and stmt.value is not None and isinstance(stmt.target, ast.Name):
        return stmt.target.id
    return None


def _is_docstring_stmt(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


def _validate_new_class_body(
    body: Sequence[ast.stmt], label: str, local_defs: set, import_aliases: Dict[str, str],
) -> Optional[str]:
    class_local_defs = set(local_defs)
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Assign, ast.AnnAssign)):
            class_local_defs.update(_stmt_bound_names(stmt))
    for stmt in body:
        if isinstance(stmt, ast.Pass) or _is_docstring_stmt(stmt):
            continue
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if stmt.name.startswith("pytest_") or stmt.name in _FORBIDDEN_NEW_CLASS_DUNDERS:
                return "%s defines forbidden hook %s" % (label, stmt.name)
            if not all(_decorator_is_safe(d, class_local_defs, import_aliases) for d in stmt.decorator_list):
                return "%s function %s has unsafe/autouse decorator" % (label, stmt.name)
            sig_err = _validate_function_signature(stmt, label)
            if sig_err:
                return sig_err
            continue
        if isinstance(stmt, ast.ClassDef):
            hdr_err = _validate_class_header(stmt, label, class_local_defs, import_aliases)
            if hdr_err:
                return hdr_err
            err = _validate_new_class_body(
                stmt.body, "%s.%s" % (label, stmt.name), class_local_defs, import_aliases,
            )
            if err:
                return err
            continue
        target_name = _new_assign_target_name(stmt)
        if target_name is not None:
            if target_name in _FORBIDDEN_ASSIGN_NAMES or _is_dunder(target_name):
                return "%s defines forbidden attribute %s" % (label, target_name)
            if isinstance(stmt, ast.AnnAssign) and not _is_safe_annotation(stmt.annotation):
                return "%s assignment %s has unsafe annotation" % (label, target_name)
            value = stmt.value  # type: ignore[attr-defined]
            if value is None or not _is_pure_data_expr(value):
                return "%s assignment %s is not a pure constant" % (label, target_name)
            continue
        return "%s contains disallowed statement %s" % (label, type(stmt).__name__)
    return None


def _body_append_only(base_body: Sequence[ast.stmt], head_body: Sequence[ast.stmt],
                      scope_label: str, *, in_class: bool = False,
                      outer_local_defs: Optional[set] = None,
                      outer_import_aliases: Optional[Dict[str, str]] = None) -> Tuple[bool, bool, str]:
    """Verify every statement in *base_body* is preserved unmodified and new statements are whitelisted."""
    base_defined_names: set = set()
    base_assigns: Dict[str, List[ast.expr]] = {}
    base_imports: Dict[str, int] = {}
    base_other_counts: Dict[str, int] = {}
    for stmt in base_body:
        base_defined_names.update(_stmt_bound_names(stmt))
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            key = _dump(stmt)
            base_imports[key] = base_imports.get(key, 0) + 1
            continue
        ak = _assign_key(stmt)
        if ak is not None:
            base_assigns.setdefault(ak[0], []).append(ak[1])  # type: ignore[arg-type]
        else:
            key = _dump(stmt)
            base_other_counts[key] = base_other_counts.get(key, 0) + 1

    head_funcs: Dict[str, List[ast.stmt]] = {}
    head_classes: Dict[str, List[ast.ClassDef]] = {}
    head_assigns: Dict[str, List[Tuple[ast.stmt, ast.expr]]] = {}
    head_imports: Dict[str, int] = {}
    head_import_stmts: Dict[str, ast.stmt] = {}
    head_other_counts: Dict[str, int] = {}
    local_defs: set = set(outer_local_defs or ())
    import_aliases: Dict[str, str] = dict(outer_import_aliases or {})
    import_aliases.update(_collect_import_aliases(head_body))

    for stmt in head_body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            head_funcs.setdefault(stmt.name, []).append(stmt)
            local_defs.add(stmt.name)
        elif isinstance(stmt, ast.ClassDef):
            head_classes.setdefault(stmt.name, []).append(stmt)
            local_defs.add(stmt.name)
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            key = _dump(stmt)
            head_imports[key] = head_imports.get(key, 0) + 1
            head_import_stmts[key] = stmt
        else:
            ak = _assign_key(stmt)
            if ak is not None:
                head_assigns.setdefault(ak[0], []).append((stmt, ak[1]))  # type: ignore[arg-type]
                local_defs.update(_stmt_bound_names(stmt))
            else:
                key = _dump(stmt)
                head_other_counts[key] = head_other_counts.get(key, 0) + 1
                local_defs.update(_stmt_bound_names(stmt))

    base_func_names = set()
    base_class_names = set()
    added_any = False

    # 1. Verify all existing functions and classes are preserved.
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
            ok, grew, reason = _body_append_only(
                stmt.body, h_cls.body, "%s.%s" % (scope_label, stmt.name),
                in_class=True, outer_local_defs=local_defs, outer_import_aliases=import_aliases,
            )
            if not ok:
                return False, False, reason
            added_any = added_any or grew

    # 2. Verify all existing assignments (including unchanged repeated targets like X = 1; X = 2).
    for key, base_vals in base_assigns.items():
        head_entries = head_assigns.get(key) or []
        head_vals = [val for _, val in head_entries]
        if len(base_vals) == 1:
            if len(head_vals) != 1:
                return False, False, "%s assignment %s removed or re-assigned" % (scope_label, key)
            ok, grew = _collection_append_only(base_vals[0], head_vals[0])
            if not ok:
                return False, False, "%s existing assignment %s modified" % (scope_label, key)
            added_any = added_any or grew
        else:
            if len(head_vals) != len(base_vals) or [_dump(v) for v in base_vals] != [_dump(v) for v in head_vals]:
                return False, False, "%s repeated assignment %s modified or re-assigned" % (scope_label, key)

    # 3. Verify all existing imports and other statements are preserved without non-whitelisted additions.
    for imp_key, count in base_imports.items():
        if head_imports.get(imp_key, 0) < count:
            return False, False, "%s existing import modified or removed" % scope_label
    for raw_key, count in base_other_counts.items():
        if head_other_counts.get(raw_key, 0) < count:
            return False, False, "%s existing statement modified or removed" % scope_label
    for raw_key, count in head_other_counts.items():
        if count > base_other_counts.get(raw_key, 0):
            return False, False, "%s introduces disallowed non-whitelisted statement" % scope_label

    # 4. Strictly whitelist all newly added imports, assignments, functions, and classes.
    for imp_key, count in head_imports.items():
        if count <= base_imports.get(imp_key, 0):
            continue
        imp_stmt = head_import_stmts[imp_key]
        if isinstance(imp_stmt, ast.ImportFrom) and any(a.name == "*" for a in imp_stmt.names):
            return False, False, "%s introduces wildcard import" % scope_label
        for name in _stmt_bound_names(imp_stmt):
            if name in base_defined_names or name in _FORBIDDEN_ASSIGN_NAMES or name in _FORBIDDEN_HOOK_NAMES:
                return False, False, "%s new import shadows existing or reserved symbol %s" % (scope_label, name)

    for key, head_entries in head_assigns.items():
        if key in base_assigns:
            continue
        if len(head_entries) != 1:
            return False, False, "%s new assignment %s is duplicated" % (scope_label, key)
        stmt, value = head_entries[0]
        target_name = _new_assign_target_name(stmt)
        if target_name is None:
            return False, False, "%s introduces non-simple assignment target %s" % (scope_label, key)
        if (target_name in base_defined_names or target_name in _FORBIDDEN_ASSIGN_NAMES
                or target_name in _FORBIDDEN_HOOK_NAMES or _is_dunder(target_name)):
            return False, False, "%s introduces forbidden or shadowing assignment %s" % (scope_label, target_name)
        if isinstance(stmt, ast.AnnAssign) and not _is_safe_annotation(stmt.annotation):
            return False, False, "%s new assignment %s has unsafe annotation" % (scope_label, target_name)
        if not _is_pure_data_expr(value):
            return False, False, "%s new assignment %s is not a pure constant" % (scope_label, target_name)
        added_any = True

    for name, fn_list in head_funcs.items():
        if name in base_func_names:
            continue
        if len(fn_list) != 1:
            return False, False, "%s new function %s is duplicated" % (scope_label, name)
        fn = fn_list[0]
        assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        if (name in base_defined_names or name in _FORBIDDEN_HOOK_NAMES
                or name.startswith("pytest_") or _is_dunder(name)):
            return False, False, "%s introduces forbidden or shadowing function %s" % (scope_label, name)
        if in_class and name.startswith(("assert", "fail", "skip", "setUp", "tearDown", "setup_", "teardown_")):
            return False, False, "%s introduces forbidden test-class hook/assertion override %s" % (scope_label, name)
        if not all(_decorator_is_safe(d, local_defs, import_aliases) for d in fn.decorator_list):
            return False, False, "%s new function %s has unsafe/autouse decorator" % (scope_label, name)
        sig_err = _validate_function_signature(fn, scope_label)
        if sig_err:
            return False, False, sig_err
        added_any = True

    for name, cls_list in head_classes.items():
        if name in base_class_names:
            continue
        if len(cls_list) != 1:
            return False, False, "%s new class %s is duplicated" % (scope_label, name)
        cls = cls_list[0]
        if name in base_defined_names or _is_dunder(name):
            return False, False, "%s new class %s shadows existing or reserved symbol" % (scope_label, name)
        hdr_err = _validate_class_header(cls, scope_label, local_defs, import_aliases)
        if hdr_err:
            return False, False, hdr_err
        err = _validate_new_class_body(cls.body, "%s.%s" % (scope_label, name), local_defs, import_aliases)
        if err:
            return False, False, err
        added_any = True

    return True, added_any, "python-ast append-only"


def _strip_strings_and_line_comments(
    line: str,
    is_shell: bool,
    *,
    is_go: bool = False,
    is_rust: bool = False,
    quote: Optional[str] = None,
) -> Tuple[str, Optional[str], bool]:
    """Scan *line* carrying quote state across lines; return (code_only, quote_after, bad_unterminated)."""
    out: List[str] = []
    escaped = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote is not None:
            no_escape = (is_shell and quote == "'") or (is_go and quote == "`")
            if escaped:
                escaped = False
            elif ch == "\\" and not no_escape:
                escaped = True
            elif ch == quote:
                quote = None
            i += 1
            continue
        if not is_shell and ch == "/" and i + 1 < n and line[i + 1] == "/":
            break
        if is_shell and ch == "#" and (i == 0 or line[i - 1].isspace()):
            break
        if ch == "'" and is_rust:
            # Rust char literal ('x' / '\n') vs lifetime ('a): only consume closed char literals.
            if i + 2 < n and line[i + 1] != "\\" and line[i + 2] == "'":
                out.append(" ")
                i += 3
                continue
            if i + 3 < n and line[i + 1] == "\\" and line[i + 3] == "'":
                out.append(" ")
                i += 4
                continue
            out.append(ch)
            i += 1
            continue
        if ch in ('"', "'", "`"):
            quote = ch
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    bad_unterminated = (not is_shell) and (quote in ('"', "'"))
    return "".join(out), quote, bad_unterminated


def _check_non_python_hunk(hunk_lines: Sequence[str], path: str) -> Optional[str]:
    is_shell = path.endswith(".sh")
    is_go = path.endswith(".go")
    is_rust = path.endswith(".rs")
    brace = paren = bracket = 0
    sh_if = sh_case = sh_do = 0
    quote: Optional[str] = None
    heredoc_delim: Optional[str] = None
    last_code = ""
    for raw in hunk_lines:
        if heredoc_delim is not None:
            if raw.strip() == heredoc_delim:
                heredoc_delim = None
            continue
        if _SKIP_LINE_RE.search(raw):
            return "non-python diff introduces skip/only/ignore marker"
        if _BLOCK_COMMENT_RE.search(raw):
            return "non-python diff introduces block comment delimiter"
        cleaned, quote, bad_unterminated = _strip_strings_and_line_comments(
            raw, is_shell=is_shell, is_go=is_go, is_rust=is_rust, quote=quote,
        )
        if bad_unterminated:
            return "non-python diff introduces unterminated single-line string literal"
        stripped = cleaned.strip()
        if not stripped:
            continue
        if is_shell and quote is None:
            hm = _SHELL_HEREDOC_RE.search(stripped)
            if hm:
                heredoc_delim = hm.group(1)
        if brace == 0 and paren == 0 and bracket == 0 and _DEPTH0_EXIT_RE.match(stripped):
            return "non-python diff introduces top-level return/exit"
        for ch in cleaned:
            if ch == "{":
                brace += 1
            elif ch == "}":
                brace -= 1
            elif ch == "(":
                paren += 1
            elif ch == ")":
                paren -= 1
            elif ch == "[":
                bracket += 1
            elif ch == "]":
                bracket -= 1
            if brace < 0 or paren < 0 or bracket < 0:
                return "non-python diff introduces unbalanced closing block delimiter"
        if is_shell:
            tokens = re.findall(r"\b(?:if|fi|case|esac|do|done)\b", stripped)
            for tok in tokens:
                if tok == "if":
                    sh_if += 1
                elif tok == "fi":
                    sh_if -= 1
                elif tok == "case":
                    sh_case += 1
                elif tok == "esac":
                    sh_case -= 1
                elif tok == "do":
                    sh_do += 1
                elif tok == "done":
                    sh_do -= 1
                if sh_if < 0 or sh_case < 0 or sh_do < 0:
                    return "non-python shell diff introduces unbalanced control-flow block"
        last_code = stripped
    if quote is not None:
        return "non-python diff introduces unterminated string/template literal"
    if heredoc_delim is not None:
        return "non-python shell diff introduces unterminated heredoc"
    if brace != 0 or paren != 0 or bracket != 0 or sh_if != 0 or sh_case != 0 or sh_do != 0:
        return "non-python diff introduces unbalanced block/control-flow wrapper"
    if last_code and _DANGLING_CONTROL_RE.search(last_code):
        return "non-python diff introduces control-flow wrapper around existing lines"
    return None


def is_append_only_change(
    repo: Path,
    base: str,
    head: str,
    path: str,
    *,
    blob_cache: Optional[Dict[Tuple[str, str], Optional[str]]] = None,
) -> Tuple[bool, str]:
    """Conservatively check whether *path* only appends new test cases without weakening."""
    if path.endswith(".py"):
        if blob_cache is not None and (base, path) in blob_cache and (head, path) in blob_cache:
            base_text = blob_cache[(base, path)]
            head_text = blob_cache[(head, path)]
        else:
            fetched = _git_read_blobs(repo, [(base, path), (head, path)])
            base_text = fetched[(base, path)]
            head_text = fetched[(head, path)]
            if blob_cache is not None:
                blob_cache.update(fetched)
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
    in_hunk = False
    hunks: List[List[str]] = []
    current_hunk: List[str] = []
    for line in diff.stdout.splitlines():
        if line.startswith("@@ "):
            if current_hunk:
                hunks.append(current_hunk)
                current_hunk = []
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("\\"):
            continue
        if line.startswith("-"):
            return False, "non-python diff removes or modifies existing lines"
        if line.startswith("+"):
            current_hunk.append(line[1:])
    if current_hunk:
        hunks.append(current_hunk)
    if not hunks:
        return False, "non-python diff has no additions"
    for hunk_lines in hunks:
        err = _check_non_python_hunk(hunk_lines, path)
        if err is not None:
            return False, err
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
    *,
    blob_cache: Optional[Dict[Tuple[str, str], Optional[str]]] = None,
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
    # Batch-fetch all modified .py test blobs in one git cat-file --batch call.
    if blob_cache is None:
        blob_cache = {}
    py_mod_specs: List[Tuple[str, str]] = []
    for entry in changed:
        status = str(entry.get("status") or "")
        path = str(entry.get("path") or "")
        if status not in ("A", "D") and not status.startswith("R") and path.endswith(".py"):
            if (base, path) not in blob_cache:
                py_mod_specs.append((base, path))
            if (head, path) not in blob_cache:
                py_mod_specs.append((head, path))
    if py_mod_specs:
        blob_cache.update(_git_read_blobs(repo, py_mod_specs))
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
        is_append, reason = is_append_only_change(repo, base, head, path, blob_cache=blob_cache)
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


def _is_seq_item(stripped: str) -> bool:
    return stripped == "-" or stripped.startswith("- ")


def _empty_mapping_key_col(raw: str) -> Optional[int]:
    stripped = raw.lstrip(" ")
    if not stripped or stripped.startswith("#"):
        return None
    indent = len(raw) - len(stripped)
    if stripped.startswith("- "):
        rest = stripped[2:]
        colon = agents_config._mapping_colon(rest)
        if colon >= 0 and agents_config._strip_comment(rest[colon + 1:]).strip() == "":
            return indent + 2
        return None
    colon = agents_config._mapping_colon(stripped)
    if colon >= 0 and agents_config._strip_comment(stripped[colon + 1:]).strip() == "":
        return indent
    return None


def _indent_same_level_sequences(lines: List[str]) -> List[str]:
    """Shift YAML 1.2 same-indent block sequences under mapping keys right by 2 spaces."""
    out: List[str] = []
    i = 0
    n = len(lines)
    while i < n:
        raw = lines[i]
        out.append(raw)
        key_col = _empty_mapping_key_col(raw)
        i += 1
        if key_col is None:
            continue
        # Peek past blank/comment lines to check for a same-indent sequence item.
        j = i
        while j < n and (not lines[j].strip() or lines[j].lstrip(" ").startswith("#")):
            j += 1
        if j >= n:
            continue
        nxt_stripped = lines[j].lstrip(" ")
        nxt_indent = len(lines[j]) - len(nxt_stripped)
        if nxt_indent != key_col or not _is_seq_item(nxt_stripped):
            continue
        # Collect the full sequence at key_col (items at key_col + nested lines > key_col).
        k = j
        while k < n:
            line = lines[k]
            s = line.lstrip(" ")
            if not s or s.startswith("#"):
                k += 1
                continue
            ind = len(line) - len(s)
            if ind > key_col or (ind == key_col and _is_seq_item(s)):
                k += 1
                continue
            break
        # Keep intervening blank/comment lines before the sequence untouched.
        out.extend(lines[i:j])
        shifted = [("  " + line if line.strip() else line) for line in lines[j:k]]
        out.extend(_indent_same_level_sequences(shifted))
        i = k
    return out


def _flow_balanced(text: str) -> bool:
    depth = 0
    quote = None
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if quote == "'":
            if ch == "'":
                if idx + 1 < len(text) and text[idx + 1] == "'":
                    idx += 2
                    continue
                quote = None
        elif quote == '"':
            if ch == "\\":
                idx += 2
                continue
            if ch == '"':
                quote = None
        else:
            if ch in ("'", '"'):
                quote = ch
            elif ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
        idx += 1
    return quote is None and depth <= 0


def _normalize_quarantine_yaml(text: str) -> str:
    """Normalize YAML 1.2 constructs (block scalars, multiline scalars, same-indent sequences)
    into the strict YAML subset accepted by agents_config.parse_yaml_subset.
    """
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
        if match and prefix is not None:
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
            continue
        # Multi-line flow collection ([ ... ] or { ... })
        if rhs and prefix is not None and rhs[0] in "[{" and not _flow_balanced(rhs):
            parts = [rhs]
            j = i + 1
            while j < len(lines) and not _flow_balanced(" ".join(parts)):
                piece = agents_config._strip_comment(lines[j]).strip()
                if piece:
                    parts.append(piece)
                j += 1
            out.append(prefix + " ".join(parts))
            i = j
            continue
        # Multi-line wrapped plain scalar (e.g. yaml.safe_dump wrapping >80 cols)
        if rhs and prefix is not None and rhs[0] not in ('"', "'", "[", "{", "|", ">", "&", "*", "!"):
            j = i + 1
            cont: List[str] = []
            while j < len(lines):
                nxt = lines[j]
                if not nxt.strip():
                    cont.append("")
                    j += 1
                    continue
                nxt_stripped = nxt.lstrip(" ")
                if nxt_stripped.startswith("#"):
                    break
                nxt_indent = len(nxt) - len(nxt_stripped)
                if nxt_indent > parent_indent:
                    cont.append(agents_config._strip_comment(nxt).strip())
                    j += 1
                else:
                    break
            while cont and cont[-1] == "":
                cont.pop()
            if cont:
                folded = _fold_block_lines([rhs] + cont, ">")
                out.append(prefix + json.dumps(folded, ensure_ascii=False))
                i = j
                continue
        out.append(raw)
        i += 1
    return "\n".join(_indent_same_level_sequences(out))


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
    *,
    head_entries: Optional[List[Dict[str, Any]]] = None,
    blob_cache: Optional[Dict[Tuple[str, str], Optional[str]]] = None,
) -> List[Dict[str, str]]:
    """Reject quarantine clock tampering (moving registered-at forward or delete-reinsert)."""
    today = today or _dt.date.today()
    items: List[Dict[str, str]] = []
    needed: List[Tuple[str, str]] = []
    if head_entries is None and (blob_cache is None or (head, quarantine_path) not in blob_cache):
        needed.append((head, quarantine_path))
    if blob_cache is None or (base, quarantine_path) not in blob_cache:
        needed.append((base, quarantine_path))
    if needed:
        fetched = _git_read_blobs(repo, needed)
        if blob_cache is not None:
            blob_cache.update(fetched)
        else:
            blob_cache = fetched

    if head_entries is None:
        head_text = blob_cache.get((head, quarantine_path))
        if head_text is None:
            return items
        try:
            head_entries = parse_quarantine_entries(head_text)
        except (ValueError, agents_config.ConfigError) as exc:
            return [{"check": "quarantine-clock", "level": "FAIL",
                     "msg": "cannot parse %s at HEAD: %s" % (quarantine_path, exc)}]
    base_text = blob_cache.get((base, quarantine_path))
    base_entries: List[Dict[str, Any]] = []
    if base_text is not None:
        try:
            base_entries = parse_quarantine_entries(base_text)
        except (ValueError, agents_config.ConfigError) as exc:
            return [{"check": "quarantine-clock", "level": "FAIL",
                     "msg": "cannot parse %s at base %s: %s" % (quarantine_path, base[:8], exc)}]

    base_by_name = {
        str(e.get("name") or "").strip(): e
        for e in base_entries
        if str(e.get("name") or "").strip()
    }
    head_names = {
        str(e.get("name") or "").strip()
        for e in head_entries
        if str(e.get("name") or "").strip()
    }
    removed_sigs: Dict[str, Tuple[str, _dt.date]] = {}
    for b_name, b_entry in base_by_name.items():
        if b_name not in head_names:
            b_date, _ = _entry_date(b_entry)
            sig = str(b_entry.get("signature") or "").strip()
            if b_date and sig:
                prev = removed_sigs.get(sig)
                if prev is None or b_date < prev[1]:
                    removed_sigs[sig] = (b_name, b_date)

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
            if sig in removed_sigs:
                old_name, old_date = removed_sigs[sig]
                if h_date > old_date:
                    items.append({
                        "check": "quarantine-clock",
                        "level": "FAIL",
                        "msg": "quarantine clock reset evasion: %s re-inserts signature from %s with newer date (%s -> %s)" % (
                            name, old_name, old_date.isoformat(), h_date.isoformat()),
                    })
    return items


def _parse_frontmatter_text(text: str) -> Optional[Dict[str, Any]]:
    match = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    if not match:
        return None
    try:
        parsed = agents_config.parse_yaml_subset(match.group(1))
    except agents_config.ConfigError:
        return None
    return parsed if isinstance(parsed, dict) else None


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
    *,
    entries: Optional[List[Dict[str, Any]]] = None,
    tree_paths: Optional[set] = None,
    blob_cache: Optional[Dict[Tuple[str, str], Optional[str]]] = None,
) -> List[Dict[str, str]]:
    """Validate quarantine TTL (by immutable registered-at), dangling paths, and closed destination tickets."""
    today = today or _dt.date.today()
    if blob_cache is None:
        blob_cache = {}
    if entries is None:
        if (head, quarantine_path) not in blob_cache:
            blob_cache.update(_git_read_blobs(repo, [(head, quarantine_path)]))
        text = blob_cache.get((head, quarantine_path))
        if text is None:
            return []
        try:
            entries = parse_quarantine_entries(text)
        except (ValueError, agents_config.ConfigError) as exc:
            return [{"check": "quarantine", "level": "FAIL",
                     "msg": "cannot parse %s at %s: %s" % (quarantine_path, head[:8], exc)}]

    head_oid = _git_commit_oid(repo, head)
    head_is_commit = head_oid is not None
    head_matches_current_head = False
    if head_is_commit:
        if head == "HEAD":
            head_matches_current_head = True
        else:
            current_head_oid = _git_commit_oid(repo, "HEAD")
            head_matches_current_head = (current_head_oid is not None and current_head_oid == head_oid)
    if tree_paths is None:
        tree_paths = _git_tree_paths(repo, head)

    # Pre-fetch all destination .md blobs at *head* in a single batch call.
    if head_is_commit:
        dest_specs: List[Tuple[str, str]] = []
        for entry in entries:
            dest = str(entry.get("destination") or "")
            for match in _LOCAL_MD_PATH_RE.finditer(dest):
                rel = match.group(1)
                rel_path = Path(rel)
                if rel_path.is_absolute() or ".." in rel_path.parts:
                    continue
                if tree_paths is not None and rel not in tree_paths:
                    blob_cache.setdefault((head, rel), None)
                elif (head, rel) not in blob_cache:
                    dest_specs.append((head, rel))
        if dest_specs:
            blob_cache.update(_git_read_blobs(repo, dest_specs))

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
            if eff_date > today:
                items.append({
                    "check": "quarantine",
                    "level": "FAIL",
                    "msg": "quarantine entry %s has future %s=%s (today=%s)" % (
                        name, field_used, eff_date.isoformat(), today.isoformat()),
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
            if tree_paths is not None:
                exists = (token in tree_paths) or (("tests/" + token) in tree_paths)
            else:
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
            rel_path = Path(rel)
            if rel_path.is_absolute() or ".." in rel_path.parts:
                continue
            fm: Optional[Dict[str, Any]] = None
            if head_is_commit:
                dest_blob = blob_cache.get((head, rel))
                if dest_blob is not None:
                    fm = _parse_frontmatter_text(dest_blob)
                elif rel.startswith("dev/") and head_matches_current_head:
                    # Gitignored/untracked local dev/ ticket fallback when inspecting current HEAD.
                    local_file = repo / rel
                    try:
                        resolved_repo = repo.resolve()
                        if local_file.is_file() and local_file.resolve().relative_to(resolved_repo):
                            fm = agents_config.read_frontmatter(local_file)
                    except (agents_config.ConfigError, OSError, UnicodeError, ValueError):
                        fm = None
            else:
                local_file = repo / rel
                if local_file.is_file():
                    try:
                        fm = agents_config.read_frontmatter(local_file)
                    except (agents_config.ConfigError, OSError, UnicodeError):
                        fm = None
            if fm is not None:
                status = str(fm.get("status") or "").strip().lower()
                if status in ("done", "cancelled"):
                    items.append({
                        "check": "quarantine",
                        "level": "FAIL",
                        "msg": "quarantine entry %s destination %s is already %s" % (name, rel, status),
                    })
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
    candidate_paths = _git_tree_paths(repo, candidate)
    blob_cache: Dict[Tuple[str, str], Optional[str]] = {}

    def _exists_at_candidate(path: str) -> bool:
        if candidate_paths is not None:
            return path in candidate_paths
        return _git_path_exists(repo, candidate, path)

    # 1. All [临时] entries in spec §3.1 must be absent at candidate HEAD (always enforced!)
    for entry in (spec_entries or []):
        path = entry["path"]
        if entry["action"] == "临时" and _exists_at_candidate(path):
            items.append({
                "check": "test-hygiene",
                "level": "FAIL",
                "msg": "uncleaned [临时] test still exists at candidate %s: %s" % (candidate[:8], path),
            })
        elif (enforce and entry["action"] == "删除" and _matches_test(path, patterns)
              and _exists_at_candidate(path)):
            items.append({
                "check": "test-hygiene",
                "level": "FAIL",
                "msg": "declared [删除] test still exists at candidate %s: %s" % (candidate[:8], path),
            })

    # 2. No newly added or renamed file under transient_dir may remain at candidate HEAD
    if transient_dir:
        transient_candidates = list(added) + [entry["to"] for entry in renamed if entry.get("to")]
        for path in sorted(set(transient_candidates)):
            if is_transient_path(path, transient_dir) and _exists_at_candidate(path):
                items.append({
                    "check": "test-hygiene",
                    "level": "FAIL",
                    "msg": "transient test leaked into candidate %s under %s: %s" % (
                        candidate[:8], transient_dir, path),
                })

    # 3. Quarantine TTL & validity check (parse candidate quarantine YAML once, batch-read base if changed)
    if quarantine_file:
        q_changed = any(f["path"] == quarantine_file or f.get("old_path") == quarantine_file for f in files)
        q_specs: List[Tuple[str, str]] = [(candidate, quarantine_file)]
        if q_changed:
            q_specs.append((review_base, quarantine_file))
        blob_cache.update(_git_read_blobs(repo, q_specs))
        q_text = blob_cache.get((candidate, quarantine_file))
        if q_text is not None:
            try:
                parsed_q_entries = parse_quarantine_entries(q_text)
            except (ValueError, agents_config.ConfigError) as exc:
                items.append({"check": "quarantine", "level": "FAIL",
                              "msg": "cannot parse %s at %s: %s" % (quarantine_file, candidate[:8], exc)})
                parsed_q_entries = None
            if parsed_q_entries is not None:
                items.extend(check_quarantine_file(
                    repo, candidate, quarantine_file, max_age_days, today=today,
                    entries=parsed_q_entries, tree_paths=candidate_paths, blob_cache=blob_cache,
                ))
                if q_changed:
                    items.extend(check_quarantine_diff(
                        repo, review_base, candidate, quarantine_file, max_age_days, today=today,
                        head_entries=parsed_q_entries, blob_cache=blob_cache,
                    ))

    # 4. Aggregate disposition across candidate diff
    classified = classify_test_changes(
        repo, review_base, candidate, files, verify_policy, spec_entries, blob_cache=blob_cache,
    )
    if enforce:
        for item in classified["items"]:
            if item["level"] in ("FAIL", "WARN") and item["check"] in ("test-hygiene", "test-change"):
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
    head_paths = _git_tree_paths(repo, head)
    blob_cache: Dict[Tuple[str, str], Optional[str]] = {}
    q_changed = False
    if args.base:
        files = _diff_entries(repo, args.base, head)
        for f in files:
            status = str(f.get("status") or "")
            path = str(f.get("path") or "")
            if status == "A" and _matches_test(path, patterns):
                added_paths.append(path)
            elif status.startswith("R"):
                exists_at_head = (path in head_paths) if head_paths is not None else _git_path_exists(repo, head, path)
                if transient_dir and is_transient_path(path, transient_dir) and exists_at_head:
                    items.append({
                        "check": "test-hygiene",
                        "level": "FAIL",
                        "msg": "renamed file enters transient-dir %s: %s -> %s" % (
                            transient_dir, f.get("old_path") or "", path),
                    })
                if _matches_test(path, patterns):
                    added_paths.append(path)
        if quarantine_file and any(f["path"] == quarantine_file or f.get("old_path") == quarantine_file for f in files):
            q_changed = True

    # Batch-read all needed blobs (added/renamed .py for --python-ast + quarantine at head/base).
    batch_specs: List[Tuple[str, str]] = []
    if args.python_ast:
        for path in added_paths:
            if not is_transient_path(path, transient_dir) and path.endswith(".py"):
                batch_specs.append((head, path))
    if quarantine_file:
        batch_specs.append((head, quarantine_file))
        if q_changed and args.base:
            batch_specs.append((args.base, quarantine_file))
    if batch_specs:
        blob_cache.update(_git_read_blobs(repo, batch_specs))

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
            blob = blob_cache.get((head, path))
            if blob is not None:
                items.extend(check_python_test_ast(path, blob))

    if quarantine_file:
        q_text = blob_cache.get((head, quarantine_file))
        if q_text is not None:
            try:
                parsed_q_entries = parse_quarantine_entries(q_text)
            except (ValueError, agents_config.ConfigError) as exc:
                items.append({"check": "quarantine", "level": "FAIL",
                              "msg": "cannot parse %s at %s: %s" % (quarantine_file, head[:8], exc)})
                parsed_q_entries = None
            if parsed_q_entries is not None:
                if q_changed and args.base:
                    items.extend(check_quarantine_diff(
                        repo, args.base, head, quarantine_file, max_age_days,
                        head_entries=parsed_q_entries, blob_cache=blob_cache,
                    ))
                items.extend(check_quarantine_file(
                    repo, head, quarantine_file, max_age_days,
                    entries=parsed_q_entries, tree_paths=head_paths, blob_cache=blob_cache,
                ))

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
