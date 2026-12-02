#!/usr/bin/env python3
"""Shared lightweight utilities for agent-dev scripts (zero third-party deps).

Consolidates common git execution, strict JSON parsing, SHA256 helpers,
UTC timestamps, atomic file writes, and compact CLI output formatting.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence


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
) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=env,
    )
    if check and proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip()
        raise error_cls("git %s failed: %s" % (" ".join(args), msg))
    return proc


def repo_root(path: Path, error_cls: type[Exception] = CommonError) -> Path:
    return Path(git_run(path, "rev-parse", "--show-toplevel", error_cls=error_cls).stdout.strip()).resolve()


def is_legacy_local_human(config: dict, created_date: Optional[str]) -> bool:
    """True when a local-human campaign predates feature-closeout.since."""
    closeout = config.get("feature-closeout") or {}
    if closeout.get("mode") != "local-human":
        return False
    since = closeout.get("since")
    if not since or not created_date:
        return False
    return str(created_date) < str(since)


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
