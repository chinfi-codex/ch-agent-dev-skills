#!/usr/bin/env python3
"""Lightweight 3-state human decision tracker (open -> answered -> closed).

Preserves the core invariant: active blocking decisions prevent silent merge or
feature closeout, and all decisions are persisted cleanly on disk. Removes the
legacy 8-state machine, 9-timestamp ceremony, honor-system --main-session gate,
word-police regexes, and verbose 700-line CLI JSON dumps.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import artifact_scope
import json_schema
from shared_common import atomic_write_json, load_strict_json, repo_root, utc_now
from state_store import FileLock

SCHEMA = "ch-agent.human-decision/v2"
LEGACY_SCHEMA = "ch-agent.human-decision/v1"
SCHEMA_PATH = SCRIPTS_DIR.parent / "references" / "human-decision.schema.json"
ACTIVE_STATUSES = {"open", "answered"}
LEGACY_ACTIVE_STATUSES = {"pending", "waiting", "answered", "routing", "expired"}


class DecisionError(ValueError):
    """Raised when a human-decision packet or transition is invalid."""


class ValidationError(DecisionError):
    """Schema or semantic validation error."""


def _root(repo: Any) -> Path:
    path = Path(repo).resolve()
    try:
        return repo_root(path, error_cls=DecisionError)
    except DecisionError:
        return path


def _scope_dir(repo: Path, feature: str) -> Path:
    parts = [p for p in str(feature).strip("/").split("/") if p]
    if not parts or ".." in parts:
        raise ValidationError("invalid feature scope: %r" % (feature,))
    return repo / "dev" / "features" / Path(*parts) / "decisions"


def _parse_scope(feature: str, issue: Optional[str] = None) -> dict:
    key = str(feature).strip("/")
    if not key:
        raise ValidationError("scope.feature must be non-empty")
    if "/campaigns/" in key:
        base, campaign = key.split("/campaigns/", 1)
        return {"feature": base, "campaign": campaign or None, "issue": issue or None}
    return {"feature": key, "campaign": None, "issue": issue or None}


def _packet_scope_key(packet: dict) -> str:
    scope = packet.get("scope") or {}
    return artifact_scope.decision_key(scope)


def _is_active(packet: dict) -> bool:
    schema = packet.get("schema")
    status = packet.get("status")
    if schema == SCHEMA:
        return status in ACTIVE_STATUSES
    if schema == LEGACY_SCHEMA:
        return status in LEGACY_ACTIVE_STATUSES
    return False


def _validate(packet: dict) -> None:
    errors = json_schema.load_validate(SCHEMA_PATH, packet)
    if errors:
        raise ValidationError("human-decision schema invalid: " + "; ".join(errors))
    option_ids = [opt["id"] for opt in packet["options"]]
    if len(set(option_ids)) != len(option_ids):
        raise ValidationError("option ids must be unique")
    rec = packet.get("recommended")
    if rec is not None and rec not in option_ids:
        raise ValidationError("recommended option %r not in options" % (rec,))


def _packet_path(repo: Path, feature: str, decision_id: str) -> Path:
    if not decision_id or "/" in decision_id or ".." in decision_id:
        raise ValidationError("invalid decision id: %r" % (decision_id,))
    return _scope_dir(repo, feature) / ("%s.json" % decision_id)


def _find_packet(repo: Path, decision_id: str, feature: Optional[str] = None) -> tuple[Path, dict]:
    if feature:
        path = _packet_path(repo, feature, decision_id)
        if not path.is_file():
            raise DecisionError("decision not found: %s" % decision_id)
        return path, load_strict_json(path)
    matches = [
        scope / "decisions" / ("%s.json" % decision_id)
        for scope in artifact_scope.scopes(repo)
        if (scope / "decisions" / ("%s.json" % decision_id)).is_file()
    ]
    if len(matches) != 1:
        raise DecisionError("decision %s not uniquely resolvable (%d matches)" % (decision_id, len(matches)))
    return matches[0], load_strict_json(matches[0])


def _summary(packet: dict) -> dict:
    return {
        "id": packet.get("id"),
        "status": packet.get("status"),
        "blocking": packet.get("blocking", True),
        "scope": packet.get("scope"),
        "kind": packet.get("kind"),
        "question": packet.get("question"),
        "recommended": packet.get("recommended"),
        "answer": (packet.get("answer") or {}).get("selected"),
    }


def ask(
    repo: Any,
    feature: str,
    *,
    kind: str = "decision",
    question: str,
    options: list[dict],
    reason: str,
    recommended: Optional[str] = None,
    issue: Optional[str] = None,
    title: Optional[str] = None,
    blocking: bool = True,
    decision_id: Optional[str] = None,
) -> dict:
    """Create and persist a new open human-decision packet."""
    root = _root(repo)
    now = utc_now()
    did = decision_id or ("hd-" + hashlib.sha256(uuid.uuid4().bytes).hexdigest()[:10])
    normalized_options = []
    for idx, opt in enumerate(options, 1):
        if isinstance(opt, str):
            normalized_options.append({"id": "opt-%d" % idx, "label": opt.strip(), "description": ""})
        elif isinstance(opt, dict):
            normalized_options.append({
                "id": str(opt.get("id") or ("opt-%d" % idx)).strip(),
                "label": str(opt.get("label") or "").strip(),
                "description": str(opt.get("description") or "").strip(),
            })
        else:
            raise ValidationError("each option must be an object or string")
    packet = {
        "schema": SCHEMA,
        "id": did,
        "status": "open",
        "blocking": bool(blocking),
        "scope": _parse_scope(feature, issue),
        "kind": str(kind or "decision").strip(),
        "title": title,
        "question": str(question or "").strip(),
        "options": normalized_options,
        "recommended": recommended,
        "reason": str(reason or "").strip(),
        "answer": None,
        "resolution": None,
        "created_at": now,
        "updated_at": now,
    }
    _validate(packet)
    path = _packet_path(root, feature, did)
    with FileLock(str(path) + ".lock"):
        if path.exists():
            raise DecisionError("decision already exists: %s" % did)
        atomic_write_json(path, packet)
    return packet


def answer(
    repo: Any,
    decision_id: str,
    *,
    selected: str,
    note: str = "",
    feature: Optional[str] = None,
) -> dict:
    """Record the human's decision on an open packet."""
    if not isinstance(selected, str) or not selected.strip():
        raise ValidationError("selected answer must be a non-empty string")
    root = _root(repo)
    path, _ = _find_packet(root, decision_id, feature)
    with FileLock(str(path) + ".lock"):
        packet = load_strict_json(path)
        if packet.get("status") != "open":
            raise DecisionError("cannot answer decision in status %r" % (packet.get("status"),))
        now = utc_now()
        packet["status"] = "answered"
        packet["answer"] = {"selected": selected.strip(), "note": str(note or "").strip(), "answered_at": now}
        packet["updated_at"] = now
        _validate(packet)
        atomic_write_json(path, packet)
    return packet


def close(
    repo: Any,
    decision_id: str,
    *,
    outcome: str = "applied",
    note: str = "",
    feature: Optional[str] = None,
) -> dict:
    """Close an open, answered, or legacy v1 active decision packet."""
    root = _root(repo)
    path, _ = _find_packet(root, decision_id, feature)
    with FileLock(str(path) + ".lock"):
        packet = load_strict_json(path)
        if packet.get("status") == "closed":
            return packet
        now = utc_now()
        packet["status"] = "closed"
        packet["resolution"] = {"outcome": str(outcome or "applied").strip(), "note": str(note or "").strip(), "closed_at": now}
        packet["updated_at"] = now
        if packet.get("schema") == LEGACY_SCHEMA:
            if not isinstance(packet.get("id"), str) or not packet["id"]:
                raise ValidationError("legacy human-decision packet lacks id")
        else:
            _validate(packet)
        atomic_write_json(path, packet)
    return packet


def to_question(packet: dict) -> dict:
    """Render an AskUserQuestion-ready payload from a decision packet."""
    rec = packet.get("recommended")
    rendered = []
    for opt in packet.get("options") or []:
        label = opt["label"]
        if rec and opt["id"] == rec and "推荐" not in label:
            label = "%s（推荐）" % label
        rendered.append({"id": opt["id"], "label": label, "description": opt.get("description") or ""})
    return {
        "id": packet["id"],
        "header": packet.get("title") or packet.get("kind") or "需要确认",
        "question": packet["question"],
        "reason": packet.get("reason") or "",
        "options": rendered,
    }


def list_decisions(repo: Any, feature: Optional[str] = None, *, active: bool = False) -> list[dict]:
    root = _root(repo)
    if feature:
        dirs = [_scope_dir(root, feature)]
    else:
        dirs = [scope / "decisions" for scope in artifact_scope.scopes(root)]
    packets = []
    for d in dirs:
        if not d.is_dir():
            continue
        for path in sorted(d.glob("*.json")):
            try:
                data = load_strict_json(path)
            except (OSError, ValueError) as exc:
                raise DecisionError("corrupt decision file %s: %s" % (path, exc)) from exc
            if not isinstance(data, dict) or data.get("schema") not in (SCHEMA, LEGACY_SCHEMA):
                continue
            if active and not _is_active(data):
                continue
            packets.append(data)
    return packets


# Compatibility alias used by progress.py
list = list_decisions


def active_for_feature(repo: Any, feature: str) -> list[dict]:
    """Return active blocking decisions for *feature* (fail-closed on corrupt files)."""
    root = _root(repo)
    key = str(feature).strip("/")
    return [
        p for p in list_decisions(root, feature=key, active=True)
        if p.get("blocking", True) and _packet_scope_key(p) == key
    ]


def active_for_issue(repo: Any, feature: str, issue_id: str) -> list[dict]:
    """Return active blocking decisions affecting *issue_id* (or whole feature)."""
    return [
        p for p in active_for_feature(repo, feature)
        if (p.get("scope") or {}).get("issue") in (None, issue_id)
    ]


def reconcile(repo: Any, feature: Optional[str] = None, main_session: bool = True) -> dict:
    """Read-only summary of active decisions (no hidden state mutations)."""
    packets = list_decisions(repo, feature=feature, active=True)
    return {
        "kind": "human_decision",
        "ok": True,
        "active_count": len(packets),
        "decisions": [_summary(p) for p in packets],
    }


def _emit(data: Any, *, verbose: bool = False) -> None:
    if verbose:
        print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))
        return
    if isinstance(data, dict) and data.get("schema") in (SCHEMA, LEGACY_SCHEMA):
        print(json.dumps(_summary(data), ensure_ascii=False, separators=(",", ":"), sort_keys=True))
    elif isinstance(data, builtins_list):
        print(json.dumps([_summary(x) if isinstance(x, dict) and x.get("schema") else x for x in data],
                         ensure_ascii=False, separators=(",", ":"), sort_keys=True))
    else:
        print(json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True))


builtins_list = __builtins__["list"] if isinstance(__builtins__, dict) else __builtins__.list


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=".")
    common.add_argument("--feature")
    common.add_argument("--main-session", action="store_true", help="Ignored (retained for CLI compatibility)")
    common.add_argument("--verbose", action="store_true")

    for name in ("ask", "request"):
        p = sub.add_parser(name, parents=[common])
        p.add_argument("--input", help="JSON file containing decision fields")
        p.add_argument("--issue")
        p.add_argument("--kind", default="decision")
        p.add_argument("--title")
        p.add_argument("--question")
        p.add_argument("--reason")
        p.add_argument("--recommended")
        p.add_argument("--option", action="append", help="Option as id:label or id:label:desc")
        p.add_argument("--id", dest="decision_id")
        p.add_argument("--non-blocking", action="store_true")

    ans_p = sub.add_parser("answer", parents=[common])
    ans_p.add_argument("--id", required=True)
    ans_p.add_argument("--selected", "--option", dest="selected", required=True)
    ans_p.add_argument("--note", default="")

    for name in ("close", "route-ack", "cancel"):
        p = sub.add_parser(name, parents=[common])
        p.add_argument("--id", required=True)
        p.add_argument("--outcome", default="cancelled" if name == "cancel" else "applied")
        p.add_argument("--note", default="")

    list_p = sub.add_parser("list", parents=[common])
    list_p.add_argument("--active", action="store_true")

    chk_p = sub.add_parser("check", parents=[common])
    chk_p.add_argument("--issue")

    q_p = sub.add_parser("to-question", parents=[common])
    q_p.add_argument("--id", required=True)

    rec_p = sub.add_parser("reconcile", parents=[common])

    args = parser.parse_args(argv)
    try:
        if args.command in ("ask", "request"):
            if args.input:
                raw = load_strict_json(Path(args.input))
                feat = args.feature or artifact_scope.decision_key(raw.get("scope") or {})
                result = ask(
                    args.repo, feat,
                    kind=raw.get("kind", "decision"),
                    question=raw["question"],
                    options=raw["options"],
                    reason=raw["reason"],
                    recommended=raw.get("recommended"),
                    issue=args.issue or (raw.get("scope") or {}).get("issue"),
                    title=raw.get("title"),
                    blocking=raw.get("blocking", not args.non_blocking),
                    decision_id=args.decision_id or raw.get("id"),
                )
            else:
                if not args.feature or not args.question or not args.reason or not args.option:
                    raise ValidationError("ask requires --feature, --question, --reason and >=2 --option (or --input)")
                opts = []
                for item in args.option:
                    parts = item.split(":", 2)
                    if len(parts) == 1:
                        opts.append({"id": parts[0].strip(), "label": parts[0].strip(), "description": ""})
                    elif len(parts) == 2:
                        opts.append({"id": parts[0].strip(), "label": parts[1].strip(), "description": ""})
                    else:
                        opts.append({"id": parts[0].strip(), "label": parts[1].strip(), "description": parts[2].strip()})
                result = ask(
                    args.repo, args.feature,
                    kind=args.kind, question=args.question, options=opts,
                    reason=args.reason, recommended=args.recommended,
                    issue=args.issue, title=args.title,
                    blocking=not args.non_blocking, decision_id=args.decision_id,
                )
            _emit(result, verbose=args.verbose)
            return 0
        if args.command == "answer":
            result = answer(args.repo, args.id, selected=args.selected, note=args.note, feature=args.feature)
            _emit(result, verbose=args.verbose)
            return 0
        if args.command in ("close", "route-ack", "cancel"):
            result = close(args.repo, args.id, outcome=args.outcome, note=args.note, feature=args.feature)
            _emit(result, verbose=args.verbose)
            return 0
        if args.command == "list":
            result = list_decisions(args.repo, feature=args.feature, active=args.active)
            _emit(result, verbose=args.verbose)
            return 0
        if args.command == "check":
            if not args.feature:
                raise ValidationError("check requires --feature")
            active = (active_for_issue(args.repo, args.feature, args.issue)
                      if args.issue else active_for_feature(args.repo, args.feature))
            _emit({"ok": not active, "active_count": len(active), "active": [_summary(x) for x in active]},
                  verbose=args.verbose)
            return 0 if not active else 1
        if args.command == "to-question":
            _, pkt = _find_packet(_root(args.repo), args.id, args.feature)
            _emit(to_question(pkt), verbose=args.verbose)
            return 0
        result = reconcile(args.repo, feature=args.feature)
        _emit(result, verbose=args.verbose)
        return 0
    except (DecisionError, OSError, ValueError, KeyError) as exc:
        print("human-decision: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
