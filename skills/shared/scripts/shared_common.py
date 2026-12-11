#!/usr/bin/env python3
"""Shared lightweight utilities for agent-dev scripts (zero third-party deps).

Consolidates common git execution, strict JSON parsing, SHA256 helpers,
UTC timestamps, atomic file writes, and compact CLI output formatting.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

DEFAULT_GIT_TIMEOUT = 60.0


class CommonError(RuntimeError):
    """Generic helper error."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_canonical(data: Any) -> str:
    return sha256_text(canonical_json(data))


def _reject_duplicate_keys(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError("duplicate JSON key: %s" % key)
        seen[key] = value
    return seen


def loads_strict_json(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_reject_duplicate_keys)


def load_strict_json(path: Path) -> Any:
    return loads_strict_json(Path(path).read_text(encoding="utf-8"))


def _fsync_dir(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(str(path), flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_write_text(path: Path, text: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        _fsync_dir(target.parent)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: Any, *, indent: int = 2) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=indent, sort_keys=True) + "\n")


def git_run(
    cwd: Path,
    *args: str,
    check: bool = True,
    error_cls: type[Exception] = CommonError,
    env: Optional[dict] = None,
    timeout: Optional[float] = DEFAULT_GIT_TIMEOUT,
) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise error_cls("git %s timed out after %ss" % (" ".join(args), timeout)) from exc
    if check and proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip()
        raise error_cls("git %s failed: %s" % (" ".join(args), msg))
    return proc


_GIT_ENV_OVERRIDES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_CEILING_DIRECTORIES",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
)
# Verified non-bare worktree roots keyed by resolved root Path ->
# (git_dev, git_ino, meta_mtime_ns, head_path).
_REPO_ROOT_CACHE: dict[Path, tuple[int, int, int, Path]] = {}


def _verify_standard_git_worktree(candidate: Path, st: os.stat_result) -> Optional[tuple[int, int, int, Path]]:
    """Return a cache token when *candidate* is unmistakably a standard Git worktree root.

    Returns None (causing fallback to `git rev-parse --show-toplevel`) for
    symlinks, bare repositories, `core.worktree` overrides, broken gitdir files,
    or any non-standard layout.
    """
    git_marker = candidate / ".git"
    mode = st.st_mode
    if stat.S_ISLNK(mode):
        return None
    if stat.S_ISDIR(mode):
        head_file = git_marker / "HEAD"
        cfg_file = git_marker / "config"
        try:
            if not head_file.is_file():
                return None
            cfg_mtime = cfg_file.stat().st_mtime_ns
            token = (st.st_dev, st.st_ino, cfg_mtime, head_file)
            if _REPO_ROOT_CACHE.get(candidate) == token:
                return token
            cfg_text = cfg_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None
        for line in cfg_text.splitlines():
            stripped = line.split("#", 1)[0].split(";", 1)[0].strip().lower()
            if "=" not in stripped:
                continue
            key, val = (part.strip() for part in stripped.split("=", 1))
            if key == "bare" and val == "true":
                return None
            if key == "worktree":
                return None
        return token

    if stat.S_ISREG(mode):
        cached = _REPO_ROOT_CACHE.get(candidate)
        if cached is not None and cached[:3] == (st.st_dev, st.st_ino, st.st_mtime_ns):
            if cached[3].is_file():
                return cached
            _REPO_ROOT_CACHE.pop(candidate, None)
        try:
            lines = git_marker.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            return None
        if not lines or not lines[0].strip().startswith("gitdir:"):
            return None
        raw_gitdir = lines[0].strip()[len("gitdir:"):].strip()
        if not raw_gitdir:
            return None
        gitdir = Path(raw_gitdir)
        if not gitdir.is_absolute():
            gitdir = (candidate / gitdir).resolve()
        head_file = gitdir / "HEAD"
        if not head_file.is_file():
            return None
        return (st.st_dev, st.st_ino, st.st_mtime_ns, head_file)

    return None


def _fast_repo_root(resolved_dir: Path) -> Optional[Path]:
    if any(os.environ.get(var) for var in _GIT_ENV_OVERRIDES):
        return None
    if ".git" in resolved_dir.parts:
        return None
    try:
        start_dev = resolved_dir.stat().st_dev
    except OSError:
        return None
    for candidate in (resolved_dir, *resolved_dir.parents):
        try:
            if candidate.stat().st_dev != start_dev:
                # Git stops at filesystem boundaries unless GIT_DISCOVERY_ACROSS_FILESYSTEM is set.
                return None
            st = os.lstat(candidate / ".git")
        except FileNotFoundError:
            continue
        except OSError:
            return None
        token = _verify_standard_git_worktree(candidate, st)
        if token is not None:
            _REPO_ROOT_CACHE[candidate] = token
            return candidate
        _REPO_ROOT_CACHE.pop(candidate, None)
        return None
    return None


def repo_root(path: Path, error_cls: type[Exception] = CommonError) -> Path:
    resolved = Path(path).resolve()
    if resolved.is_dir():
        found = _fast_repo_root(resolved)
        if found is not None:
            return found
    try:
        return Path(git_run(path, "rev-parse", "--show-toplevel", error_cls=error_cls).stdout.strip()).resolve()
    except OSError as exc:
        raise error_cls("cannot execute git: %s" % exc) from exc


def is_legacy_local_human(config: dict, created_date: Optional[str]) -> bool:
    """True when a local-human/pr campaign predates feature-closeout.since."""
    closeout = config.get("feature-closeout") or {}
    if closeout.get("mode") not in ("local-human", "pr"):
        return False
    since = closeout.get("since")
    if not since or not created_date:
        return False
    since_text = str(since).strip()
    created_text = str(created_date).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since_text) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", created_text):
        return False
    try:
        return date.fromisoformat(created_text) < date.fromisoformat(since_text)
    except ValueError:
        return False


def emit_cli_json(
    payload: Any,
    *,
    verbose: bool = False,
    summary_fn: Optional[Callable[[Any], Any]] = None,
) -> str:
    """Serialize compact JSON for CLI stdout by default; full pretty JSON on --verbose."""
    if verbose or summary_fn is None:
        return json.dumps(payload, ensure_ascii=False, indent=2 if verbose else None)
    return json.dumps(summary_fn(payload), ensure_ascii=False, separators=(",", ":"))
