#!/usr/bin/env python3
"""Zero-dependency parallel unittest runner for skills/shared/scripts/tests.

Runs each matching test_*.py file in an isolated ``python3 -IB`` subprocess
(Longest-Processing-Time-first ordering), reports per-file pass/fail counts
and wall times, and fails closed if any test file fails or leaves bytecode
(``__pycache__`` / ``*.py[cod]``) under ``skills/``.

Usage:
    python3 -IB skills/shared/scripts/tests/run_all.py [--jobs N] [--pattern 'test_*.py']
"""
from __future__ import annotations

import argparse
import concurrent.futures
import fnmatch
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

TESTS_DIR = Path(__file__).resolve().parent
SKILLS_DIR = TESTS_DIR.parents[2]
REPO_DIR = SKILLS_DIR.parent

# Empirical LPT ordering weights (seconds) so heavy integration suites launch at t=0.
KNOWN_SLOW_WEIGHTS: Dict[str, int] = {
    "test_feature_closeout.py": 500,
    "test_delivery.py": 280,
    "test_campaigns.py": 75,
    "test_pr_closeout.py": 65,
    "test_ci_proof.py": 50,
    "test_review_receipt.py": 48,
    "test_progress_cleanup.py": 30,
    "test_verify_issue.py": 25,
    "test_test_slots.py": 16,
    "test_process_check.py": 12,
    "test_ticket_context.py": 10,
}

_RAN_RE = re.compile(r"^Ran\s+(\d+)\s+tests?\s+in\s+([0-9.]+)s", re.MULTILINE)
_FAILED_DETAIL_RE = re.compile(r"FAILED\s*\(([^)]+)\)")
_OK_DETAIL_RE = re.compile(r"^OK\s*\(([^)]+)\)", re.MULTILINE)


def default_jobs() -> int:
    return min(8, os.cpu_count() or 4)


def discover_test_files(tests_dir: Path, pattern: str = "test_*.py") -> List[Path]:
    """Return matching test files sorted slowest/largest first (LPT scheduling)."""
    matched: List[Path] = []
    for entry in tests_dir.iterdir():
        if not entry.is_file() or entry.name == Path(__file__).name:
            continue
        if not entry.name.endswith(".py"):
            continue
        if fnmatch.fnmatch(entry.name, pattern):
            matched.append(entry)
    return sorted(
        matched,
        key=lambda p: (-KNOWN_SLOW_WEIGHTS.get(p.name, 0), -p.stat().st_size, p.name),
    )


def parse_unittest_summary(output: str) -> Dict[str, int]:
    """Extract ran/failures/errors/skipped counts from unittest stderr/stdout."""
    counts = {"ran": 0, "failures": 0, "errors": 0, "skipped": 0}
    ran_matches = _RAN_RE.findall(output)
    if ran_matches:
        counts["ran"] = int(ran_matches[-1][0])
    detail_match = _FAILED_DETAIL_RE.search(output) or _OK_DETAIL_RE.search(output)
    if detail_match:
        for part in detail_match.group(1).split(","):
            part = part.strip()
            if "=" not in part:
                continue
            key, val = part.split("=", 1)
            key = key.strip()
            try:
                num = int(val.strip())
            except ValueError:
                continue
            if key in counts:
                counts[key] = num
    return counts


def find_bytecode_artifacts(root: Path) -> List[str]:
    """Return sorted repo-relative paths of any __pycache__ dirs or *.py[cod] files."""
    found: List[str] = []
    if not root.exists():
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        for dname in list(dirnames):
            if dname == "__pycache__":
                found.append((base / dname).as_posix())
                dirnames.remove(dname)
        for fname in filenames:
            if fname.endswith((".pyc", ".pyo", ".pyd")):
                found.append((base / fname).as_posix())
    return sorted(found)


def run_one_file(test_file: Path, *, tests_dir: Path = TESTS_DIR,
                 timeout: Optional[float] = 600.0) -> Dict[str, Any]:
    """Run a single unittest module in an isolated python3 -IB subprocess."""
    cmd = [
        sys.executable, "-IB", "-m", "unittest", "discover",
        "-s", str(tests_dir), "-p", test_file.name,
    ]
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    start = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(REPO_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        returncode = proc.returncode
        combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        returncode = 124
        out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        combined = ("\n".join(part for part in (out, err) if part).strip()
                    + f"\nTIMEOUT after {timeout}s").strip()
    wall = time.monotonic() - start
    counts = parse_unittest_summary(combined)
    ok = (returncode == 0) and not timed_out
    if not ok and counts["failures"] == 0 and counts["errors"] == 0:
        counts["errors"] = 1
    return {
        "file": test_file.name,
        "ok": ok,
        "timed_out": timed_out,
        "returncode": returncode,
        "wall_seconds": round(wall, 3),
        "ran": counts["ran"],
        "failures": counts["failures"],
        "errors": counts["errors"],
        "skipped": counts["skipped"],
        "output": combined,
    }


def run_suite(files: Sequence[Path], *, jobs: int, tests_dir: Path = TESTS_DIR,
              timeout: Optional[float] = 600.0) -> Tuple[List[Dict[str, Any]], float]:
    """Execute test files across up to ``jobs`` isolated subprocess workers."""
    t0 = time.monotonic()
    results: List[Dict[str, Any]] = []
    worker_count = max(1, min(jobs, len(files)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
        future_map = {
            pool.submit(run_one_file, path, tests_dir=tests_dir, timeout=timeout): path
            for path in files
        }
        for future in concurrent.futures.as_completed(future_map):
            results.append(future.result())
    total_wall = time.monotonic() - t0
    results.sort(key=lambda item: (-item["wall_seconds"], item["file"]))
    return results, total_wall


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run skills/shared/scripts/tests in parallel using isolated python3 -IB subprocesses."
    )
    parser.add_argument(
        "-j", "--jobs", type=int, default=default_jobs(),
        help=f"Max concurrent test-file subprocesses (default: {default_jobs()})",
    )
    parser.add_argument(
        "-p", "--pattern", default="test_*.py",
        help="Glob pattern matching test filenames under tests/ (default: test_*.py)",
    )
    parser.add_argument(
        "--timeout", type=float, default=600.0,
        help="Per-file timeout in seconds (default: 600; 0 disables)",
    )
    parser.add_argument(
        "--json", dest="json_out",
        help="Optional path to write machine-readable summary JSON",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.jobs < 1:
        print(f"ERROR: --jobs must be >= 1, got {args.jobs}", file=sys.stderr)
        return 2
    timeout = None if args.timeout <= 0 else args.timeout
    files = discover_test_files(TESTS_DIR, args.pattern)
    if not files:
        print(f"ERROR: no test files matched pattern {args.pattern!r} in {TESTS_DIR}", file=sys.stderr)
        return 2

    results, total_wall = run_suite(files, jobs=args.jobs, tests_dir=TESTS_DIR, timeout=timeout)
    bytecode = find_bytecode_artifacts(SKILLS_DIR)

    for item in results:
        status = "PASS" if item["ok"] else ("TIMEOUT" if item["timed_out"] else "FAIL")
        extras: List[str] = []
        if item["failures"]:
            extras.append(f"fail={item['failures']}")
        if item["errors"]:
            extras.append(f"err={item['errors']}")
        if item["skipped"]:
            extras.append(f"skip={item['skipped']}")
        extra_str = f" ({', '.join(extras)})" if extras else ""
        print(f"[{status:7s}] {item['wall_seconds']:6.2f}s  {item['ran']:3d} tests  {item['file']}{extra_str}")

    failed_items = [item for item in results if not item["ok"]]
    for item in failed_items:
        print(f"\n--- FAILURE: {item['file']} (rc={item['returncode']}) ---", file=sys.stderr)
        print(item["output"], file=sys.stderr)

    if bytecode:
        print("\n--- BYTECODE ARTIFACTS DETECTED UNDER skills/ ---", file=sys.stderr)
        for path in bytecode:
            print(f"  {path}", file=sys.stderr)

    total_ran = sum(item["ran"] for item in results)
    total_fail = sum(item["failures"] for item in results)
    total_err = sum(item["errors"] for item in results)
    total_skip = sum(item["skipped"] for item in results)
    sum_wall = sum(item["wall_seconds"] for item in results)
    passed_files = len(results) - len(failed_items)
    overall_ok = (not failed_items) and (not bytecode)

    print(
        f"\nSummary: {passed_files}/{len(results)} files passed, "
        f"{total_ran} tests ({total_fail} fail, {total_err} error, {total_skip} skipped), "
        f"wall={total_wall:.2f}s (serial={sum_wall:.2f}s, jobs={min(args.jobs, len(files))}), "
        f"bytecode={len(bytecode)}"
    )

    if args.json_out:
        payload = {
            "ok": overall_ok,
            "jobs": min(args.jobs, len(files)),
            "pattern": args.pattern,
            "files_total": len(results),
            "files_passed": passed_files,
            "tests_total": total_ran,
            "failures": total_fail,
            "errors": total_err,
            "skipped": total_skip,
            "wall_seconds": round(total_wall, 3),
            "serial_seconds": round(sum_wall, 3),
            "bytecode": bytecode,
            "results": [{k: v for k, v in item.items() if k != "output"} for item in results],
        }
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
