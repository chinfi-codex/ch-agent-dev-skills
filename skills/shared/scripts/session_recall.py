#!/usr/bin/env python3
"""Read-only cross-host local session recall for agent workspaces.

Scans native local session/transcript files across installed local agent hosts
(codex, antigravity, kimi, dsh, grok) without reading or depending on legacy
``session-title.json`` bindings.  Standard library only (Python 3.8+).

CLI:
    session_recall.py list   --repo REPO [--since 7d|YYYY-MM-DD|all] [--hosts ...] [--limit 20] [--all-repos] [--json]
    session_recall.py search --repo REPO --query TERMS [--since 30d] [--role user|assistant|all] [--hosts ...] [--limit 20] [--all-repos] [--json]
    session_recall.py detail --ref HOST:SESSION_ID [--turns START-END] [--max-chars 4000] [--raw-code] [--json]
    session_recall.py probe  [--hosts ...] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

DEFAULT_HOSTS = ("codex", "antigravity", "kimi", "dsh", "grok")

SKIP_DIRS = {
    "skills",
    "node_modules",
    ".git",
    "cache",
    "tmp",
    "plugins",
    "builtin",
    "mcp",
    "browser_sandbox",
    "scratch",
    "__pycache__",
}

SKIP_FILENAMES = {
    "session-title.json",
    "settings.json",
    "config.json",
    "hooks.json",
    "auth.json",
    "mcp.json",
    "package.json",
    "package-lock.json",
    "models.json",
    "version.json",
}

GENERIC_SESSION_DIRS = (
    "sessions",
    "transcripts",
    "conversations",
    "history",
    "chats",
    "logs",
)

GENERIC_ROOT_FILES = (
    "history.jsonl",
    "sessions.jsonl",
    "conversations.jsonl",
)

USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
STRIP_TAG_PATTERNS = (
    re.compile(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", re.S),
    re.compile(r"<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>", re.S),
    re.compile(r"<system-reminder>.*?</system-reminder>", re.S),
    re.compile(r"<environment_context>.*?</environment_context>", re.S),
    re.compile(r"<INSTRUCTIONS>.*?</INSTRUCTIONS>", re.S),
    re.compile(r"<permissions[^>]*>.*?</permissions>", re.S),
)
FENCED_CODE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.S)
ABS_PATH_RE = re.compile(r"(/(?:Users|home|workspace|workspaces|srv|opt|var|tmp|private)/[^\s\"'<>|)\]]+)")
DURATION_RE = re.compile(r"^(\d+)([dhm])$", re.I)


class RecallError(Exception):
    pass


# ---------- path, repo & time helpers ----------


def _home_dir() -> Path:
    override = os.environ.get("SESSION_RECALL_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home()


def default_host_root(host: str) -> Path:
    home = _home_dir()
    if host == "codex":
        return home / ".codex"
    if host == "antigravity":
        return home / ".gemini" / "antigravity"
    if host == "kimi":
        return home / ".kimi-code"
    if host == "dsh":
        if not os.environ.get("SESSION_RECALL_HOME") and os.environ.get("DSH_HOME"):
            return Path(os.environ["DSH_HOME"]).expanduser()
        return home / ".dsh"
    if host == "grok":
        return home / ".grok"
    raise RecallError("未知宿主：%s" % host)


def parse_host_overrides(values: Sequence[str]) -> Dict[str, Path]:
    out: Dict[str, Path] = {}
    for item in values or ():
        if "=" not in item:
            raise RecallError("--host-root 格式必须为 host=/path：%s" % item)
        host, raw_path = item.split("=", 1)
        host = host.strip().lower()
        if host not in DEFAULT_HOSTS:
            raise RecallError("未知宿主：%s" % host)
        out[host] = Path(raw_path).expanduser()
    return out


def parse_hosts(raw: Optional[str]) -> List[str]:
    if not raw:
        return list(DEFAULT_HOSTS)
    hosts: List[str] = []
    for part in raw.split(","):
        name = part.strip().lower()
        if not name:
            continue
        if name not in DEFAULT_HOSTS:
            raise RecallError("未知宿主：%s（可选：%s）" % (name, ", ".join(DEFAULT_HOSTS)))
        if name not in hosts:
            hosts.append(name)
    return hosts or list(DEFAULT_HOSTS)


def parse_since(raw: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    if not raw or raw.strip().lower() == "all":
        return None
    text = raw.strip()
    ref = now or datetime.now(timezone.utc)
    match = DURATION_RE.match(text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2).lower()
        if unit == "d":
            delta = timedelta(days=amount)
        elif unit == "h":
            delta = timedelta(hours=amount)
        else:
            delta = timedelta(minutes=amount)
        return (ref - delta).timestamp()
    iso = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise RecallError("无法解析 --since 时间：%s（示例：7d / 24h / 2026-12-01 / all）" % raw) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def parse_timestamp(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        return ts if ts > 0 else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.isdigit():
            return parse_timestamp(int(text))
        iso = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def format_ts(ts: float) -> str:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()
    return dt.strftime("%Y-%m-%d %H:%M")


def repo_worktree_roots(repo: str) -> Tuple[str, List[str]]:
    base = Path(repo).expanduser().resolve()
    roots: List[str] = []
    try:
        proc = subprocess.run(
            ["git", "-C", str(base), "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if line.startswith("worktree "):
                    wt = line[len("worktree "):].strip()
                    if wt:
                        try:
                            resolved = str(Path(wt).expanduser().resolve())
                        except OSError:
                            resolved = wt
                        if resolved not in roots:
                            roots.append(resolved)
    except (OSError, subprocess.SubprocessError):
        pass
    base_str = str(base)
    if base_str not in roots:
        roots.append(base_str)
    main_root = roots[0] if roots else base_str
    return main_root, roots


def _norm_path_str(value: str) -> str:
    cleaned = value.strip().strip("\"'")
    if not cleaned:
        return ""
    if cleaned.startswith("~"):
        cleaned = str(Path(cleaned).expanduser())
    cleaned = cleaned.replace("\\", "/")
    if len(cleaned) > 1:
        cleaned = cleaned.rstrip("/")
    return cleaned


def _path_is_under(candidate: str, root: str) -> bool:
    cand = _norm_path_str(candidate)
    base = _norm_path_str(root)
    if not cand or not base:
        return False
    if cand == base or cand.startswith(base + "/"):
        return True
    # macOS /private/var vs /var symlink normalization
    for prefix in ("/private",):
        if cand.startswith(prefix) and (cand[len(prefix):] == base or cand[len(prefix):].startswith(base + "/")):
            return True
        if base.startswith(prefix) and (cand == base[len(prefix):] or cand.startswith(base[len(prefix):] + "/")):
            return True
    return False


def match_repo_membership(
    cwds: Sequence[str],
    text_hints: Sequence[str],
    repo_roots: Sequence[str],
) -> Optional[str]:
    if not repo_roots:
        return "all"
    for cwd in cwds:
        if any(_path_is_under(cwd, root) for root in repo_roots):
            return "exact_cwd"
    if cwds:
        return None
    norm_roots = [_norm_path_str(r) for r in repo_roots if _norm_path_str(r)]
    for hint in text_hints:
        if not hint:
            continue
        for root in norm_roots:
            if root in hint:
                return "path_mention"
    return None


# ---------- text denoising ----------


def clean_text(raw: str, fold_code: bool = True, max_code_lines: int = 10) -> str:
    if not raw:
        return ""
    text = raw
    user_req = USER_REQUEST_RE.search(text)
    if user_req:
        text = user_req.group(1)
    for pat in STRIP_TAG_PATTERNS:
        text = pat.sub("", text)
    if fold_code:
        def _fold(match: re.Match) -> str:
            body = match.group(1)
            lines = body.splitlines()
            if len(lines) > max_code_lines:
                return "[code: %d lines]" % len(lines)
            return match.group(0)

        text = FENCED_CODE_RE.sub(_fold, text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                if item.strip():
                    parts.append(item)
            elif isinstance(item, dict):
                itype = str(item.get("type") or "").lower()
                if itype in (
                    "tool_use",
                    "tool_result",
                    "function_call",
                    "function_call_output",
                    "thinking",
                    "reasoning",
                    "image",
                    "image_url",
                ):
                    continue
                for key in ("text", "output_text", "input_text", "content", "value"):
                    val = item.get(key)
                    if isinstance(val, str) and val.strip():
                        parts.append(val)
                        break
        return "\n".join(parts)
    if isinstance(content, dict):
        for key in ("text", "content", "message", "value"):
            val = content.get(key)
            if isinstance(val, str):
                return val
    return ""


def _one_line(text: str, limit: int = 64) -> str:
    compact = re.sub(r"\s+", " ", text or "").strip()
    if len(compact) <= limit:
        return compact
    return compact[: max(1, limit - 1)].rstrip() + "…"


def _extract_paths_from_obj(obj: Any, out: Set[str], depth: int = 0) -> None:
    if depth > 4 or len(out) >= 32:
        return
    if isinstance(obj, str):
        cleaned = obj.strip().strip("\"'")
        if cleaned.startswith("/") and "\n" not in cleaned and len(cleaned) < 400:
            out.add(cleaned)
        for match in ABS_PATH_RE.findall(obj):
            out.add(match.rstrip(".,;:)\"'"))
    elif isinstance(obj, dict):
        for v in obj.values():
            _extract_paths_from_obj(v, out, depth + 1)
    elif isinstance(obj, list):
        for item in obj[:20]:
            _extract_paths_from_obj(item, out, depth + 1)


# ---------- session parsing per host ----------


def _make_session(
    host: str,
    session_id: str,
    source_path: Path,
    mtime: float,
    cwds: Iterable[str],
    turns: List[Dict[str, Any]],
) -> Dict[str, Any]:
    dedup_cwds: List[str] = []
    for c in cwds:
        nc = _norm_path_str(c)
        if nc and nc not in dedup_cwds:
            dedup_cwds.append(nc)
    numbered: List[Dict[str, Any]] = []
    last_ts = mtime
    for idx, turn in enumerate(turns, 1):
        ts = turn.get("ts")
        if isinstance(ts, (int, float)) and ts > last_ts:
            last_ts = float(ts)
        numbered.append(
            {
                "index": idx,
                "role": turn["role"],
                "text": turn["text"],
                "raw_text": turn.get("raw_text", turn["text"]),
                "ts": ts,
            }
        )
    first_user = next((t["text"] for t in numbered if t["role"] == "user" and t["text"]), "")
    title = _one_line(first_user or (numbered[0]["text"] if numbered else session_id), limit=64)
    return {
        "host": host,
        "session_id": session_id,
        "ref": "%s:%s" % (host, session_id),
        "source_path": str(source_path),
        "updated_at": last_ts,
        "cwds": dedup_cwds,
        "turns": numbered,
        "turn_count": len(numbered),
        "title": title,
    }


def _hydrate_antigravity_full(full_path: Path, needed_steps: Set[int]) -> Dict[int, str]:
    hydrated: Dict[int, str] = {}
    if not needed_steps or not full_path.is_file():
        return hydrated
    try:
        with full_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                step = obj.get("step_index")
                if isinstance(step, int) and step in needed_steps:
                    content = obj.get("content")
                    if isinstance(content, str):
                        hydrated[step] = content
    except OSError:
        return hydrated
    return hydrated


def parse_antigravity_file(path: Path, fold_code: bool = True, hydrate_full: bool = False) -> Dict[str, Any]:
    # Expected layout: <root>/brain/<conv-id>/.system_generated/logs/transcript.jsonl
    parts = path.parts
    session_id = path.stem
    if "brain" in parts:
        idx = len(parts) - 1 - parts[::-1].index("brain")
        if idx + 1 < len(parts):
            session_id = parts[idx + 1]
    cwds: Set[str] = set()
    raw_turns: List[Dict[str, Any]] = []
    truncated_steps: Set[int] = set()
    mtime = path.stat().st_mtime

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            step_type = str(obj.get("type") or "")
            ts = parse_timestamp(obj.get("created_at"))
            step_index = obj.get("step_index")
            if step_type == "USER_INPUT":
                content = obj.get("content")
                if isinstance(content, str) and content.strip():
                    if hydrate_full and "content" in (obj.get("truncated_fields") or []) and isinstance(step_index, int):
                        truncated_steps.add(step_index)
                    raw_turns.append({"role": "user", "raw": content, "ts": ts, "step_index": step_index})
            elif step_type == "PLANNER_RESPONSE":
                tool_calls = obj.get("tool_calls")
                if tool_calls:
                    _extract_paths_from_obj(tool_calls, cwds)
                content = obj.get("content")
                if isinstance(content, str) and content.strip():
                    if hydrate_full and "content" in (obj.get("truncated_fields") or []) and isinstance(step_index, int):
                        truncated_steps.add(step_index)
                    raw_turns.append({"role": "assistant", "raw": content, "ts": ts, "step_index": step_index})
            # Explicitly ignore GENERIC (tool outputs) and thinking fields.

    hydrated = _hydrate_antigravity_full(path.with_name("transcript_full.jsonl"), truncated_steps) if hydrate_full else {}
    turns: List[Dict[str, Any]] = []
    for item in raw_turns:
        raw = hydrated.get(item["step_index"], item["raw"])
        cleaned = clean_text(raw, fold_code=fold_code)
        raw_clean = clean_text(raw, fold_code=False)
        if cleaned:
            turns.append({"role": item["role"], "text": cleaned, "raw_text": raw_clean, "ts": item["ts"]})
    return _make_session("antigravity", session_id, path, mtime, sorted(cwds), turns)


def parse_codex_file(path: Path, fold_code: bool = True) -> Dict[str, Any]:
    session_id = path.stem
    cwds: List[str] = []
    turns: List[Dict[str, Any]] = []
    mtime = path.stat().st_mtime

    def _append_turn(role: str, raw: str, ts: Optional[float]) -> None:
        cleaned = clean_text(raw, fold_code=fold_code)
        raw_clean = clean_text(raw, fold_code=False)
        if not cleaned:
            return
        if turns and turns[-1]["role"] == role and turns[-1]["text"] == cleaned:
            return
        turns.append({"role": role, "text": cleaned, "raw_text": raw_clean, "ts": ts})

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            ts = parse_timestamp(obj.get("timestamp") or obj.get("created_at"))
            etype = str(obj.get("type") or "")
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}

            if etype == "session_meta":
                sid = payload.get("id") or obj.get("id")
                if isinstance(sid, str) and sid.strip():
                    session_id = sid.strip()
                cwd = payload.get("cwd") or obj.get("cwd")
                if isinstance(cwd, str) and cwd.strip():
                    cwds.append(cwd.strip())
            elif etype == "turn_context":
                cwd = payload.get("cwd")
                if isinstance(cwd, str) and cwd.strip():
                    cwds.append(cwd.strip())
            elif etype == "response_item":
                ptype = str(payload.get("type") or "")
                role = str(payload.get("role") or "").lower()
                if ptype == "message" and role in ("user", "assistant"):
                    raw = _extract_content_text(payload.get("content"))
                    _append_turn(role, raw, ts)
            elif etype == "event_msg":
                ptype = str(payload.get("type") or "")
                if ptype == "user_message":
                    raw = payload.get("message") or payload.get("text") or ""
                    if isinstance(raw, str):
                        _append_turn("user", raw, ts)
                elif ptype == "agent_message":
                    raw = payload.get("message") or payload.get("text") or ""
                    if isinstance(raw, str):
                        _append_turn("assistant", raw, ts)
            elif str(obj.get("role") or "").lower() in ("user", "assistant"):
                cwd = obj.get("cwd")
                if isinstance(cwd, str) and cwd.strip():
                    cwds.append(cwd.strip())
                raw = _extract_content_text(obj.get("content") or obj.get("message"))
                _append_turn(str(obj["role"]).lower(), raw, ts)

    return _make_session("codex", session_id, path, mtime, cwds, turns)


def _extract_cwd_fields(obj: Dict[str, Any], out: List[str]) -> None:
    for key in ("cwd", "workspace", "working_directory", "work_dir", "project_dir", "repo", "repo_root"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            out.append(val.strip())
    for nested_key in ("meta", "metadata", "payload", "context", "session"):
        nested = obj.get(nested_key)
        if isinstance(nested, dict):
            for key in ("cwd", "workspace", "working_directory", "work_dir", "project_dir", "repo", "repo_root"):
                val = nested.get(key)
                if isinstance(val, str) and val.strip():
                    out.append(val.strip())


def _extract_generic_turn(obj: Dict[str, Any]) -> Optional[Tuple[str, str, Optional[float]]]:
    ts = parse_timestamp(obj.get("timestamp") or obj.get("created_at") or obj.get("ts") or obj.get("time"))
    role = str(obj.get("role") or "").lower()
    if role in ("user", "human"):
        raw = _extract_content_text(obj.get("content") if "content" in obj else obj.get("text") or obj.get("message"))
        return ("user", raw, ts) if raw else None
    if role in ("assistant", "model", "ai"):
        raw = _extract_content_text(obj.get("content") if "content" in obj else obj.get("text") or obj.get("message"))
        return ("assistant", raw, ts) if raw else None

    etype = str(obj.get("type") or obj.get("event") or "").lower()
    if etype in ("user", "user_message", "human"):
        msg = obj.get("message")
        raw = _extract_content_text(msg.get("content") if isinstance(msg, dict) else (msg or obj.get("content") or obj.get("text")))
        return ("user", raw, ts) if raw else None
    if etype in ("assistant", "assistant_message", "agent_message", "model"):
        msg = obj.get("message")
        raw = _extract_content_text(msg.get("content") if isinstance(msg, dict) else (msg or obj.get("content") or obj.get("text")))
        return ("assistant", raw, ts) if raw else None

    payload = obj.get("payload")
    if isinstance(payload, dict):
        return _extract_generic_turn(payload)
    return None


def parse_generic_session_file(host: str, path: Path, fold_code: bool = True) -> Optional[Dict[str, Any]]:
    session_id = path.stem
    cwds: List[str] = []
    turns: List[Dict[str, Any]] = []
    mtime = path.stat().st_mtime

    def _add(role: str, raw: str, ts: Optional[float]) -> None:
        cleaned = clean_text(raw, fold_code=fold_code)
        raw_clean = clean_text(raw, fold_code=False)
        if not cleaned:
            return
        if turns and turns[-1]["role"] == role and turns[-1]["text"] == cleaned:
            return
        turns.append({"role": role, "text": cleaned, "raw_text": raw_clean, "ts": ts})

    if path.suffix.lower() == ".jsonl":
        valid_json_lines = 0
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                valid_json_lines += 1
                _extract_cwd_fields(obj, cwds)
                for sid_key in ("session_id", "sessionId", "conversation_id", "thread_id"):
                    val = obj.get(sid_key)
                    if isinstance(val, str) and val.strip():
                        session_id = val.strip()
                        break
                parsed = _extract_generic_turn(obj)
                if parsed:
                    _add(*parsed)
        if valid_json_lines == 0:
            return None
    else:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            _extract_cwd_fields(data, cwds)
            for sid_key in ("session_id", "sessionId", "conversation_id", "id"):
                val = data.get(sid_key)
                if isinstance(val, str) and val.strip():
                    session_id = val.strip()
                    break
            items = None
            for list_key in ("messages", "turns", "events", "history", "items"):
                if isinstance(data.get(list_key), list):
                    items = data[list_key]
                    break
            if items is None:
                return None
            for item in items:
                if not isinstance(item, dict):
                    continue
                _extract_cwd_fields(item, cwds)
                parsed = _extract_generic_turn(item)
                if parsed:
                    _add(*parsed)
        elif isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                _extract_cwd_fields(item, cwds)
                parsed = _extract_generic_turn(item)
                if parsed:
                    _add(*parsed)
        else:
            return None

    if not turns:
        return None
    return _make_session(host, session_id, path, mtime, cwds, turns)


# ---------- discovery per host ----------


def _discover_antigravity_files(root: Path) -> Tuple[List[Path], Optional[str]]:
    brain = root / "brain"
    try:
        if not brain.exists():
            return [], "no_sessions"
        files: List[Path] = []
        for conv_dir in sorted(brain.iterdir()):
            try:
                if not conv_dir.is_dir():
                    continue
                candidate = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
                if candidate.is_file():
                    files.append(candidate)
            except PermissionError:
                continue
        return files, None
    except PermissionError:
        return [], "permission_denied"


def _discover_codex_files(root: Path) -> Tuple[List[Path], Optional[str]]:
    sessions_dir = root / "sessions"
    files: List[Path] = []
    try:
        if sessions_dir.is_dir():
            for dirpath, dirnames, filenames in os.walk(sessions_dir):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
                for fn in filenames:
                    if fn.endswith(".jsonl") and fn not in SKIP_FILENAMES:
                        files.append(Path(dirpath) / fn)
        return sorted(files), None
    except PermissionError:
        return [], "permission_denied"


def _discover_generic_files(root: Path) -> Tuple[List[Path], Optional[str]]:
    files: List[Path] = []
    seen: Set[Path] = set()
    try:
        for fn in GENERIC_ROOT_FILES:
            p = root / fn
            try:
                if p.is_file():
                    files.append(p)
                    seen.add(p)
            except PermissionError:
                return [], "permission_denied"

        for sub in GENERIC_SESSION_DIRS:
            sub_dir = root / sub
            try:
                if not sub_dir.is_dir():
                    continue
            except PermissionError:
                return [], "permission_denied"
            for dirpath, dirnames, filenames in os.walk(sub_dir):
                rel_depth = len(Path(dirpath).relative_to(sub_dir).parts)
                if rel_depth >= 4:
                    dirnames[:] = []
                else:
                    dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
                for fn in filenames:
                    if fn in SKIP_FILENAMES:
                        continue
                    if fn.endswith(".jsonl") or fn.endswith(".json"):
                        p = Path(dirpath) / fn
                        if p not in seen:
                            files.append(p)
                            seen.add(p)
        return sorted(files), None
    except PermissionError:
        return [], "permission_denied"


def discover_host_files(host: str, root: Path) -> Tuple[str, List[Path]]:
    try:
        if not root.exists():
            return "not_installed", []
        # Verify readability of root itself.
        list(root.iterdir())
    except PermissionError:
        return "permission_denied", []
    except OSError:
        return "unreadable", []

    if host == "antigravity":
        files, err = _discover_antigravity_files(root)
    elif host == "codex":
        files, err = _discover_codex_files(root)
    else:
        files, err = _discover_generic_files(root)

    if err == "permission_denied":
        return "permission_denied", []
    if not files:
        return "no_sessions", []
    return "ok", files


def _session_rank(session: Dict[str, Any]) -> Tuple[int, float]:
    return (int(session.get("turn_count") or 0), float(session.get("updated_at") or 0.0))


def _merge_duplicate_session(existing: Dict[str, Any], candidate: Dict[str, Any]) -> Dict[str, Any]:
    winner, loser = (candidate, existing) if _session_rank(candidate) >= _session_rank(existing) else (existing, candidate)
    merged_cwds = list(winner.get("cwds") or [])
    for c in loser.get("cwds") or []:
        if c not in merged_cwds:
            merged_cwds.append(c)
    winner["cwds"] = merged_cwds
    if winner.get("match_level") == "path_mention" and loser.get("match_level") == "exact_cwd":
        winner["match_level"] = "exact_cwd"
    return winner


def scan_hosts(
    hosts: Sequence[str],
    overrides: Dict[str, Path],
    repo_roots: Sequence[str],
    since_ts: Optional[float],
    all_repos: bool = False,
    fold_code: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    dedup_by_ref: Dict[str, Dict[str, Any]] = {}
    coverage: Dict[str, Dict[str, Any]] = {}

    for host in hosts:
        root = overrides.get(host) or default_host_root(host)
        status, files = discover_host_files(host, root)
        if status != "ok":
            coverage[host] = {"status": status, "root": str(root), "matched": 0, "scanned_files": 0, "parse_errors": 0}
            continue

        scanned_files = 0
        host_refs: Set[str] = set()
        parse_errors = 0
        for fpath in files:
            try:
                st = fpath.stat()
            except PermissionError:
                parse_errors += 1
                continue
            except OSError:
                continue
            if since_ts is not None and st.st_mtime < since_ts:
                continue
            scanned_files += 1
            try:
                if host == "antigravity":
                    session = parse_antigravity_file(fpath, fold_code=fold_code)
                elif host == "codex":
                    session = parse_codex_file(fpath, fold_code=fold_code)
                else:
                    session = parse_generic_session_file(host, fpath, fold_code=fold_code)
            except (PermissionError, OSError, ValueError):
                parse_errors += 1
                continue
            if not session or session["turn_count"] == 0:
                continue
            if since_ts is not None and session["updated_at"] < since_ts:
                continue

            if all_repos:
                match_level = "all"
            else:
                text_hints = [t["text"] for t in session["turns"][:4]]
                match_level = match_repo_membership(session["cwds"], text_hints, repo_roots)
                if not match_level:
                    continue

            session["match_level"] = match_level
            ref = session["ref"]
            if ref in dedup_by_ref:
                dedup_by_ref[ref] = _merge_duplicate_session(dedup_by_ref[ref], session)
            else:
                dedup_by_ref[ref] = session
            host_refs.add(ref)

        matched = len(host_refs)
        host_status = "scanned" if (matched > 0 or parse_errors == 0) else "parse_error"
        coverage[host] = {
            "status": host_status,
            "root": str(root),
            "matched": matched,
            "scanned_files": scanned_files,
            "parse_errors": parse_errors,
        }

    matched_sessions = sorted(dedup_by_ref.values(), key=lambda s: s["updated_at"], reverse=True)
    return matched_sessions, coverage


# ---------- commands ----------


def format_coverage_line(coverage: Dict[str, Dict[str, Any]]) -> str:
    ok_parts: List[str] = []
    skip_parts: List[str] = []
    for host, info in coverage.items():
        st = info["status"]
        if st == "scanned":
            ok_parts.append("%s(%d)" % (host, info["matched"]))
        else:
            skip_parts.append("%s(%s)" % (host, st))
    left = "覆盖：" + (", ".join(ok_parts) if ok_parts else "无")
    right = "跳过：" + (", ".join(skip_parts) if skip_parts else "无")
    return "%s | %s" % (left, right)


def cmd_list(args: argparse.Namespace) -> int:
    hosts = parse_hosts(args.hosts)
    overrides = parse_host_overrides(args.host_root)
    since_ts = parse_since(args.since)
    _, repo_roots = (("", []) if args.all_repos else repo_worktree_roots(args.repo))

    sessions, coverage = scan_hosts(
        hosts=hosts,
        overrides=overrides,
        repo_roots=repo_roots,
        since_ts=since_ts,
        all_repos=args.all_repos,
    )
    limited = sessions[: args.limit]

    if args.json:
        payload = {
            "repo_roots": repo_roots,
            "since": args.since,
            "total_matched": len(sessions),
            "sessions": [
                {
                    "ref": s["ref"],
                    "host": s["host"],
                    "session_id": s["session_id"],
                    "updated_at": format_ts(s["updated_at"]),
                    "turn_count": s["turn_count"],
                    "match_level": s["match_level"],
                    "title": s["title"],
                }
                for s in limited
            ],
            "coverage": coverage,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not limited:
        print("（未找到匹配的本地会话）")
    else:
        for s in limited:
            weak = " (weak-match)" if s["match_level"] == "path_mention" else ""
            print(
                "[%s] [%s] %s (%d轮)%s %s"
                % (format_ts(s["updated_at"]), s["host"], s["session_id"], s["turn_count"], weak, s["title"])
            )
        if len(sessions) > len(limited):
            print("… 共 %d 条匹配，仅展示前 %d 条（可用 --limit 调整）" % (len(sessions), len(limited)))
    print(format_coverage_line(coverage))
    return 0


def _make_snippet(text: str, terms: Sequence[str], radius: int = 90) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    low = compact.lower()
    pos = -1
    for term in terms:
        idx = low.find(term)
        if idx != -1 and (pos == -1 or idx < pos):
            pos = idx
    if pos == -1:
        return _one_line(compact, limit=radius * 2)
    start = max(0, pos - radius // 2)
    end = min(len(compact), pos + radius + radius // 2)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(compact) else ""
    return prefix + compact[start:end].strip() + suffix


def cmd_search(args: argparse.Namespace) -> int:
    terms = [t.lower() for t in re.split(r"\s+", (args.query or "").strip()) if t]
    if not terms:
        raise RecallError("--query 不能为空")
    hosts = parse_hosts(args.hosts)
    overrides = parse_host_overrides(args.host_root)
    since_ts = parse_since(args.since)
    _, repo_roots = (("", []) if args.all_repos else repo_worktree_roots(args.repo))

    sessions, coverage = scan_hosts(
        hosts=hosts,
        overrides=overrides,
        repo_roots=repo_roots,
        since_ts=since_ts,
        all_repos=args.all_repos,
    )

    hits: List[Dict[str, Any]] = []
    for s in sessions:
        role_turns = [t for t in s["turns"] if args.role == "all" or t["role"] == args.role]
        # Prefer single-turn match of all terms; fallback to whole-session match across turns.
        matched_turns = [t for t in role_turns if all(term in t["text"].lower() for term in terms)]
        if not matched_turns:
            combined = "\n".join(t["text"].lower() for t in role_turns)
            if not all(term in combined for term in terms):
                continue
            matched_turns = [t for t in role_turns if any(term in t["text"].lower() for term in terms)]
        snippets = [
            {
                "turn": t["index"],
                "role": t["role"],
                "pointer": "%s#%d" % (s["ref"], t["index"]),
                "snippet": _make_snippet(t["text"], terms),
            }
            for t in matched_turns[:2]
        ]
        hits.append(
            {
                "ref": s["ref"],
                "host": s["host"],
                "session_id": s["session_id"],
                "updated_at": format_ts(s["updated_at"]),
                "turn_count": s["turn_count"],
                "match_level": s["match_level"],
                "title": s["title"],
                "snippets": snippets,
            }
        )

    limited = hits[: args.limit]
    if args.json:
        print(
            json.dumps(
                {
                    "query": args.query,
                    "role": args.role,
                    "total_hits": len(hits),
                    "hits": limited,
                    "coverage": coverage,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if not limited:
        print("（未检索到包含 %r 的本地会话）" % args.query)
    else:
        for h in limited:
            weak = " (weak-match)" if h["match_level"] == "path_mention" else ""
            print("[%s] [%s] %s (%d轮)%s %s" % (h["updated_at"], h["host"], h["session_id"], h["turn_count"], weak, h["title"]))
            for sn in h["snippets"]:
                print("  → %s [%s]: %s" % (sn["pointer"], sn["role"], sn["snippet"]))
        if len(hits) > len(limited):
            print("… 共 %d 个会话命中，仅展示前 %d 条" % (len(hits), len(limited)))
    print(format_coverage_line(coverage))
    return 0


def _parse_turn_range(raw: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    if not raw:
        return None, None
    text = raw.strip()
    if "-" in text:
        a, b = text.split("-", 1)
        start = int(a) if a.strip() else 1
        end = int(b) if b.strip() else None
        if start < 1 or (end is not None and end < start):
            raise RecallError("--turns 范围无效：%s" % raw)
        return start, end
    n = int(text)
    if n < 1:
        raise RecallError("--turns 必须 >= 1：%s" % raw)
    return n, n


def cmd_detail(args: argparse.Namespace) -> int:
    ref = (args.ref or "").strip()
    turns_arg = args.turns
    if "#" in ref and not turns_arg:
        ref, turns_arg = ref.split("#", 1)
    if ":" not in ref:
        raise RecallError("--ref 格式必须为 <host>:<session-id>（可附 #start-end）：%s" % args.ref)
    host, target_id = ref.split(":", 1)
    host = host.strip().lower()
    target_id = target_id.strip()
    if host not in DEFAULT_HOSTS:
        raise RecallError("未知宿主：%s" % host)

    overrides = parse_host_overrides(args.host_root)
    root = overrides.get(host) or default_host_root(host)
    status, files = discover_host_files(host, root)
    if status != "ok":
        raise RecallError("无法读取宿主 %s（%s）：%s" % (host, root, status))

    found: Optional[Dict[str, Any]] = None
    for fpath in files:
        try:
            if host == "antigravity":
                session = parse_antigravity_file(fpath, fold_code=not args.raw_code, hydrate_full=True)
            elif host == "codex":
                session = parse_codex_file(fpath, fold_code=not args.raw_code)
            else:
                session = parse_generic_session_file(host, fpath, fold_code=not args.raw_code)
        except (PermissionError, OSError, ValueError):
            continue
        if not session:
            continue
        if session["session_id"] == target_id or session["session_id"].startswith(target_id):
            if found is None or _session_rank(session) >= _session_rank(found):
                found = session

    if not found:
        raise RecallError("在宿主 %s 中找不到会话：%s" % (host, target_id))

    start, end = _parse_turn_range(turns_arg)
    selected = [
        t
        for t in found["turns"]
        if (start is None or t["index"] >= start) and (end is None or t["index"] <= end)
    ]

    rendered_turns: List[Dict[str, Any]] = []
    budget = max(50, int(args.max_chars))
    used = 0
    truncated = False
    for t in selected:
        body = t["raw_text"] if args.raw_code else t["text"]
        remaining = budget - used
        if remaining <= 0:
            truncated = True
            break
        if len(body) > remaining:
            body = body[: max(1, remaining - 12)].rstrip() + " …[truncated]"
            truncated = True
        used += len(body)
        rendered_turns.append({"index": t["index"], "role": t["role"], "text": body})

    if args.json:
        print(
            json.dumps(
                {
                    "ref": found["ref"],
                    "host": found["host"],
                    "session_id": found["session_id"],
                    "updated_at": format_ts(found["updated_at"]),
                    "cwds": found["cwds"],
                    "total_turns": found["turn_count"],
                    "truncated": truncated,
                    "turns": rendered_turns,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print("=== %s (%s, 共%d轮) ===" % (found["ref"], format_ts(found["updated_at"]), found["turn_count"]))
    for t in rendered_turns:
        print("\n[%d] %s:\n%s" % (t["index"], t["role"], t["text"]))
    if truncated:
        print("\n… 输出达到 --max-chars=%d 上限，可用 --turns 分段下钻。" % budget)
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    hosts = parse_hosts(args.hosts)
    overrides = parse_host_overrides(args.host_root)
    report: Dict[str, Any] = {}
    for host in hosts:
        root = overrides.get(host) or default_host_root(host)
        status, files = discover_host_files(host, root)
        sample_rel = [str(p.relative_to(root)) for p in files[:3]] if files else []
        report[host] = {
            "root": str(root),
            "status": status,
            "candidate_files": len(files),
            "samples": sample_rel,
        }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    for host, info in report.items():
        sample_txt = (" samples=" + ", ".join(info["samples"])) if info["samples"] else ""
        print("%-12s %-18s files=%-4d root=%s%s" % (host, info["status"], info["candidate_files"], info["root"], sample_txt))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="只读召回本机多 Agent 宿主的本地会话记录（零绑定依赖）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_common_host_opts(p: argparse.ArgumentParser) -> None:
        p.add_argument("--hosts", default=None, help="逗号分隔宿主列表，默认：%s" % ",".join(DEFAULT_HOSTS))
        p.add_argument("--host-root", action="append", default=[], help="覆盖宿主目录，格式 host=/path（可多次传）")
        p.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_list = sub.add_parser("list", help="L1：列出当前仓库在各本机 Agent 的近期会话")
    p_list.add_argument("--repo", default=".", help="目标仓库路径（默认当前目录）")
    p_list.add_argument("--since", default="7d", help="时间窗：7d / 24h / YYYY-MM-DD / all（默认 7d）")
    p_list.add_argument("--limit", type=int, default=20, help="最多输出会话条数（默认 20）")
    p_list.add_argument("--all-repos", action="store_true", help="忽略仓库归属过滤，列出全部仓库会话")
    add_common_host_opts(p_list)

    p_search = sub.add_parser("search", help="L1：跨本机 Agent 按关键词检索命中片段")
    p_search.add_argument("--repo", default=".", help="目标仓库路径（默认当前目录）")
    p_search.add_argument("--query", required=True, help="空格分隔的关键词（多词 AND）")
    p_search.add_argument("--since", default="30d", help="时间窗（默认 30d）")
    p_search.add_argument("--role", choices=("user", "assistant", "all"), default="all", help="过滤角色（默认 all）")
    p_search.add_argument("--limit", type=int, default=20, help="最多输出命中会话数（默认 20）")
    p_search.add_argument("--all-repos", action="store_true", help="忽略仓库归属过滤")
    add_common_host_opts(p_search)

    p_detail = sub.add_parser("detail", help="L2：按指针精准展开指定会话轮次（已去噪）")
    p_detail.add_argument("--ref", required=True, help="会话指针 <host>:<session-id> 或 <host>:<session-id>#start-end")
    p_detail.add_argument("--turns", default=None, help="轮次范围，如 3-6 或 5")
    p_detail.add_argument("--max-chars", type=int, default=4000, help="输出字符预算（默认 4000）")
    p_detail.add_argument("--raw-code", action="store_true", help="不折叠长代码块")
    add_common_host_opts(p_detail)

    p_probe = sub.add_parser("probe", help="只读探测本机 5 个目标宿主的目录状态与样本文件")
    add_common_host_opts(p_probe)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.cmd == "list":
            return cmd_list(args)
        if args.cmd == "search":
            return cmd_search(args)
        if args.cmd == "detail":
            return cmd_detail(args)
        if args.cmd == "probe":
            return cmd_probe(args)
        parser.error("未知命令：%s" % args.cmd)
        return 2
    except RecallError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
