#!/usr/bin/env python3
"""Read-only v2 ticket policy aggregation for ticket, review, merge and close.

The frozen ``ticket_context`` is the only source of base/target/scope/DoD/spec
identity.  Evidence is accepted only as verification JSON plus hashed raw logs;
Markdown evidence is a deterministic rendering checked against that JSON.

CLI: process_check.py --issue ISSUE --repo WORKTREE --phase ticket|review|merge|close
                     [--json OUTPUT]

``ticket`` is the delivery merge gate: context/scope/deny/size, red and test
mapping, generated artifacts, worktree-dev, budget,
manifest, bug regression, active human decision and implementer verification.
It deliberately does not require the supervisor runner, a review receipt or
conformance; those stay in the legacy review/merge/close diagnostics and at
feature finalize.

The ticket worktree is never written.  Generated-refresh commands run only in a
fresh disposable detached worktree and must reproduce the exact HEAD tree.
Other scripts historically import the small parsing/git helpers at the bottom
of this file; those compatibility helpers are not a second v2 policy engine.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

# Isolated CLI mode (-I) drops the script directory from sys.path; sibling
# imports in this package-less standard-library layer use the explicit insert.
# Glob semantics live in globmatch so split-time tree projections and this
# implementation-time scope check share one definition.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from globmatch import glob_to_regex, is_concrete_path, match_any  # noqa: E402,F401

DEFAULT_NON_PRODUCTION = [
    "tests/**", "**/tests/**", "test/**", "**/test/**", "**/test_*", "**/*_test.*",
    "**/*.test.*", "**/*.spec.*", "docs/**", "dev/**", "**/*.md",
]
TEST_PATTERNS = [
    "tests/**", "**/tests/**", "test/**", "**/test/**", "**/test_*", "**/*_test.*",
    "**/*.test.*", "**/*.spec.*",
]
SOURCE_SUFFIXES = {
    ".c", ".cc", ".cpp", ".cs", ".go", ".h", ".hpp", ".java", ".js",
    ".jsx", ".kt", ".m", ".mm", ".php", ".py", ".rb", ".rs", ".scala",
    ".sh", ".sql", ".swift", ".ts", ".tsx", ".vue",
}
VERIFICATION_SCHEMA = "agent-dev.verification/v2"
RECEIPT_SCHEMA = "agent-dev.review-receipt/v2"
MANIFEST_SCHEMA = "agent-dev.artifact-generation/v2"
MANIFEST_NAME = "artifact-generation-manifest.json"


def _sibling(name: str):
    directory = str(Path(__file__).resolve().parent)
    if directory not in sys.path:
        sys.path.insert(0, directory)
    return importlib.import_module(name)


class InputError(Exception):
    pass


# Compatibility parsing API for dispatch_config/feature_closeout.
# v2 policy itself calls agents_config/ticket_context directly and never parses
# a second, permissive copy of ticket or config YAML.
def parse_yaml_subset(text: str) -> dict:
    try:
        return _sibling("agents_config").parse_yaml_subset(text)
    except (ImportError, ValueError) as exc:
        raise InputError(str(exc))


def read_frontmatter(path: Path) -> dict:
    try:
        return _sibling("agents_config").read_frontmatter(path)
    except (ImportError, ValueError) as exc:
        raise InputError(str(exc))


def read_first_yaml_block(path: Path) -> dict:
    try:
        return _sibling("agents_config").read_first_yaml_block(path)
    except (ImportError, ValueError) as exc:
        raise InputError(str(exc))


def md_section(text: str, title: str) -> str:
    match = re.search(r"^##\s+[^\n]*%s[^\n]*\n(.*?)(?=^#{1,2}\s|\Z)" % re.escape(title), text, re.S | re.M)
    return match.group(1) if match else ""


# ---------- glob and Git ----------


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(repo), *args],
                            capture_output=True, text=True)
    if result.returncode:
        raise InputError("git %s failed: %s" % (" ".join(args), result.stderr.strip()))
    return result.stdout


def _repo_root(repo: Path) -> Path:
    return Path(git(repo, "rev-parse", "--show-toplevel").strip()).resolve()


def _head_tree(repo: Path):
    head = git(repo, "rev-parse", "HEAD").strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", head) or not re.fullmatch(r"[0-9a-f]{40}", tree):
        raise InputError("HEAD/tree must be complete 40-character Git OIDs")
    return head, tree


def changed_files(repo: Path, base: str, head: str):
    """Return status/old_path/path/added/deleted, retaining both rename sides."""
    status_tokens = git(repo, "diff", "--name-status", "-z", "-M", base, head, "--").split("\0")
    statuses = {}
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
    tokens = git(repo, "diff", "--numstat", "-z", "-M", base, head, "--").split("\0")
    files = []
    index = 0
    while index < len(tokens):
        if not tokens[index]:
            break
        added, deleted, path = tokens[index].split("\t", 2)
        if path == "":
            old, new = tokens[index + 1], tokens[index + 2]
            key = (old, new)
            index += 3
        else:
            key = (None, path)
            index += 1
        entry = statuses.get(key)
        if entry is None:
            # Renames with no numstat still appear in name-status; ordinary entries
            # must always join exactly. Never recover by basename or path prefix.
            matches = [v for (old, new), v in statuses.items() if new == path and old is None]
            if len(matches) != 1:
                raise InputError("cannot join exact name-status/numstat entry for %r" % path)
            entry = matches[0]
        files.append({
            "status": entry["status"], "old_path": entry["old_path"], "path": entry["path"],
            "added": 0 if added == "-" else int(added),
            "deleted": 0 if deleted == "-" else int(deleted),
        })
    for entry in statuses.values():
        if not any(f["path"] == entry["path"] and f["old_path"] == entry["old_path"] for f in files):
            files.append(dict(entry, added=0, deleted=0))
    return sorted(files, key=lambda item: (item["path"], item["old_path"] or ""))


def _find_root(issue: Path) -> Path:
    for parent in issue.resolve().parents:
        if (parent / "dev" / "agents-config.md").is_file():
            return parent
    raise InputError("cannot find dev/agents-config.md above issue")


def _integration_ticket(issue: Path, issue_id: str, parsed_issue) -> bool:
    """Use ticket_context.parse_issue for successor semantics, never raw YAML."""
    for candidate in sorted(issue.parent.glob("issue-*.md")):
        if candidate.resolve() == issue.resolve():
            continue
        try:
            other = parsed_issue(candidate)
            deps = other.get("frontmatter", {}).get("blocked-by") or []
            if isinstance(deps, str):
                deps = [deps]
            if issue_id in [str(dep) for dep in deps]:
                return False
        except (ValueError, OSError):
            continue
    return True


def _integration_leaf_count(issue: Path, parsed_issue) -> int:
    count = 0
    for candidate in sorted(issue.parent.glob("issue-*.md")):
        ident = str(parsed_issue(candidate).get("frontmatter", {}).get("issue-id") or "")
        if _integration_ticket(candidate, ident, parsed_issue):
            count += 1
    return count


def target_branch(config: dict, fm: dict, feature_dir=None) -> str:
    """Compatibility delegate; ticket_context remains the only v2 rule."""
    try:
        return _sibling("ticket_context").target_branch(config, fm, feature_dir)
    except (ImportError, ValueError) as exc:
        raise InputError(str(exc))


class Report:
    def __init__(self):
        self.items = []

    def add(self, check, level, msg):
        self.items.append({"check": check, "level": level, "msg": msg})

    def extend(self, check, messages):
        for message in messages:
            self.add(check, "FAIL", message)

    @property
    def failed(self):
        return any(item["level"] == "FAIL" for item in self.items)


def _load_context(issue: Path, repo: Path):
    try:
        tc = _sibling("ticket_context")
        ac = _sibling("agents_config")
    except ImportError as exc:
        raise InputError("shared ticket_context/agents_config are required: %s" % exc)
    parsed = tc.parse_issue(issue)
    issue_id = parsed.get("frontmatter", {}).get("issue-id")
    if not issue_id:
        raise InputError("ticket has no issue-id")
    impl_dir = (issue.parent.parent / "impl" / issue_id).resolve()
    frozen = impl_dir / "ticket-context.json"
    context = tc.load_context(frozen) if frozen.is_file() else tc.create_context(issue, repo)
    root = _find_root(issue)
    config_value = context.get("config_path", "dev/agents-config.md")
    config_path = Path(config_value)
    if not config_path.is_absolute():
        candidate = repo / config_path
        config_path = candidate if candidate.is_file() else root / config_path
    config = ac.load(config_path)
    return tc, parsed, context, config, root, impl_dir


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_bytes_and_sha(path: Path):
    data = path.read_bytes()
    return data, hashlib.sha256(data).hexdigest()


def _cached_sha(path: Path, sha_cache=None, stat_res=None):
    st = stat_res if stat_res is not None else path.stat()
    if sha_cache is not None:
        key = (str(path), st.st_mtime_ns, st.st_size)
        cached = sha_cache.get(key)
        if cached is not None:
            return cached, st.st_size
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        sha_cache[key] = digest
        return digest, st.st_size
    return hashlib.sha256(path.read_bytes()).hexdigest(), st.st_size


def _canonical_hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _parse_json_bytes(raw: bytes, source):
    def no_duplicates(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise InputError("duplicate JSON key %s in %s" % (key, source))
            value[key] = item
        return value
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicates)
    except (UnicodeError, ValueError) as exc:
        raise InputError("cannot read JSON %s: %s" % (source, exc))


def _load_json(path: Path):
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise InputError("cannot read JSON %s: %s" % (path, exc))
    return _parse_json_bytes(raw, path)


def _load_json_and_sha(path: Path, sha_cache=None):
    try:
        st = path.stat()
        raw = path.read_bytes()
    except OSError as exc:
        raise InputError("cannot read JSON %s: %s" % (path, exc))
    digest = hashlib.sha256(raw).hexdigest()
    if sha_cache is not None:
        sha_cache[(str(path.resolve()), st.st_mtime_ns, st.st_size)] = digest
    return _parse_json_bytes(raw, path), digest


def _check_context_freshness(rep, issue, root, context):
    hashes = context.get("hashes") or {}
    paths = {"issue": issue}
    for key, field in (("spec", "spec_path"), ("config", "config_path")):
        value = context.get(field)
        if value:
            paths[key] = Path(value) if Path(value).is_absolute() else root / value
    for key, path in paths.items():
        try:
            actual = _sibling("ticket_context").issue_content_hash(path) if key == "issue" else _sha(path)
            if hashes.get(key) != actual:
                rep.add("context", "FAIL", "%s hash differs from frozen ticket context" % key)
        except OSError as exc:
            rep.add("context", "FAIL", "cannot hash frozen %s input: %s" % (key, exc))


def _all_paths(file):
    return [p for p in (file.get("old_path"), file["path"]) if p]


def _production_files(files, policy):
    scope = policy.get("scope")
    if isinstance(scope, dict) and "production-exclude" in scope:
        excluded = scope["production-exclude"]
    elif "production-exclude" in policy:
        excluded = policy["production-exclude"]
    else:
        excluded = DEFAULT_NON_PRODUCTION
    result = []
    for file in files:
        path = file["old_path"] if file["status"] == "D" and file.get("old_path") else file["path"]
        if not match_any(path, excluded):
            result.append(file)
    return result


def _check_scope_redlines(rep, files, context, policy, repo_level="B"):
    declared = context.get("declared_scope") or []
    if not declared:
        rep.add("scope", "FAIL", "frozen context declared_scope is empty")
    drift = []
    deny = []
    for file in files:
        for path in _all_paths(file):
            if not match_any(path, declared):
                drift.append(path)
            hit = match_any(path, policy.get("deny") or [])
            if hit:
                deny.append(path)
                rep.add("redline-deny", "FAIL", "%s (%s) hits deny glob %s; add/modify/delete/rename and registration are never exempt" % (path, file["status"], hit))
    unique_drift = sorted(set(drift))
    if unique_drift:
        # repo-level C allows up to 2 adjacent non-deny files as WARN for feature review;
        # higher-risk repos (or >=3 files) remain strict FAIL.
        level = "WARN" if (repo_level == "C" and len(unique_drift) <= 2 and not deny) else "FAIL"
        for path in unique_drift:
            rep.add("scope", level, "%s is outside declared-scope; drift registration cannot exempt it" % path)
    return unique_drift, sorted(set(deny))


def _safe_artifact(root: Path, relative: str):
    path = Path(relative)
    if not relative or path.is_absolute() or ".." in path.parts:
        raise InputError("artifact path must remain relative to impl dir: %s" % relative)
    cur = root
    for part in path.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if cur.is_symlink():
            raise InputError("artifact path must not traverse or point to symlink: %s" % relative)
    resolved = cur.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError:
        raise InputError("artifact escapes impl dir: %s" % relative)
    return resolved


def _check_aux_raw(rep, document, path, label, sha_cache=None):
    records = list(document.get("red_records", []))
    bug = document.get("bug_regression") or {}
    records += list(bug.get("revert", [])) + list(bug.get("restore", []))
    records += [bug[key] for key in ("red", "green") if bug.get(key)]
    verifier = _sibling("verify_issue") if records else None
    for record in records:
        raw = record.get("raw_log") or {}
        try:
            raw_path = _safe_artifact(path.parent, raw.get("path", ""))
            if not raw_path.is_file():
                rep.add("evidence-raw", "FAIL", "%s %s raw log missing/symlink/hash mismatch" % (label, record.get("id")))
                continue
            st = raw_path.stat()
            raw_bytes, digest = _read_bytes_and_sha(raw_path)
            if sha_cache is not None:
                sha_cache[(str(raw_path), st.st_mtime_ns, st.st_size)] = digest
            if digest != raw.get("sha256"):
                rep.add("evidence-raw", "FAIL", "%s %s raw log missing/symlink/hash mismatch" % (label, record.get("id")))
            else:
                rep.extend("evidence-raw", verifier.record_semantic_errors(record, raw_bytes))
        except (InputError, OSError) as exc:
            rep.add("evidence-raw", "FAIL", "%s %s raw log invalid: %s" % (label, record.get("id"), exc))


def _red_semantics(records):
    value = json.loads(json.dumps(records or [], ensure_ascii=False, sort_keys=True))
    for record in value:
        if isinstance(record.get("raw_log"), dict):
            record["raw_log"].pop("path", None)
    return value


def _bug_semantics(bug):
    """Compare immutable bug operations while allowing per-generation raw copies."""
    value = json.loads(json.dumps(bug or {}, ensure_ascii=False, sort_keys=True))
    records = list(value.get("revert", [])) + list(value.get("restore", []))
    records += [value[key] for key in ("red", "green") if value.get(key)]
    for record in records:
        if isinstance(record.get("raw_log"), dict):
            record["raw_log"].pop("path", None)
    return value


def _verification_generation(document):
    parts = Path(document.get("manifest", "")).parts
    return parts[1] if len(parts) == 3 and parts[0] == "raw" and parts[2] == MANIFEST_NAME else None


def _validate_manifest(rep, impl_dir: Path, issue_id: str, budget, tree, primary=None,
                       *, sha_cache=None, walk_info=None, root_docs=None, evidence_bytes=None):
    raw_root = impl_dir / "raw"
    if walk_info is not None:
        if walk_info["raw_root_symlink"]:
            rep.add("artifact-raw", "FAIL", "raw root must not be a symlink")
        paths = walk_info["manifest_paths"]
    else:
        if raw_root.is_symlink():
            rep.add("artifact-raw", "FAIL", "raw root must not be a symlink")
        paths = sorted(raw_root.glob("*/" + MANIFEST_NAME)) if (raw_root.is_dir() and not raw_root.is_symlink()) else []
    if not paths:
        rep.add("artifact-manifest", "FAIL", "no generation artifact-generation-manifest.json found")
        return
    schema = _sibling("json_schema")
    schema_path = Path(__file__).resolve().parent.parent / "references" / "artifact-generation.schema.json"
    indexed = {}
    manifests = {}
    currents = []
    max_mb = int(budget.get("artifact-manifest-max-mb", 5))
    for path in paths:
        if path.is_symlink() or path.stat().st_size > max_mb * 1024 * 1024:
            rep.add("artifact-manifest", "FAIL", "manifest symlink/budget violation: %s" % path)
            continue
        try:
            manifest = _load_json(path)
            schema_errors = schema.load_validate(schema_path, manifest)
            if schema_errors:
                rep.extend("artifact-manifest", schema_errors)
                continue
        except (InputError, ValueError, OSError) as exc:
            rep.add("artifact-manifest", "FAIL", "manifest invalid: %s" % exc)
            continue
        generation = manifest.get("generation")
        if generation in manifests:
            rep.add("artifact-manifest", "FAIL", "duplicate generation: %s" % generation)
        manifests[generation] = (path, manifest)
        if manifest.get("subject") != issue_id or manifest.get("candidate_tree") is None:
            rep.add("artifact-manifest", "FAIL", "manifest subject/tree mismatch: %s" % generation)
        if manifest.get("status") == "current":
            currents.append((path, manifest))
        seen = set()
        entries = manifest.get("artifacts")
        if not isinstance(entries, list):
            rep.add("artifact-manifest", "FAIL", "manifest artifacts must be a list: %s" % generation)
            continue
        for entry in entries:
            relative = entry.get("path")
            if relative in seen:
                rep.add("artifact-manifest", "FAIL", "duplicate manifest path: %s" % relative)
                continue
            seen.add(relative)
            try:
                artifact = _safe_artifact(path.parent, relative)
                if not artifact.is_file():
                    rep.add("artifact-manifest", "FAIL", "manifest artifact missing/symlink: %s" % relative)
                    continue
                digest, size = _cached_sha(artifact, sha_cache=sha_cache)
                if digest != entry.get("sha256") or size != entry.get("size"):
                    rep.add("artifact-manifest", "FAIL", "manifest artifact hash/size mismatch: %s" % relative)
                absolute = artifact.resolve()
                if absolute in indexed and indexed[absolute] != entry:
                    rep.add("artifact-manifest", "FAIL", "conflicting generation entries for %s" % artifact)
                indexed[absolute] = entry
            except (InputError, OSError) as exc:
                rep.add("artifact-manifest", "FAIL", str(exc))
    if len(currents) != 1:
        rep.add("artifact-manifest", "FAIL", "exactly one current generation is required")
    elif primary is not None:
        path, current = currents[0]
        if current.get("generation") != _verification_generation(primary):
            for runner in ("implementer", "supervisor"):
                candidate_path = impl_dir / ("verification-%s.json" % runner)
                if candidate_path.is_file():
                    candidate = _load_json(candidate_path)
                    if (isinstance(candidate, dict)
                            and _verification_generation(candidate) == current.get("generation")
                            and candidate.get("tree") == tree):
                        primary = candidate
                        break
        expected_relative = "raw/%s/%s" % (_verification_generation(primary), MANIFEST_NAME)
        if (primary.get("manifest") != expected_relative
                or current.get("generation") != _verification_generation(primary)
                or current.get("candidate_tree") != tree):
            rep.add("artifact-manifest", "FAIL", "primary manifest generation/candidate_tree is stale")
        archived_name = "verification-%s.json" % primary.get("runner")
        archived = path.parent / archived_name
        try:
            if _load_json(archived) != primary:
                rep.add("artifact-manifest", "FAIL", "archived primary verification differs from current root copy")
        except (InputError, OSError) as exc:
            rep.add("artifact-manifest", "FAIL", "archived primary verification missing: %s" % exc)
        evidence_name = "evidence-%s.md" % issue_id
        try:
            root_ev_bytes = evidence_bytes if evidence_bytes is not None else (impl_dir / evidence_name).read_bytes()
            if (path.parent / evidence_name).read_bytes() != root_ev_bytes:
                rep.add("artifact-manifest", "FAIL", "archived evidence rendering differs from current root copy")
            for name in ("verification-red.json", "bug-regression.json"):
                root_copy = impl_dir / name
                if root_copy.is_file():
                    root_val = (root_docs or {}).get(name)
                    if root_val is None:
                        root_val = _load_json(root_copy)
                    if _load_json(path.parent / name) != root_val:
                        rep.add("artifact-manifest", "FAIL", "archived auxiliary evidence differs: %s" % name)
        except (InputError, OSError) as exc:
            rep.add("artifact-manifest", "FAIL", "archived evidence missing/unreadable: %s" % exc)
        supersedes = current.get("supersedes")
        if supersedes:
            previous = manifests.get(supersedes)
            if previous is None or previous[1].get("status") != "superseded":
                rep.add("artifact-manifest", "FAIL", "current supersedes chain is broken")
    if walk_info is not None:
        for linked_dir in walk_info["raw_dir_symlinks"]:
            rep.add("artifact-raw", "FAIL", "raw directory symlink is forbidden: %s" % linked_dir)
        for linked_file in walk_info["raw_file_symlinks"]:
            rep.add("artifact-raw", "FAIL", "raw file symlink is forbidden: %s" % linked_file)
        for artifact in walk_info["raw_regular_files"]:
            if artifact.resolve() not in indexed:
                rep.add("artifact-raw", "FAIL", "raw file is not manifest-indexed by any generation: %s" % artifact)
    else:
        if raw_root.is_dir() and not raw_root.is_symlink():
            for directory, dirs, names in os.walk(str(raw_root), followlinks=False):
                linked = [name for name in dirs if (Path(directory) / name).is_symlink()]
                dirs[:] = [name for name in dirs if name not in linked]
                for name in linked:
                    rep.add("artifact-raw", "FAIL", "raw directory symlink is forbidden: %s" % (Path(directory) / name))
                for name in names:
                    artifact = Path(directory) / name
                    if name == MANIFEST_NAME:
                        continue
                    if artifact.is_symlink():
                        rep.add("artifact-raw", "FAIL", "raw file symlink is forbidden: %s" % artifact)
                    elif artifact.resolve() not in indexed:
                        rep.add("artifact-raw", "FAIL", "raw file is not manifest-indexed by any generation: %s" % artifact)


def _validate_verification(rep, impl_dir, repo, context, issue_id, runner, require_fast=True,
                           *, expected_tasks=None, head_tree=None, sha_cache=None):
    path = impl_dir / ("verification-%s.json" % runner)
    if not path.is_file():
        rep.add("evidence", "FAIL", "verification JSON missing: %s" % path.name)
        return None, None
    try:
        document, digest = _load_json_and_sha(path, sha_cache=sha_cache)
        verifier = _sibling("verify_issue")
        errors = verifier.validate_verification(
            document, path, repo, expected_runner=runner,
            expected_issue=issue_id, require_fast=require_fast,
            expected_tasks=expected_tasks, head_tree=head_tree,
        )
        rep.extend("evidence-%s" % runner, errors)
        if not isinstance(document, dict):
            return None, digest
        if document.get("base") != context["base"]:
            rep.add("evidence-%s" % runner, "FAIL", "verification base differs from frozen context")
        _check_aux_raw(rep, document, path, runner, sha_cache=sha_cache)
        return document, digest
    except (InputError, ImportError, ValueError, OSError) as exc:
        rep.add("evidence-%s" % runner, "FAIL", "verification validation failed: %s" % exc)
        return None, None


def _is_ancestor(repo: Path, older: str, newer: str) -> bool:
    result = subprocess.run(
        ["git", "-c", "core.quotepath=off", "-C", str(repo), "merge-base", "--is-ancestor", older, newer],
        capture_output=True, text=True, check=False,
    )
    return result.returncode == 0


def _validate_red(rep, impl_dir, added_tests, repo, base, *, issue_id=None, head="HEAD", sha_cache=None):
    if not added_tests:
        return None
    path = impl_dir / "verification-red.json"
    if not path.is_file():
        rep.add("test-change", "FAIL", "added tests lack verify_issue red structured record: %s" % ", ".join(added_tests))
        return None
    try:
        document = _load_json(path)
        schema = _sibling("json_schema")
        schema_path = Path(__file__).resolve().parent.parent / "references" / "verification.schema.json"
        schema_errors = schema.load_validate(schema_path, document)
        if schema_errors:
            rep.extend("test-change", schema_errors)
            return None
        if issue_id is not None and document.get("issue") != issue_id:
            rep.add("test-change", "FAIL", "red verification issue %r differs from ticket %s" % (
                document.get("issue"), issue_id))
        if document.get("base") != base:
            rep.add("test-change", "FAIL", "red verification base %r differs from frozen context base %s" % (
                document.get("base"), base))
        records = document.get("red_records", [])
        _check_aux_raw(rep, document, path, "red", sha_cache=sha_cache)
        for test in added_tests:
            matches = [r for r in records if test in r.get("test_paths", [])]
            if not matches:
                rep.add("test-change", "FAIL", "no red record maps added test %s" % test)
            for record in matches:
                if not (record.get("kind") == "red" and record.get("pass") is True
                        and record.get("started") is True and not record.get("timed_out")
                        and record.get("actual_exit") not in (None, 0)
                        and record.get("output_matched") is True):
                    rep.add("test-change", "FAIL", "red record is not a completed assertion failure: %s" % test)
                try:
                    red_head = record["head"]
                    git(repo, "cat-file", "-e", red_head + "^{commit}")
                    if not _is_ancestor(repo, base, red_head) or not _is_ancestor(repo, red_head, head):
                        rep.add("test-change", "FAIL",
                                "red record commit %s is not in frozen base..HEAD history for %s" % (red_head, test))
                except (InputError, KeyError) as exc:
                    rep.add("test-change", "FAIL", "red record Git commit invalid for %s: %s" % (test, exc))
        return document
    except (InputError, ImportError, ValueError, OSError) as exc:
        rep.add("test-change", "FAIL", "invalid red verification: %s" % exc)
        return None


def _test_mappings(log_text):
    mappings = []
    for match in re.finditer(r"```json\s*\n(.*?)\n```", log_text, re.S):
        try:
            value = json.loads(match.group(1))
        except ValueError as exc:
            raise InputError("invalid JSON test-change mapping: %s" % exc)
        entries = value.get("test-changes", value.get("test_changes")) if isinstance(value, dict) else None
        if entries is not None:
            if not isinstance(entries, list):
                raise InputError("test-changes mapping must be a list")
            mappings.extend(entries)
    return mappings


def _slug(text):
    value = re.sub(r"[^\w\- \u4e00-\u9fff]", "", text.strip().lower(), flags=re.UNICODE)
    return re.sub(r"\s", "-", value)


def _valid_spec_anchor(anchor, context, root, heading_cache=None):
    if not isinstance(anchor, str) or "#" not in anchor:
        return False
    path, fragment = anchor.split("#", 1)
    if path != context.get("spec_path") or not fragment:
        return False
    cache_key = str((root / path).resolve())
    valid_fragments = heading_cache.get(cache_key) if heading_cache is not None else None
    if valid_fragments is None:
        try:
            text = (root / path).read_text(encoding="utf-8")
        except OSError:
            return False
        valid_fragments = set()
        for line in text.splitlines():
            if line.startswith("#"):
                heading = re.sub(r"^#+\s*", "", line).strip()
                valid_fragments.add(heading)
                valid_fragments.add(_slug(heading))
        if heading_cache is not None:
            heading_cache[cache_key] = valid_fragments
    return fragment in valid_fragments


def _validate_test_mappings(rep, paths, mappings, context, root, *, require_all=False):
    real_dod = {item["id"] for item in context["dod"]}
    pending = []
    heading_cache = {}
    for path in paths:
        matches = [m for m in mappings if isinstance(m, dict) and m.get("path") == path]
        if not matches:
            pending.append(path)
            continue
        if len(matches) != 1:
            rep.add("test-change", "FAIL", "existing test has duplicate structured mappings: %s" % path)
            continue
        mapping = matches[0]
        dod_id = mapping.get("dod_id", mapping.get("dod-id"))
        anchor = mapping.get("spec_anchor", mapping.get("spec-anchor"))
        conflict = mapping.get("conflict", mapping.get("conflict_explanation"))
        scope = mapping.get("scope")
        if dod_id not in real_dod:
            rep.add("test-change", "FAIL", "%s mapping does not reference a real DoD ID" % path)
        if not _valid_spec_anchor(anchor, context, root, heading_cache=heading_cache):
            rep.add("test-change", "FAIL", "%s mapping lacks a real frozen spec anchor" % path)
        if not isinstance(conflict, str) or not conflict.strip():
            rep.add("test-change", "FAIL", "%s mapping lacks conflict explanation" % path)
        scope_valid = ((isinstance(scope, str) and bool(scope.strip()))
                       or (isinstance(scope, list) and bool(scope)
                           and all(isinstance(item, str) and item.strip() for item in scope)))
        if not scope_valid:
            rep.add("test-change", "FAIL", "%s mapping lacks behavioral scope" % path)
        pending.append(path)
    return pending


def _check_test_changes(rep, files, policy, context, repo, impl_dir, root, log_text, head="HEAD",
                        *, issue_id=None, sha_cache=None):
    th = _sibling("test_hygiene")
    gov = th.governance_policy(policy)
    quarantine_file = gov.get("quarantine-file")
    if quarantine_file and any(f["path"] == quarantine_file or f.get("old_path") == quarantine_file for f in files):
        max_age = int(policy.get("quarantine-max-age-days", 14))
        for item in th.check_quarantine_diff(repo, context["base"], head, quarantine_file, max_age):
            rep.add(item["check"], item["level"], item["msg"])

    if gov.get("mode") == "semantic-tiered":
        spec_entries = None
        spec_rel = context.get("spec_path")
        if spec_rel:
            spec_path = Path(spec_rel) if Path(spec_rel).is_absolute() else root / spec_rel
            if spec_path.is_file():
                try:
                    _, spec_entries = _sibling("spec_tree").parse_tree_from_spec(spec_path)
                except Exception:
                    spec_entries = None
        classified = th.classify_test_changes(repo, context["base"], head, files, policy, spec_entries=spec_entries)
        red_targets = list(classified["added"])
        if gov.get("require-red-on-append", True):
            red_targets = sorted(set(red_targets) | set(classified["appended"]))
        red_doc = _validate_red(rep, impl_dir, red_targets, repo, context["base"],
                                issue_id=issue_id, head=head, sha_cache=sha_cache)
        for item in classified["items"]:
            rep.add(item["check"], item["level"], item["msg"])
        review_queue = classified["review_queue"]
        if review_queue:
            try:
                mappings = _test_mappings(log_text)
            except InputError as exc:
                rep.add("test-change", "FAIL", str(exc))
                return classified["changed"], classified["disposition"], classified["metrics"], red_doc
            pending = _validate_test_mappings(rep, review_queue, mappings, context, root)
            if pending:
                rep.add("test-change", "REVIEW", "existing test changes queued for feature review: %s" % ", ".join(pending))
        return classified["changed"], classified["disposition"], classified["metrics"], red_doc

    changed = [f for f in files if match_any(f["path"], policy.get("test-change") or TEST_PATTERNS)
               or (f.get("old_path") and match_any(f["old_path"], policy.get("test-change") or TEST_PATTERNS))]
    added = sorted(f["path"] for f in changed if f["status"] == "A")
    red_doc = _validate_red(rep, impl_dir, added, repo, context["base"],
                            issue_id=issue_id, head=head, sha_cache=sha_cache)
    existing = [f for f in changed if f["status"] != "A"]
    if not existing:
        return changed, [], {}, red_doc
    try:
        mappings = _test_mappings(log_text)
    except InputError as exc:
        rep.add("test-change", "FAIL", str(exc))
        return changed, [], {}, red_doc
    non_deleted = []
    for file in existing:
        path = file["path"]
        if file["status"] == "D":
            rep.add("test-change", "FAIL", "existing test deletion is denied by default: %s" % path)
            continue
        non_deleted.append(path)
    pending = _validate_test_mappings(rep, non_deleted, mappings, context, root)
    if pending:
        rep.add("test-change", "REVIEW", "existing test changes queued for feature review: %s" % ", ".join(pending))
    return changed, [], {}, red_doc


def _run_generator(rep, repo, head, tree, entry, changed_paths):
    ident = entry.get("id")
    pattern = entry.get("glob")
    command = entry.get("generator")
    if not all(isinstance(v, str) and v.strip() for v in (ident, pattern, command)):
        rep.add("generated-refresh", "FAIL", "each entry requires non-empty id/glob/generator")
        return
    before_status = git(repo, "status", "--porcelain=v1", "--untracked-files=no")
    with tempfile.TemporaryDirectory(prefix="process-generated-") as temp:
        worktree = Path(temp) / "worktree"
        try:
            git(repo, "worktree", "add", "--detach", str(worktree), head)
            result = subprocess.run(command, cwd=str(worktree), shell=True, capture_output=True,
                                    text=True, timeout=120)
            output = (result.stdout + result.stderr).strip()
            if result.returncode:
                rep.add("generated-refresh", "FAIL", "%s generator exit=%s: %s" % (ident, result.returncode, output[-500:]))
                return
            touched = [p for p in git(worktree, "diff", "--name-only", "HEAD", "--").splitlines() if p]
            touched += [p for p in git(worktree, "ls-files", "--others", "--exclude-standard").splitlines() if p]
            outside = sorted(set(p for p in touched if not match_any(p, [pattern])))
            if outside:
                rep.add("generated-refresh", "FAIL", "%s generator wrote outside output glob: %s" % (ident, ", ".join(outside)))
            git(worktree, "add", "-A")
            actual_tree = git(worktree, "write-tree").strip()
            if actual_tree != tree:
                rep.add("generated-refresh", "FAIL", "%s generator does not reproduce exact HEAD tree" % ident)
        except subprocess.TimeoutExpired:
            rep.add("generated-refresh", "FAIL", "%s generator timed out" % ident)
        except (InputError, OSError) as exc:
            rep.add("generated-refresh", "FAIL", "%s generator failed to start/worktree: %s" % (ident, exc))
        finally:
            if worktree.exists():
                git(repo, "worktree", "remove", "--force", str(worktree))
    try:
        after_head, after_tree = _head_tree(repo)
        after_status = git(repo, "status", "--porcelain=v1", "--untracked-files=no")
        if (after_head, after_tree, after_status) != (head, tree, before_status):
            rep.add("generated-refresh", "FAIL", "%s changed the ticket worktree/HEAD/tree" % ident)
    except InputError as exc:
        rep.add("generated-refresh", "FAIL", str(exc))


def _check_generated(rep, repo, files, policy, head, tree):
    entries = policy.get("generated-refresh") or []
    ids = [entry.get("id") for entry in entries if isinstance(entry, dict)]
    commands = [entry.get("generator") for entry in entries if isinstance(entry, dict)]
    if (len(ids) != len(entries) or len(set(ids)) != len(ids)
            or any(not isinstance(value, str) or not value.strip() for value in ids)):
        rep.add("generated-refresh", "FAIL", "generated-refresh IDs must be present and unique")
    if (len(commands) != len(entries) or len(set(commands)) != len(commands)
            or any(not isinstance(value, str) or not value.strip() for value in commands)):
        rep.add("generated-refresh", "FAIL", "each generated-refresh entry must have a unique generator command")
    paths = sorted({p for file in files for p in _all_paths(file)})
    for entry in entries:
        if isinstance(entry, dict) and any(match_any(path, [entry.get("glob", "")]) for path in paths):
            _run_generator(rep, repo, head, tree, entry, paths)


def _check_worktree_dev(rep, repo, root):
    if not (repo / ".git").is_file():
        return
    main_dev = root / "dev"
    entry = repo / "dev"
    if not entry.is_symlink():
        rep.add("worktree-dev", "FAIL", "ticket worktree dev must be a symlink to main workspace dev")
        return
    try:
        if not entry.resolve(strict=True).is_dir() or entry.resolve(strict=True) != main_dev.resolve(strict=True):
            rep.add("worktree-dev", "FAIL", "worktree dev symlink resolves to wrong target")
    except (OSError, RuntimeError) as exc:
        rep.add("worktree-dev", "FAIL", "worktree dev symlink is broken: %s" % exc)


def _walk_impl_dir(rep, impl_dir: Path):
    """Single-pass os.walk over impl_dir collecting size budget, symlinks, and raw manifest/files."""
    impl_resolved = impl_dir.resolve()
    raw_root = impl_dir / "raw"
    raw_root_symlink = raw_root.is_symlink()
    manifest_paths = []
    raw_dir_symlinks = []
    raw_file_symlinks = []
    raw_regular_files = []
    total = 0
    for directory, dirs, names in os.walk(str(impl_dir), followlinks=False):
        dir_path = Path(directory)
        try:
            rel_dir = dir_path.relative_to(impl_dir)
        except ValueError:
            rel_dir = Path()
        in_raw = bool(rel_dir.parts) and rel_dir.parts[0] == "raw"
        kept_dirs = []
        for d in sorted(dirs):
            sub = dir_path / d
            if sub.is_symlink():
                if in_raw:
                    raw_dir_symlinks.append(sub)
                elif rel_dir == Path() and d == "raw":
                    # Handled via raw_root_symlink.
                    pass
                else:
                    try:
                        sub.resolve(strict=True).relative_to(impl_resolved)
                    except (ValueError, OSError):
                        rep.add("artifact-budget", "FAIL", "impl directory symlink escapes impl dir: %s" % sub)
            else:
                kept_dirs.append(d)
        dirs[:] = kept_dirs
        for name in sorted(names):
            path = dir_path / name
            try:
                if path.is_symlink():
                    if in_raw:
                        raw_file_symlinks.append(path)
                    try:
                        path.resolve(strict=True).relative_to(impl_resolved)
                    except (ValueError, OSError):
                        rep.add("artifact-budget", "FAIL", "impl artifact symlink escapes impl dir: %s" % path)
                        continue
                total += path.stat().st_size
                if in_raw and not path.is_symlink():
                    if name == MANIFEST_NAME and len(rel_dir.parts) == 2:
                        manifest_paths.append(path)
                    elif name != MANIFEST_NAME:
                        raw_regular_files.append(path)
            except OSError as exc:
                rep.add("artifact-budget", "FAIL", "cannot stat artifact %s: %s" % (path, exc))
    return {
        "total_bytes": total,
        "raw_root_symlink": raw_root_symlink,
        "manifest_paths": sorted(manifest_paths),
        "raw_dir_symlinks": raw_dir_symlinks,
        "raw_file_symlinks": raw_file_symlinks,
        "raw_regular_files": raw_regular_files,
    }


def _check_budget(rep, impl_dir, issue_id, budget, *, log_text=None, walk_info=None):
    # Only enforce line budget on hand-written impl-log; auto-generated evidence-*.md
    # should never self-fail when a ticket has several DoD or red records.
    log_path = impl_dir / ("impl-log-%s.md" % issue_id)
    maximum_lines = int(budget.get("impl-log-max-lines", 120))
    if log_text is not None:
        lines = len(log_text.splitlines())
        if lines > maximum_lines:
            rep.add("artifact-budget", "FAIL", "impl-log lines %s > %s" % (lines, maximum_lines))
    elif not log_path.is_file():
        rep.add("artifact-budget", "FAIL", "impl-log missing: %s" % log_path.name)
    else:
        try:
            lines = len(log_path.read_text(encoding="utf-8").splitlines())
            if lines > maximum_lines:
                rep.add("artifact-budget", "FAIL", "impl-log lines %s > %s" % (lines, maximum_lines))
        except OSError as exc:
            rep.add("artifact-budget", "FAIL", "cannot read impl-log: %s" % exc)
    info = walk_info if walk_info is not None else _walk_impl_dir(rep, impl_dir)
    total = info["total_bytes"]
    maximum = int(budget.get("impl-dir-max-mb", 20)) * 1024 * 1024
    if total > maximum:
        rep.add("artifact-budget", "FAIL", "impl directory bytes %s > %s" % (total, maximum))
    return total


def _table_rows(section):
    rows = []
    for line in section.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if cells and all(set(cell) <= set("-: ") for cell in cells):
            continue
        rows.append(cells)
    return rows[1:] if rows else []


def _placeholder(value):
    return not value or value.strip() in {"无", "…", "-", "N/A"} or "<" in value or "待核" in value


def _resolve_evidence_file(impl_dir: Path, name: str, extra_dirs=None,
                           *, strict_supervisor: bool = False) -> Optional[Path]:
    candidates = []
    for extra in (extra_dirs or ()):
        candidates.append(Path(extra) / name)
    if not (strict_supervisor and name == "verification-supervisor.json"):
        candidates.append(impl_dir / name)
        # Backwards-compatible fallback when caller did not provide exact candidate-bound
        # supervisor directories: search campaign integration/raw/<gen>/<issue_id>/.
        if extra_dirs is None and name == "verification-supervisor.json" and impl_dir.parent.name == "impl":
            integ_raw = impl_dir.parent.parent / "integration" / "raw"
            if integ_raw.is_dir():
                for match in sorted(integ_raw.glob("*/%s/%s" % (impl_dir.name, name)), reverse=True):
                    candidates.append(match)
            integ_rounds = impl_dir.parent.parent / "integration"
            if integ_rounds.is_dir():
                for match in sorted(integ_rounds.glob("*/raw/*/%s/%s" % (impl_dir.name, name)), reverse=True):
                    candidates.append(match)
    for path in candidates:
        if path.is_file() and not path.is_symlink():
            return path
    return None


def _evidence_pointer_problem(text, repo, impl_dir, extra_dirs=None,
                              *, strict_supervisor: bool = False):
    code = re.search(r"[A-Za-z0-9_./-]+\.[A-Za-z0-9]+:[A-Za-z_][\w.<>-]*", text)
    test = re.search(
        r"(?:^|[\s`（(,，;；])("
        r"(?:tests?/|[^\s`（(,，;；]+/(?:tests?|__tests__)/"
        r"|[^\s`（(,，;；]*test_[^\s`（(,，;；]+"
        r"|[^\s`（(,，;；]+(?:_test|\.(?:test|spec))\.[A-Za-z0-9_]+"
        r")[^\s`|,，;；]*)",
        text,
    )
    evidence = re.search(r"(?:verification-(?:implementer|supervisor)\.json|evidence-[\w-]+\.md)(?:#[\w:.-]+)?", text)
    if not (code and test and evidence):
        return "missing code + test + verification evidence pointers"
    code_path = code.group(0).split(":", 1)[0]
    test_path = test.group(1).strip("`.),，；;）").split("::", 1)[0].strip("`.),，；;）")
    for path in (code_path, test_path):
        if Path(path).is_absolute() or ".." in Path(path).parts:
            return "evidence source path escapes repository: %s" % path
        try:
            git(repo, "cat-file", "-e", "HEAD:%s" % path)
        except InputError:
            return "evidence source path is absent at HEAD: %s" % path
    reference = evidence.group(0)
    name, _, fragment = reference.partition("#")
    path = _resolve_evidence_file(impl_dir, name, extra_dirs=extra_dirs,
                                  strict_supervisor=strict_supervisor)
    if path is None:
        return "evidence artifact is missing: %s" % name
    if fragment and name.startswith("verification-"):
        try:
            document = _load_json(path)
        except InputError as exc:
            return str(exc)
        ids = {record.get("id") for record in document.get("records", [])}
        ids.update(record.get("id") for record in document.get("red_records", []))
        if fragment not in ids:
            return "verification evidence fragment is absent: %s" % reference
    return None


def _check_human_decisions(rep, root, context, issue_id):
    try:
        module = _sibling("human_decision")
        feature = _sibling("artifact_scope").scope_key(root / context["feature_dir"])
        active = module.active_for_issue(root, feature, issue_id)
        if active:
            rep.add("human-decision", "FAIL", "active human decision package blocks close")
    except Exception as exc:
        # Decision storage is external to this aggregator; any read/conflict/schema
        # error means close cannot prove that no active package exists.
        rep.add("human-decision", "FAIL", "cannot prove absence of active human decisions: %s" % exc)


def run(args):
    issue = Path(args.issue).resolve()
    repo = _repo_root(Path(args.repo).resolve())
    if not issue.is_file():
        raise InputError("ticket file does not exist: %s" % issue)
    tc, parsed, context, config, root, impl_dir = _load_context(issue, repo)
    issue_id = parsed["frontmatter"]["issue-id"]
    if context.get("issue_id") != issue_id:
        raise InputError("frozen context issue_id mismatch")
    head, tree = _head_tree(repo)
    target = context.get("target_branch")
    if not target:
        raise InputError("frozen context lacks target_branch")
    target_commit = git(repo, "rev-parse", "--verify", target + "^{commit}").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", target_commit):
        raise InputError("target branch did not resolve to exact commit")
    base = context.get("base")
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}", base):
        raise InputError("frozen context base must be a full commit")
    git(repo, "cat-file", "-e", base + "^{commit}")
    rep = Report()
    _check_context_freshness(rep, issue, root, context)
    files = changed_files(repo, base, head)
    if not files:
        rep.add("diff", "FAIL", "frozen base..HEAD diff is empty")
    status = git(repo, "status", "--porcelain=v1", "--untracked-files=no")
    if status:
        rep.add("worktree-clean", "FAIL", "tracked worktree changes are forbidden during process check")
    untracked = [p for p in git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0") if p]
    source = [p for p in untracked if Path(p).suffix.lower() in SOURCE_SUFFIXES]
    if source:
        rep.add("worktree-clean", "FAIL", "unignored untracked source: %s" % ", ".join(source))
    policy = config["verify-policy"]
    repo_level = str(config.get("repo-level") or "B").upper()
    drift, deny = _check_scope_redlines(rep, files, context, policy, repo_level=repo_level)
    production = _production_files(files, policy)
    production_files = len(production)
    production_loc = sum(file["added"] + file["deleted"] for file in production)
    max_files = int(policy.get("ticket-max-files", 10))
    max_loc = int(policy.get("ticket-max-loc", 400))
    if production_files > max_files:
        rep.add("ticket-size", "WARN", "production files %s > %s (advisory; consider splitting)" % (production_files, max_files))
    if production_loc > max_loc:
        rep.add("ticket-size", "WARN", "production LOC %s > %s (advisory; consider splitting)" % (production_loc, max_loc))

    log_path = impl_dir / ("impl-log-%s.md" % issue_id)
    log_loaded = None
    try:
        log_text = log_path.read_text(encoding="utf-8")
        log_loaded = log_text
        if not log_text.strip():
            rep.add("impl-log", "FAIL", "impl-log is empty: %s" % log_path.name)
    except OSError:
        log_text = ""
        rep.add("impl-log", "FAIL", "impl-log missing: %s" % log_path.name)

    integration = _integration_ticket(issue, issue_id, tc.parse_issue)

    sha_cache = {}
    verifier = _sibling("verify_issue")
    try:
        expected_tasks = verifier.verification_tasks(parsed, context, config, root)
    except (ValueError, OSError):
        expected_tasks = None

    implementer, verif_sha = _validate_verification(
        rep, impl_dir, repo, context, issue_id, "implementer",
        expected_tasks=expected_tasks, head_tree=(head, tree), sha_cache=sha_cache,
    )
    primary = implementer
    evidence_bytes = None
    if primary is not None:
        try:
            evidence_path = impl_dir / ("evidence-%s.md" % issue_id)
            expected = verifier.render_evidence(primary, issue_id)
            if not evidence_path.is_file():
                rep.add("evidence-rendering", "FAIL", "evidence Markdown is not deterministic rendering of current verification JSON")
            else:
                evidence_bytes = evidence_path.read_bytes()
                if evidence_bytes.decode("utf-8", errors="replace") != expected:
                    rep.add("evidence-rendering", "FAIL", "evidence Markdown is not deterministic rendering of current verification JSON")
        except (ImportError, OSError) as exc:
            rep.add("evidence-rendering", "FAIL", "cannot validate evidence rendering: %s" % exc)

    _, test_disposition, test_metrics, red_document = _check_test_changes(
        rep, files, policy, context, repo, impl_dir, root, log_text, head=head,
        issue_id=issue_id, sha_cache=sha_cache,
    )
    root_docs = {}
    red_path = impl_dir / "verification-red.json"
    if red_path.is_file():
        try:
            if red_document is None:
                red_document = _load_json(red_path)
            if isinstance(red_document, dict):
                root_docs["verification-red.json"] = red_document
                if implementer is not None and _red_semantics(implementer.get("red_records", [])) != _red_semantics(red_document.get("red_records", [])):
                    rep.add("test-change", "FAIL", "implementer verification does not bind current red records")
            else:
                rep.add("test-change", "FAIL", "verification-red.json must be a JSON object")
        except InputError as exc:
            rep.add("test-change", "FAIL", str(exc))

    bug_doc = None
    if parsed.get("frontmatter", {}).get("type") == "bug":
        bug_path = impl_dir / "bug-regression.json"
        if not bug_path.is_file():
            rep.add("bug-regression", "FAIL", "bug ticket lacks structured bug-regression.json")
        else:
            try:
                bug_doc = _load_json(bug_path)
                if isinstance(bug_doc, dict):
                    root_docs["bug-regression.json"] = bug_doc
                rep.extend("bug-regression", verifier.validate_verification(
                    bug_doc, bug_path, repo, expected_issue=issue_id, require_fast=False,
                    head_tree=(head, tree)))
                if isinstance(bug_doc, dict):
                    bug = bug_doc.get("bug_regression") or {}
                    if not bug.get("pass") or not bug.get("revert") or not bug.get("restore"):
                        rep.add("bug-regression", "FAIL", "structured revert/red/restore/green proof is incomplete")
                    if not (implementer or {}).get("bug_regression"):
                        rep.add("bug-regression", "FAIL", "implementer verification does not bind bug regression proof")
                    elif _bug_semantics(implementer["bug_regression"]) != _bug_semantics(bug_doc.get("bug_regression")):
                        rep.add("bug-regression", "FAIL", "implementer bug regression proof differs from bug-regression.json")
            except (InputError, ImportError, ValueError, OSError) as exc:
                rep.add("bug-regression", "FAIL", "bug regression proof invalid: %s" % exc)

    _check_generated(rep, repo, files, policy, head, tree)
    _check_worktree_dev(rep, repo, root)
    budget = config.get("artifact-budget") or {}
    walk_info = _walk_impl_dir(rep, impl_dir) if impl_dir.is_dir() else None
    _check_budget(rep, impl_dir, issue_id, budget, log_text=log_loaded, walk_info=walk_info)
    _validate_manifest(
        rep, impl_dir, issue_id, budget, tree, primary,
        sha_cache=sha_cache, walk_info=walk_info, root_docs=root_docs, evidence_bytes=evidence_bytes,
    )

    _check_human_decisions(rep, root, context, issue_id)

    if verif_sha is None:
        verif_path = impl_dir / "verification-implementer.json"
        verif_sha = _sha(verif_path) if verif_path.is_file() else None
    meta = {
        "issue": issue_id, "phase": "ticket", "target-branch": target,
        "target-commit": target_commit, "base": base, "head": head, "tree": tree,
        "production-files": production_files, "production-loc": production_loc,
        "ticket-max-files": max_files, "ticket-max-loc": max_loc,
        "integration-ticket": integration, "out-of-scope": drift, "deny-hits": deny,
        "changed-files": files,
        "context-digest": context.get("gate2_context_digest"),
        "verification-sha256": verif_sha,
        "test-disposition": test_disposition,
        "test-metrics": test_metrics,
    }
    return rep, meta


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="read-only v2 ticket process policy aggregation")
    parser.add_argument("--issue", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--phase", choices=("ticket",), default="ticket")
    parser.add_argument("--json", dest="json_out")
    args = parser.parse_args(argv)
    try:
        rep, meta = run(args)
    except (InputError, ImportError, ValueError, OSError, subprocess.SubprocessError) as exc:
        print("process-check: input error: %s" % exc, file=sys.stderr)
        return 2
    verdict = "FAIL" if rep.failed else "PASS"
    print("process-check %s phase=%s %s tree=%s -> %s" % (
        meta["issue"], meta["phase"], meta["head"], meta["tree"], verdict))
    print("  production files %s/%s; LOC %s/%s; integration=%s" % (
        meta["production-files"], meta["ticket-max-files"], meta["production-loc"],
        meta["ticket-max-loc"], meta["integration-ticket"]))
    for item in rep.items:
        print("  [%s] %s: %s" % (item["level"], item["check"], item["msg"]))
    if args.json_out:
        output = Path(args.json_out)
        output.parent.mkdir(parents=True, exist_ok=True)
        payload = {"verdict": verdict, "pass": not rep.failed, "meta": meta, **meta, "items": rep.items}
        output.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 1 if rep.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
