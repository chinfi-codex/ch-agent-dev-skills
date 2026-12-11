#!/usr/bin/env python3
"""Deterministic watermark & delta session collector for scheduled intent distillation.

Reads local cross-agent sessions via ``session_recall.py``, tracks watermark state
in ``<repo>/.local/intent-distill-state.json``, filters out already-processed
sessions, and highlights high-signal direction/architecture decisions for the
scheduled distillation prompt.  Never modifies ``docs/PROJECT-INTENT.md`` or any
formal repository document.  Standard library only (Python 3.8+).

CLI:
    intent_distill.py collect      --repo REPO [--since 7d] [--hosts ...] [--limit 10] [--json]
    intent_distill.py commit-state --repo REPO [--ref HOST:ID ...] [--proposal PATH] [--json]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import session_recall as sr  # noqa: E402
from state_store import FileLock, LockError  # noqa: E402

STATE_REL = Path(".local") / "intent-distill-state.json"
PROPOSALS_DIR_REL = Path(".local") / "intent-proposals"
INTENT_DOC_REL = Path("docs") / "PROJECT-INTENT.md"
INTENT_LINE_BUDGET = 200

SIGNAL_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("direction", re.compile(r"(开发方向|演进方向|优先级|主线|标尺|下一阶段|聚焦|收口)")),
    ("non_goal", re.compile(r"(不要做|不做|不考虑|放弃|明确不|延后|不接入|不引入|non[- ]?goal|out of scope)", re.I)),
    ("architecture", re.compile(r"(架构意图|架构原则|不变量|反模式|护栏|迁移|替代|解耦|分层|门禁|invariant)", re.I)),
    ("lifecycle", re.compile(r"(废弃|冻结|删除|墓碑|下线|deprecated|frozen|removed|tombstone|replaced_by)", re.I)),
    ("decision", re.compile(r"(拍板|确认|定为|决定|选型|统一走|以后都|一律|原则上|只需要)")),
)


class DistillError(Exception):
    pass


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _atomic_json_write(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _resolve_state_path(repo: Path, custom: Optional[str]) -> Path:
    if not custom:
        return repo / STATE_REL
    p = Path(custom).expanduser()
    return p if p.is_absolute() else (repo / p)


def load_state(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {"version": 1, "last_run_at": None, "last_run_ts": None, "processed_sessions": {}, "last_proposal": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DistillError("无法读取蒸馏状态文件 %s：%s" % (path, exc)) from exc
    if not isinstance(data, dict):
        raise DistillError("蒸馏状态文件必须是 JSON 对象：%s" % path)
    data.setdefault("version", 1)
    data.setdefault("last_run_at", None)
    data.setdefault("last_run_ts", None)
    if not isinstance(data.get("processed_sessions"), dict):
        data["processed_sessions"] = {}
    data.setdefault("last_proposal", None)
    return data


def _score_session(session: Dict[str, Any]) -> Tuple[List[str], List[Dict[str, Any]]]:
    categories: List[str] = []
    evidence_turns: List[Dict[str, Any]] = []
    for turn in session["turns"]:
        text = turn["text"]
        matched_cats = [name for name, pat in SIGNAL_PATTERNS if pat.search(text)]
        if not matched_cats:
            continue
        for cat in matched_cats:
            if cat not in categories:
                categories.append(cat)
        if len(evidence_turns) < 3:
            compact = re.sub(r"\s+", " ", text).strip()
            if len(compact) > 120:
                compact = compact[:119].rstrip() + "…"
            evidence_turns.append(
                {
                    "turn": turn["index"],
                    "role": turn["role"],
                    "pointer": "%s#%d" % (session["ref"], turn["index"]),
                    "categories": matched_cats,
                    "excerpt": compact,
                }
            )
    return categories, evidence_turns


def _intent_doc_status(repo: Path) -> Dict[str, Any]:
    doc = repo / INTENT_DOC_REL
    if not doc.is_file():
        return {"path": str(INTENT_DOC_REL), "exists": False, "lines": 0, "over_budget": False}
    lines = len(doc.read_text(encoding="utf-8", errors="replace").splitlines())
    return {
        "path": str(INTENT_DOC_REL),
        "exists": True,
        "lines": lines,
        "budget": INTENT_LINE_BUDGET,
        "over_budget": lines > INTENT_LINE_BUDGET,
    }


def cmd_collect(args: argparse.Namespace) -> int:
    repo = Path(args.repo).expanduser().resolve()
    state_path = _resolve_state_path(repo, args.state)
    state = load_state(state_path)

    since_ts: Optional[float]
    since_source: str
    if args.since:
        since_ts = sr.parse_since(args.since)
        since_source = "arg:%s" % args.since
    elif isinstance(state.get("last_run_ts"), (int, float)):
        # Small 60s overlap guards against clock/flush jitter; processed_sessions deduplicates exact timestamps.
        since_ts = float(state["last_run_ts"]) - 60.0
        since_source = "state:%s" % (state.get("last_run_at") or "")
    else:
        since_ts = sr.parse_since("7d")
        since_source = "default:7d"

    hosts = sr.parse_hosts(args.hosts)
    overrides = sr.parse_host_overrides(args.host_root)
    _, repo_roots = sr.repo_worktree_roots(str(repo))

    collected_at = _now_utc()
    collected_at_ts = round(collected_at.timestamp(), 3)

    sessions, coverage = sr.scan_hosts(
        hosts=hosts,
        overrides=overrides,
        repo_roots=repo_roots,
        since_ts=since_ts,
        all_repos=False,
    )

    processed = state.get("processed_sessions") or {}
    delta: List[Dict[str, Any]] = []
    for session in sessions:
        ref = session["ref"]
        prev_ts = processed.get(ref)
        if isinstance(prev_ts, (int, float)) and session["updated_at"] <= float(prev_ts) + 0.002:
            continue
        cats, excerpts = _score_session(session)
        delta.append(
            {
                "ref": ref,
                "host": session["host"],
                "session_id": session["session_id"],
                "updated_at": sr.format_ts(session["updated_at"]),
                "updated_ts": round(session["updated_at"], 3),
                "turn_count": session["turn_count"],
                "match_level": session["match_level"],
                "title": session["title"],
                "signal_categories": cats,
                "high_signal": bool(cats),
                "evidence_preview": excerpts,
            }
        )

    # Sort high-signal sessions first, then newest first.
    delta.sort(key=lambda item: (1 if item["high_signal"] else 0, item["updated_ts"]), reverse=True)
    limit = max(0, int(args.limit))
    limited = delta[:limit]
    unreturned = delta[limit:]
    if unreturned:
        oldest_unreturned_ts = min(item["updated_ts"] for item in unreturned)
        watermark_ts = round(min(collected_at_ts, oldest_unreturned_ts - 1.0), 3)
    else:
        watermark_ts = collected_at_ts
    today = collected_at.astimezone().strftime("%Y-%m-%d")
    proposal_rel = str(PROPOSALS_DIR_REL / ("proposal-%s.md" % today))
    intent_status = _intent_doc_status(repo)

    payload = {
        "repo": str(repo),
        "state_path": str(state_path),
        "since_source": since_source,
        "collected_at": _iso_utc(collected_at),
        "collected_at_ts": collected_at_ts,
        "watermark_ts": watermark_ts,
        "has_more": bool(unreturned),
        "needs_distill": len(delta) > 0,
        "total_delta": len(delta),
        "high_signal_count": sum(1 for item in delta if item["high_signal"]),
        "intent_doc": intent_status,
        "suggested_proposal_path": proposal_rel,
        "candidates": limited,
        "coverage": coverage,
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not limited:
        print("无新增本仓会话需要蒸馏（水位线：%s）。" % since_source)
    else:
        print(
            "发现 %d 个新增/更新会话（其中 %d 个含高信号方向/架构关键词；水位线：%s）："
            % (len(delta), payload["high_signal_count"], since_source)
        )
        for item in limited:
            tag = "[高信号:%s]" % ",".join(item["signal_categories"]) if item["high_signal"] else "[常规]"
            weak = " (weak-match)" if item["match_level"] == "path_mention" else ""
            print(
                "- [%s] %s %s (%d轮)%s %s"
                % (item["updated_at"], tag, item["ref"], item["turn_count"], weak, item["title"])
            )
            for ev in item["evidence_preview"][:2]:
                print("    → %s [%s]: %s" % (ev["pointer"], ev["role"], ev["excerpt"]))
        print("建议提案路径：%s" % proposal_rel)
    if intent_status["exists"] and intent_status["over_budget"]:
        print("提示：%s 当前 %d 行，已超出 %d 行预算，蒸馏时请优先提出剪枝建议。" % (
            intent_status["path"], intent_status["lines"], INTENT_LINE_BUDGET,
        ))
    print(sr.format_coverage_line(coverage))
    return 0


def cmd_commit_state(args: argparse.Namespace) -> int:
    repo = Path(args.repo).expanduser().resolve()
    state_path = _resolve_state_path(repo, args.state)
    now = _now_utc()
    now_ts = round(now.timestamp(), 3)

    explicit_watermark: Optional[float] = None
    if args.watermark_ts is not None:
        try:
            wm = float(args.watermark_ts)
        except (TypeError, ValueError) as exc:
            raise DistillError("--watermark-ts 无效：%r" % (args.watermark_ts,)) from exc
        if not math.isfinite(wm) or wm <= 0:
            raise DistillError("--watermark-ts 必须是正有限数字：%r" % (args.watermark_ts,))
        explicit_watermark = round(wm, 3)

    parsed_refs: List[Tuple[str, float, bool]] = []
    for item in args.ref or ():
        text = item.strip()
        if not text:
            continue
        if "=" in text:
            ref, raw_ts = text.split("=", 1)
            try:
                ts_val = float(raw_ts.strip())
            except ValueError as exc:
                raise DistillError("--ref 时间戳无效：%s" % text) from exc
            if not math.isfinite(ts_val):
                raise DistillError("--ref 时间戳无效：%s" % text)
            parsed_refs.append((ref.strip(), ts_val, True))
        else:
            parsed_refs.append((text, now_ts, False))

    lock_path = Path(str(state_path) + ".lock")
    try:
        with FileLock(lock_path):
            state = load_state(state_path)
            processed = dict(state.get("processed_sessions") or {})
            explicit_ref_ts: List[float] = []
            for ref, ts_val, has_explicit_ts in parsed_refs:
                processed[ref] = ts_val
                if has_explicit_ts:
                    explicit_ref_ts.append(ts_val)

            if explicit_watermark is not None:
                target_ts = explicit_watermark
            elif explicit_ref_ts:
                # Without an explicit --watermark-ts, cap advancement to the newest
                # committed ref timestamp rather than commit wall-clock time so
                # sessions created during a >60s distillation run are not skipped.
                target_ts = round(min(now_ts, max(explicit_ref_ts)), 3)
            else:
                target_ts = now_ts

            state["version"] = 1
            state["last_run_at"] = _iso_utc(datetime.fromtimestamp(target_ts, tz=timezone.utc))
            state["last_run_ts"] = target_ts
            state["processed_sessions"] = processed
            if args.proposal:
                state["last_proposal"] = args.proposal

            _atomic_json_write(state_path, state)
    except LockError as exc:
        raise DistillError("无法获取蒸馏状态文件锁 %s：%s" % (lock_path, exc)) from exc

    if args.json:
        print(json.dumps({"ok": True, "state_path": str(state_path), "state": state}, ensure_ascii=False, indent=2))
    else:
        print("已更新蒸馏水位线：%s（已记录 %d 个会话）" % (state_path, len(processed)))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="定时意图蒸馏的水位线管理与增量候选会话筛选（只写 .local 状态）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_collect = sub.add_parser("collect", help="按水位线收集未处理的新增本仓会话并标注高信号线索")
    p_collect.add_argument("--repo", default=".", help="目标仓库路径（默认当前目录）")
    p_collect.add_argument("--since", default=None, help="显式覆盖时间窗（默认沿用水位线，首次为 7d）")
    p_collect.add_argument("--hosts", default=None, help="逗号分隔宿主列表，默认全部 5 个宿主")
    p_collect.add_argument("--host-root", action="append", default=[], help="覆盖宿主目录 host=/path")
    p_collect.add_argument("--state", default=None, help="状态文件路径（默认 .local/intent-distill-state.json）")
    p_collect.add_argument("--limit", type=int, default=10, help="最多输出候选会话数（默认 10）")
    p_collect.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_commit = sub.add_parser("commit-state", help="推进 .local/intent-distill-state.json 水位线与已处理会话列表")
    p_commit.add_argument("--repo", default=".", help="目标仓库路径（默认当前目录）")
    p_commit.add_argument("--state", default=None, help="状态文件路径（默认 .local/intent-distill-state.json）")
    p_commit.add_argument("--ref", action="append", default=[], help="已处理会话 ref 或 ref=<updated_ts>（可多次传）")
    p_commit.add_argument("--watermark-ts", default=None, help="collect 返回的安全水位线 Unix 时间戳（推荐透传）")
    p_commit.add_argument("--proposal", default=None, help="本次生成的提案路径（可选）")
    p_commit.add_argument("--json", action="store_true", help="输出结构化 JSON")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.cmd == "collect":
            return cmd_collect(args)
        if args.cmd == "commit-state":
            return cmd_commit_state(args)
        parser.error("未知命令：%s" % args.cmd)
        return 2
    except (DistillError, sr.RecallError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
