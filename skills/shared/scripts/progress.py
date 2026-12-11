#!/usr/bin/env python3
"""progress — 单人多宿主开发调度台（原型）

形态：一句结论 + 一条事件流 + 一条下钻路。
  status   各项目状态句 + 在制票活性行（终端，0 token）
  replay   事件流时间线回放
  demo     生成演示工作区

数据架构：
  事件流 = dev/features/<module>/<slug>/progress.jsonl（监督循环唯一写者，稀疏持久）
  现状   = 票 frontmatter（status / blocked-by / verify-fails / dispatch 块）
  活性   = 查询时采样，不落盘（worktree git 活动 / 文件 mtime / impl-log 轮次尾部）

零依赖，Python 3.9+ stdlib。
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

# Isolated Python (-I) must still resolve the standard-library sibling layer.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import artifact_scope
JOURNAL_NAME = "progress.jsonl"
STALL_DEFAULT_MIN = 30
GIT_WORKERS = 8
# 活性探针不扫 dev/（实体副本可达数 GB）；主工作区 impl 目录单独探测。
SKIP_DIRS = {
    ".git", ".logs", ".local", "dev", "node_modules", ".venv", "venv",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache",
    "dist", "build", ".next", ".turbo", "coverage",
}

STATUS_ORDER = ["needs-human", "in-progress", "in-review", "mr-submitted", "merged", "confirmed", "proposed"]
STATUS_LABEL = {
    "proposed": "待确认",
    "confirmed": "可派发",
    "in-progress": "在跑",
    "in-review": "评审中",
    "mr-submitted": "待合并",
    "merged": "已合入待验收",
    "needs-human": "等人",
    "done": "已验收",
}
# 真实仓库的状态词变体 → 规范词（pandu 503 票实测）
CLOSED_ALIASES = {"done-review", "done-human", "superseded", "cancelled", "deferred"}
STATUS_ALIAS = {"implementing": "in-progress", "review-pending": "in-review", "analysis": "confirmed"}
ISSUE_ID_RE = re.compile(r"issue-\d+[a-z0-9]*", re.I)
# 开发中泳道：在制口径只看票状态；会话暂停 / 分支存在不参与需求级判定。
# merged 已合入集成分支但 feature candidate 尚未验收，故仍属于开发中。
CANON_STATUSES = ("in-progress", "in-review", "mr-submitted", "merged", "needs-human")
# blocked-by/frontier 的完成口径：merged 表示已进入集成分支，done 表示 feature 已验收。
DEPENDENCY_SATISFIED = ("merged", "done")
BRANCH_HOSTS = {"claude", "codex", "zcode", "deepseek"}
EXTERNAL_BODY_RE = re.compile(
    r"(?:外部前置|外部依赖)\s*(?:[①②③④0-9]+\s*)?[：:]\s*"
    r"([^，。；\n]{1,50}?)\s+(issue-\d+[a-z0-9]*)", re.I)


# ---------- 基础解析 ----------

def coerce(v):
    v = v.strip().strip("'\"")
    if v.startswith("[") and v.endswith("]"):
        return [x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip().strip("'\"")]
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    return v


def _parse_frontmatter_text(text):
    block = None
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end >= 0:
            block = text[3:end]
    else:
        mstart = text.find("```yaml")
        if mstart >= 0:
            mend = text.find("```", mstart + 7)
            if mend > mstart:
                block = text[mstart + 7:mend]
    if block is None:
        return {}
    try:
        import agents_config
        parsed = agents_config.parse_yaml_subset(block)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    data, parent = {}, None
    for raw in block.splitlines():
        line = raw.rstrip()
        stripped = line.lstrip()
        if not line or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if indent > 0 and parent and stripped.startswith("- "):
            item = re.split(r"\s+#", stripped[2:].strip())[0].strip()
            if data.get(parent) is None:
                data[parent] = []
            if isinstance(data.get(parent), list) and item:
                data[parent].append(coerce(item))
            continue
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        key, val = key.strip(), re.split(r"\s+#", val.strip())[0].strip()
        if indent == 0:
            if val == "":
                # 空值先记 None（与 ticket_context/agents_config 的 YAML 口径一致）；
                # 只有后续出现缩进子行时才升级为块，避免把空标量误当成空 mapping。
                data[key] = None
                parent = key
            else:
                data[key] = coerce(val)
                parent = None
        elif parent:
            if data.get(parent) is None:
                data[parent] = {}
            if isinstance(data.get(parent), dict):
                data[parent][key] = coerce(val)
    return data


def parse_frontmatter(path):
    """元数据解析：优先使用 agents_config.parse_yaml_subset（支持多行列表、引号元素与行内注释），
    仅在历史非标票触发语法异常时回退宽容行解析。
    非标票（pandu 实测）把元数据写在正文第一个 ```yaml 围栏块，同样解析。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    return _parse_frontmatter_text(text)


def parse_ts(s):
    if not isinstance(s, str) or not s.strip():
        return None
    text = s.strip()
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()
    except ValueError:
        pass
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
        return value.timestamp()
    except ValueError:
        return None


def load_events(feature_dir):
    """事件流：宽容解析，坏行跳过（词汇卫生原则）。"""
    path = feature_dir / JOURNAL_NAME
    events = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
                if ev.get("event"):
                    ev["_ts"] = parse_ts(ev.get("ts")) or 0
                    events.append(ev)
            except json.JSONDecodeError:
                pass
    events.sort(key=lambda e: e["_ts"])
    return events


def find_features(repo):
    root = Path(repo) / "dev" / "features"
    if not root.is_dir():
        return []
    return [directory for directory in artifact_scope.scopes(repo)
            if (directory / "issues").is_dir()]


# ---------- 事件流折叠 ----------

def last_event(events, issue, *names):
    for ev in reversed(events):
        if ev.get("issue") == issue and ev.get("event") in names:
            return ev
    return None


def decision_projection(repo, feature_dir, issue_id, status):
    """Project the sole active human-decision packet, never a needs-human note."""
    feature = artifact_scope.scope_key(feature_dir)
    if status != "needs-human" and not (Path(feature_dir) / "decisions").is_dir():
        return {"decision": None, "contract_error": None, "human_note": ""}
    if status == "needs-human" and not (Path(feature_dir) / "decisions").is_dir():
        return {"decision": None,
                "contract_error": "needs-human 缺少活动 human_decision 包；旧事件备注不再充当决定",
                "human_note": ""}
    try:
        import human_decision
        result = human_decision.active_for_issue(repo, feature, issue_id)
        if isinstance(result, list):
            packets = [item for item in result if isinstance(item, dict)]
            packet = next(
                (item for item in packets if (item.get("scope") or {}).get("issue") == issue_id),
                packets[0] if packets else None,
            )
        elif isinstance(result, dict):
            packet = result
        elif result is None:
            packet = None
        else:
            raise TypeError("unexpected active_for_issue return type: %s" % type(result).__name__)
        if packet is not None:
            question = packet.get("question")
            if isinstance(question, dict):
                note = str(question.get("decision") or question.get("question") or "")
            elif isinstance(question, str):
                note = question
            else:
                note = ""
            return {"decision": packet, "contract_error": None,
                    "human_note": note}
        if status == "needs-human":
            return {"decision": None,
                    "contract_error": "needs-human 缺少活动 human_decision 包；旧事件备注不再充当决定",
                    "human_note": ""}
    except Exception as exc:
        return {"decision": None, "contract_error": "human_decision 活动包契约错误：" + str(exc),
                "human_note": ""}
    return {"decision": None, "contract_error": None, "human_note": ""}


def dispatch_count(events, issue):
    return sum(1 for e in events if e.get("issue") == issue and e.get("event") == "dispatch")


def dispatch_desc(ev):
    if not ev:
        return None
    parts = [f"{ev.get('host', '?')}·{ev.get('model', '?')}"]
    if ev.get("attempts", 1) > 1:
        parts.append(f"第 {ev['attempts']} 次派发")
    return " ".join(parts)


# ---------- 活性探针（查询时采样，不落盘） ----------

def newest_file(root, skip=SKIP_DIRS, budget=5000):
    newest_ts, newest_path = 0.0, None
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip]
        seen += len(filenames)
        if seen > budget:
            break  # 活性探针只要"最近动静"，超大树抽样即止
        for f in filenames:
            if f in skip:
                continue  # linked worktree 的 .git 是文件，也要跳过
            p = Path(dirpath) / f
            try:
                if p.is_symlink():
                    continue  # dev 软链等不是工作痕迹
                m = p.lstat().st_mtime
            except OSError:
                continue
            if m > newest_ts:
                newest_ts, newest_path = m, p
    return newest_ts, newest_path


def git_last_commit_ts(repo_dir):
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_dir), "log", "-1", "--format=%ct"],
            capture_output=True, text=True, timeout=5,
        )
        if out.returncode == 0 and out.stdout.strip().isdigit():
            return int(out.stdout.strip())
    except Exception:
        pass
    return 0


def _read_round_tail(target):
    if not target:
        return None
    try:
        size = target.stat().st_size
        with target.open("rb") as fh:
            if size > 262144:
                fh.seek(-262144, os.SEEK_END)
            raw = fh.read()
        text = raw.decode("utf-8", errors="replace")
    except (OSError, UnicodeError):
        return None
    hits = re.findall(r"^\s*[-*]\s+(.*第\s*\d+\s*轮.*)$", text, re.M)
    if not hits:
        return None
    return hits[-1].strip()[:60]


def _scan_impl_dir(impl_dir, skip=SKIP_DIRS, budget=5000):
    """Single-pass walk of impl_dir returning (newest_ts, newest_path, round_target)."""
    root = Path(impl_dir)
    if not root.is_dir():
        return 0.0, None, None
    newest_ts, newest_path = 0.0, None
    best_log = (0.0, None)
    best_text = (0.0, None)
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip]
        seen += len(filenames)
        if budget is not None and seen > budget:
            break
        for f in filenames:
            if f in skip:
                continue
            p = Path(dirpath) / f
            try:
                if p.is_symlink():
                    continue
                m = p.lstat().st_mtime
            except OSError:
                continue
            if m > newest_ts:
                newest_ts, newest_path = m, p
            low = f.lower()
            if low.endswith(".md") or low.endswith(".txt"):
                if low.startswith("impl-log") and low.endswith(".md"):
                    if m >= best_log[0]:
                        best_log = (m, p)
                elif m >= best_text[0]:
                    best_text = (m, p)
    return newest_ts, newest_path, best_log[1] or best_text[1]


def last_round_text(impl_dir):
    """impl-log 轮次尾部：最近一轮在做什么（黑盒期的过程叙事，下钻素材的免费投影）。
    仅扫文本文件（优先 impl-log*.md，再回退 .md/.txt），避免二进制截图触发编码崩溃。"""
    _, _, target = _scan_impl_dir(impl_dir, budget=None)
    return _read_round_tail(target)


def worktree_index(repo, branches=None):
    """issue-id → [{dir, hint}]。真实仓库的 worktree 分散：分支名带票号（任意前缀）、
    .worktrees/<id> 约定路径、宿主自管目录（.codex/.claude worktrees）。
    票号跨 feature 撞号（pandu 实测），hint 留作作用域消歧。"""
    if branches is None:
        main = detect_main_branch(repo)
        branches = collect_branches(repo, main) or {}
    idx = {}
    for name, b in branches.items():
        wt = b.get("worktree")
        if not wt:
            continue
        m = ISSUE_ID_RE.search(name)
        if m:
            idx.setdefault(m.group(0).lower(), []).append({"dir": wt, "hint": f"{name} {wt}"})
    conv = Path(repo) / ".worktrees"
    if conv.is_dir():
        for d in conv.iterdir():
            if d.is_dir() and ISSUE_ID_RE.fullmatch(d.name):
                idx.setdefault(d.name.lower(), []).append({"dir": d, "hint": str(d)})
    return idx


def probe_issue(repo, feature_dir, issue_id, wt_entries=()):
    """在制票活性：取各 worktree 与 impl 目录两边最新副作用的较大者。"""
    cands = []  # (ts, kind, detail)
    for e in wt_entries:
        wd = e["dir"] if isinstance(e, dict) else e
        if not wd or not wd.is_dir():
            continue
        gts = git_last_commit_ts(wd)
        mts, mpath = newest_file(wd)
        rel = mpath.relative_to(wd) if mpath else "?"
        ts = max(gts, mts)
        # 文件 mtime 与提交时间常在同秒级，差 2 分钟内认作提交
        kind = "commit" if gts and gts >= mts - 120 else "touch"
        cands.append((ts, kind, str(rel)))
    impl = feature_dir / "impl" / issue_id
    round_target = None
    if impl.is_dir():
        mts, mpath, round_target = _scan_impl_dir(impl)
        if mpath:
            cands.append((mts, "impl", mpath.name))
    if not cands:
        return None
    ts, kind, detail = max(cands)
    return {"ts": ts, "kind": kind, "detail": detail, "round": _read_round_tail(round_target)}


def rel_age(minutes):
    if minutes < 1:
        return "刚刚"
    if minutes < 60:
        return f"{minutes:.0f} 分钟"
    if minutes < 1440:
        h = minutes / 60
        return f"{h:.0f} 小时" if h >= 10 else f"{h:.1f} 小时"
    return f"{minutes / 1440:.0f} 天"


# ---------- 票装配 ----------

def load_issues(repo, feature_dir, events, wt_index=None, with_probe=True, keep_text=False):
    issues = []
    satisfied_ids = set()
    raw = []
    for f in sorted((feature_dir / "issues").glob("*.md")):
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        fm = _parse_frontmatter_text(text)
        m = ISSUE_ID_RE.search(f.stem)
        iid = m.group(0).lower() if m else f.stem
        st = fm.get("status", "未知")
        closed_as = st if st in {"superseded", "cancelled", "deferred"} else None
        st = "done" if st in CLOSED_ALIASES else STATUS_ALIAS.get(st, st)
        title = fm.get("title") or (f.stem[m.end():].lstrip("-_") if m else f.stem)
        raw_blocked = fm.get("blocked-by")
        if isinstance(raw_blocked, list):
            blocked_by = [str(x).strip().strip("'\"") for x in raw_blocked if str(x).strip().strip("'\"")]
        elif isinstance(raw_blocked, str) and raw_blocked.strip():
            blocked_by = [raw_blocked.strip().strip("'\"")]
        else:
            blocked_by = []
        it = {
            "id": iid,
            "key": artifact_scope.scope_key(feature_dir) + "/" + f.stem if artifact_scope.campaign_id(feature_dir) else f.stem,
            "issue_path": str(f),
            "title": title,
            "status": st,
            "closed_as": closed_as,
            "feature": artifact_scope.scope_key(feature_dir),
            "blocked_by": blocked_by,
            "verify_fails": fm.get("verify-fails", 0) or 0,
            "fm": fm,
        }
        if keep_text:
            it["_text"] = text
        if it["status"] in DEPENDENCY_SATISFIED and not closed_as:
            # merged 已合入集成分支、done 已通过 feature 验收；两者都解锁下游。
            # 退役/取消（映射为 done 但带 closed_as）不等于完成，不解锁依赖。
            satisfied_ids.add(it["id"])
        raw.append(it)
    for it in raw:
        if it["status"] in ("in-progress", "in-review", "mr-submitted", "merged", "needs-human"):
            ev = last_event(events, it["id"], "dispatch")
            it["dispatch"] = dispatch_desc(ev)
            it["dispatch_n"] = dispatch_count(events, it["id"])
        if with_probe and it["status"] == "in-progress":
            ents = (wt_index or {}).get(it["id"], ())
            # 票号撞号消歧：优先本 feature（模块/slug）名出现在分支名或路径里的 worktree
            pref = [e for e in ents
                    if ((artifact_scope.branch_key(feature_dir) + "-" + it["id"]) in e["hint"]
                        if artifact_scope.campaign_id(feature_dir) else
                        feature_dir.parent.name in e["hint"] or feature_dir.name in e["hint"])]
            it["probe"] = probe_issue(repo, feature_dir, it["id"], pref or ents)
        projection = decision_projection(repo, feature_dir, it["id"], it["status"])
        it.update(projection)
        if it["status"] == "needs-human":
            ev = last_event(events, it["id"], "needs-human")
            if ev:
                it["human_ts"] = ev.get("ts")
        if it["status"] == "mr-submitted":
            ev = last_event(events, it["id"], "mr-submitted")
            it["mr"] = ev.get("note", "") if ev else ""
            it["mr_ts"] = ev.get("ts") if ev else None
        if it["status"] == "merged":
            # 票已合入目标集成分支；worktree/branch 保留到 feature finalize。
            ev = last_event(events, it["id"], "merged")
            it["merged_target"] = (ev or {}).get("target") or ""
            it["merged_commit"] = (ev or {}).get("commit") or ""
            it["merged_ts"] = (ev or {}).get("ts") if ev else None
        if it["status"] == "confirmed":
            it["ready"] = all(b in satisfied_ids for b in it["blocked_by"])
        reviews = feature_dir / "reviews"
        if reviews.is_dir():
            it["review_rounds"] = len(list(reviews.glob(f"{it['id']}*/*.md")))
        issues.append(it)
    return issues


# ---------- 渲染：status ----------

def issue_line(it, now, stall_min):
    st = it["status"]
    mark = {"needs-human": "●等人  ", "in-progress": "●在跑  ", "in-review": "●评审  ",
            "mr-submitted": "●待合并", "merged": "●待验收", "confirmed": "●可派发",
            "proposed": "●待确认"}.get(st, "●?     ")
    head = f"  {mark}  {it['id']}"
    bits = []
    if st == "in-progress":
        p = it.get("probe")
        dispatch = it.get("dispatch") or "未登记派发"
        if p:
            age = (now - p["ts"]) / 60
            if age >= stall_min:
                mark = "●卡？  "
                head = f"  {mark}  {it['id']}"
                bits.append(f"{rel_age(age)}无动静")
            elif p["kind"] == "commit":
                bits.append(f"{rel_age(age)}前有提交（{p['detail']}）")
            else:
                bits.append(f"{rel_age(age)}前有动作（{p['detail']}）")
            if p.get("round"):
                bits.append(f"最后一轮：{p['round']}")
        bits.insert(0, dispatch)
        if it["verify_fails"]:
            bits.append(f"复跑打回 {it['verify_fails']} 次")
    elif st == "mr-submitted":
        if it.get("mr"):
            bits.append(it["mr"])
        if it.get("mr_ts"):
            t = parse_ts(it["mr_ts"])
            if t:
                bits.append(f"{rel_age((now - t) / 60)}前进入合并队列")
        bits.append("等监督收口")
    elif st == "merged":
        target = it.get("merged_target") or "集成分支"
        bits.append(f"已合入 {target}")
        if it.get("merged_ts"):
            t = parse_ts(it["merged_ts"])
            if t:
                bits.append(f"{rel_age((now - t) / 60)}前合入")
        bits.append("等 feature 验收")
    elif st == "needs-human":
        if it.get("review_rounds"):
            bits.append(f"评审第 {it['review_rounds']} 轮")
        if it.get("human_ts"):
            t = parse_ts(it["human_ts"])
            if t:
                bits.append(datetime.fromtimestamp(t).strftime("%H:%M") + " 起")
        if it.get("human_note"):
            bits.append(it["human_note"])
    elif st == "confirmed":
        if it["ready"]:
            bits.append("frontier 就绪，可派发")
        else:
            waiting = [b for b in it["blocked_by"]]
            bits.append(f"blocked-by：{'、'.join(waiting) if waiting else '未知'}")
    elif st == "in-review":
        if it.get("dispatch"):
            bits.append(it["dispatch"])
        if it.get("review_rounds"):
            bits.append(f"评审第 {it['review_rounds']} 轮")
        bits.append("评审对话进行中")
    line = f"{head}   " + " · ".join(bits)
    if it["title"] and it["title"] != it["id"]:
        line += f"\n          {it['title']}"
    return line, mark


def status_command(args):
    projects = resolve_projects(args)
    now = time.time()
    project_chunks, fleet = [], {"total": 0, "done": 0, "merged": 0, "run": 0,
                                 "review": 0, "mr": 0, "human": 0, "ready": 0}
    for name, repo in projects:
        if args.project and name != args.project:
            continue
        chunk, c = render_project(name, repo, args.stall_min, now)
        if chunk is None:
            continue
        project_chunks.append(chunk)
        for k in fleet:
            fleet[k] += c.get(k, 0)
    if len(project_chunks) > 1:
        shown = (fleet["done"] + fleet["merged"] + fleet["run"] + fleet["review"]
                 + fleet["mr"] + fleet["human"] + fleet["ready"])
        other = fleet["total"] - shown
        bits = [f"{fleet['total']} 票"]
        if fleet["done"]:
            bits.append(f"{fleet['done']} 已验收")
        if fleet["merged"]:
            bits.append(f"{fleet['merged']} 待验收")
        if fleet["run"]:
            bits.append(f"{fleet['run']} 在跑")
        if fleet["review"]:
            bits.append(f"{fleet['review']} 评审中")
        if fleet["human"]:
            bits.append(f"{fleet['human']} 等你")
        if fleet["mr"]:
            bits.append(f"{fleet['mr']} 待合并")
        print("舰队 " + " · ".join(bits) + (f" · {other} 其他" if other > 0 else ""))
        print()
    for chunk in project_chunks:
        print(chunk)
        print()


def render_project(name, repo, stall_min, now):
    """返回 (文本块, 仓库级统计)。状态句按 feature 独立计数。"""
    feats = find_features(repo)
    if not feats:
        return None, {}
    out = [f"【{name}】"]
    c = {"total": 0, "done": 0, "merged": 0, "run": 0, "review": 0, "mr": 0,
         "human": 0, "ready": 0, "other": 0}
    wt_index = worktree_index(repo)
    for feat in feats:
        events = load_events(feat)
        issues = load_issues(repo, feat, events, wt_index)
        cf = dict.fromkeys(c, 0)
        for it in issues:
            cf["total"] += 1
            c["total"] += 1
            s = it["status"]
            key = {"done": "done", "merged": "merged", "in-progress": "run", "in-review": "review",
                   "mr-submitted": "mr", "needs-human": "human", "confirmed": "ready"}.get(s, "other")
            cf[key] += 1
            c[key] += 1
        slug = artifact_scope.scope_key(feat)
        lines = []
        for it in sorted(issues, key=lambda x: (STATUS_ORDER.index(x["status"]) if x["status"] in STATUS_ORDER else 99, x["id"])):
            if it["status"] == "done":
                continue
            if it["status"] == "confirmed" and not it["ready"]:
                continue  # 大仓取舍：未就绪的待派发票只进计数，不占行
            lines.append(issue_line(it, now, stall_min)[0])
        if cf["total"] and cf["total"] == cf["done"]:
            out.append(f"{slug} —— {cf['total']} 票全部验收，无遗留。整体正常，无需干预。")
            continue
        parts = []
        if cf["done"]:
            parts.append(f"{cf['done']} 已验收")
        if cf["merged"]:
            parts.append(f"{cf['merged']} 已合入待验收")
        if cf["mr"]:
            parts.append(f"{cf['mr']} 待合并")
        if cf["run"]:
            parts.append(f"{cf['run']} 在跑")
        if cf["review"]:
            parts.append(f"{cf['review']} 评审中")
        if cf["human"]:
            parts.append(f"{cf['human']} 等你")
        if cf["ready"]:
            parts.append(f"{cf['ready']} 可派发")
        if cf["other"]:
            parts.append(f"{cf['other']} 其他")
        head = f"{slug} —— {cf['total']} 票：{'，'.join(parts)}。"
        notes = []
        for it in issues:
            if it["status"] == "in-progress" and it.get("probe"):
                age = (now - it["probe"]["ts"]) / 60
                if age >= stall_min:
                    notes.append(f"要留意 {it['id']} 已 {rel_age(age)}无动静")
        if cf["human"]:
            waiting = [it["id"] for it in issues if it["status"] == "needs-human"]
            notes.append("、".join(waiting) + " 等你裁决")
        head += ("；".join(notes) + "；其余正常。") if notes else "整体正常，无需干预。"
        out.append(head)
        if lines:
            out.append("")
            out.extend(lines)
        out.append("")
    return "\n".join(out).rstrip(), c


# ---------- git 分支层（分支树视图） ----------

def git_run(repo, *cmd_args, timeout=10):
    try:
        return subprocess.run(["git", "-C", str(repo), *cmd_args],
                              capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None


def pick_repo(args):
    """单仓库定位：--repo 优先，否则从当前目录向上找 dev/features。"""
    if getattr(args, "repo", None):
        return Path(args.repo).resolve()
    p = Path.cwd().resolve()
    for d in [p, *p.parents]:
        if (d / "dev" / "features").is_dir():
            return d
    print("当前目录往上没找到 dev/features——请在项目仓库根目录运行，或用 --repo 指定仓库根。", file=sys.stderr)
    sys.exit(2)


def detect_main_branch(repo):
    cfg = Path(repo) / "dev" / "agents-config.md"
    if cfg.exists():
        m = re.search(r"^main-branch:\s*(\S+)", cfg.read_text(encoding="utf-8"), re.M)
        if m:
            return m.group(1).strip("'\"")
    for cand in ("main", "master"):
        r = git_run(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{cand}")
        if r and r.returncode == 0:
            return cand
    return None


def inspect_branches(repo, main, records):
    """只对调用方选定的分支计算 ahead/behind/dirty；done 残留按需预检时再查。"""
    tasks = [(b["name"], b) for b in records
             if b["name"] != main and (b.get("worktree") or ISSUE_ID_RE.search(b["name"]))]

    def inspect(item):
        name, b = item
        behind = ahead = dirty = 0
        r = git_run(repo, "rev-list", "--left-right", "--count", f"{main}...{name}")
        if r and r.returncode == 0 and len(r.stdout.split()) == 2:
            behind, ahead = (int(x) for x in r.stdout.split())
        wt = b.get("worktree_path") or b.get("worktree")
        if wt and hasattr(wt, "is_dir") and wt.is_dir():
            r = git_run(wt, "status", "--porcelain")
            if r and r.returncode == 0:
                dirty = sum(1 for l in r.stdout.splitlines() if l.strip())
        return name, behind, ahead, dirty

    with concurrent.futures.ThreadPoolExecutor(max_workers=GIT_WORKERS) as pool:
        for name, behind, ahead, dirty in pool.map(inspect, tasks):
            for b in records:
                if b["name"] == name:
                    b["behind"] = behind
                    b["ahead"] = ahead
                    b["dirty"] = dirty
                    break


def collect_branches(repo, main, inspect=True):
    r = git_run(repo, "for-each-ref", "refs/heads",
                "--format=%(refname:short)%09%(objectname:short)%09%(committerdate:unix)")
    if r is None or r.returncode != 0:
        return None
    branches = {}
    for line in r.stdout.splitlines():
        parts = line.split("	")
        if len(parts) < 3:
            continue
        ts = int(parts[2]) if parts[2].isdigit() else 0
        branches[parts[0]] = {"name": parts[0], "sha": parts[1][:7], "ts": ts,
                              "worktree": None, "merged": False, "ahead": 0, "behind": 0, "dirty": 0}
    r = git_run(repo, "worktree", "list", "--porcelain")
    if r and r.returncode == 0:
        cur = None
        for line in r.stdout.splitlines():
            if line.startswith("worktree "):
                cur = Path(line[len("worktree "):])
            elif line.startswith("branch ") and cur is not None:
                br = line[len("branch "):].replace("refs/heads/", "")
                if br in branches:
                    branches[br]["worktree"] = cur
    r = git_run(repo, "branch", "--merged", main, "--format=%(refname:short)")
    if r and r.returncode == 0:
        for line in r.stdout.splitlines():
            n = line.strip()
            if n in branches:
                branches[n]["merged"] = True
    if inspect:
        inspect_branches(repo, main, list(branches.values()))
    return branches


# ---------- 跨 agent 实时绑定（旧 session-title 绑定机制已下线） ----------


def load_session_bindings(repo):
    """旧 session-title.json 绑定机制已下线，保留空返回以兼容既有调用方。"""
    return []


def resolve_ticket(tix_multi, iid, hint):
    """票号跨 feature 撞号（pandu 实测）：先按 feature 名出现在 hint 里匹配，再用在跑优先。"""
    cands = tix_multi.get(iid) or []
    if len(cands) <= 1:
        return cands[0] if cands else None
    if any("/campaigns/" in c["feature"] for c in cands):
        matches = [c for c in cands if (artifact_scope.branch_key(Path("dev/features") / c["feature"]) + "-" + iid) in hint
                   or (c["feature"] + "/issues/" + iid) in hint]
        return matches[0] if len(matches) == 1 else None
    for c in cands:
        if c["feature"].split("/")[0] in hint or c["feature"].split("/")[-1] in hint:
            return c
    for c in cands:
        if c["status"] == "in-progress":
            return c
    for c in cands:
        if c["status"] != "done":
            return c
    return cands[0]


def tree_command(args):
    repo = pick_repo(args)
    now = time.time()
    main = detect_main_branch(repo)
    branches = collect_branches(repo, main) if main else None
    if branches is None:
        print("这里读不到 git 分支（非 git 仓库，或未识别主干分支）。分支树视图需要 git。")
        return
    wt_index = worktree_index(repo, branches)
    tix_multi = {}
    for feat in find_features(repo):
        for it in load_issues(repo, feat, load_events(feat), wt_index):
            tix_multi.setdefault(it["id"], []).append(it)

    main_b = branches.pop(main, None)
    rows, residue = [], {"backup": 0, "done": 0, "other": 0}
    for name, b in branches.items():
        m = ISSUE_ID_RE.search(name)
        cands = tix_multi.get(m.group(0).lower(), []) if m else []
        it = resolve_ticket(tix_multi, m.group(0).lower(), f"{name} {b.get('worktree') or ''}") if m else None
        if name.startswith(("backup/", "codex/preserve")):
            residue["backup" if name.startswith("backup/") else "other"] += 1
        elif b["worktree"]:
            rows.append((name, b, it))
        elif it and it["status"] != "done" and (
                len(cands) == 1
                or any(p in name for c in cands for p in c["feature"].split("/"))):
            rows.append((name, b, it))
        elif it and it["status"] == "done":
            residue["done"] += 1
        else:
            residue["other"] += 1

    def row_order(row):
        it = row[2]
        if it is None:
            return (3, row[0])
        if it["status"] == "done":
            return (2, row[0])
        if it["status"] == "merged":
            return (1, row[0])
        if it["status"] == "mr-submitted":
            return (1, row[0])
        return (0, row[0])

    rows.sort(key=row_order)
    wip = sum(1 for _, _, it in rows if it and it["status"] == "in-progress")
    orphan = sum(1 for _, b, it in rows if it is None and b["worktree"])
    head = f"分支树 —— 主干 {main}"
    if main_b:
        head += f" @{main_b['sha']}"
    head += f" · 活跃分支 {len(rows)}（在制 {wip} · 集成/无票 {orphan}）"
    if any(residue.values()):
        head += f" · 不展示 {sum(residue.values())}（backup {residue['backup']} · 已完成票 {residue['done']} · 其他 {residue['other']}）"
    print(head)
    print()
    lines = []
    if main_b:
        lines.append(f"  {main}  {main_b['sha']}  {rel_age((now - main_b['ts']) / 60)}前推进")
    n = len(rows)
    for i, (name, b, it) in enumerate(rows):
        prefix = "  ├─" if i < n - 1 else "  └─"
        if it is None:
            bits = [name, "集成分支" if b["worktree"] else "? 无对应票（残留？）"]
        else:
            st = it["status"]
            if st == "done":
                bits = [name, "✓ 已完成 · 分支残留可删"]
            else:
                bits = [name, f"{STATUS_LABEL.get(st, st)} · {it.get('dispatch') or '未登记派发'}"]
        if b["ahead"] or b["behind"]:
            bits.append(f"↑{b['ahead']}↓{b['behind']}")
        if b["dirty"]:
            bits.append(f"脏 {b['dirty']} 文件")
        ts = b["ts"]
        if b["worktree"] and b["worktree"].is_dir():
            mts, _ = newest_file(b["worktree"])
            ts = max(ts, mts)
        if ts:
            age = (now - ts) / 60
            warn = "⚠ " if it and it["status"] == "in-progress" and age >= args.stall_min else ""
            bits.append(f"{warn}{rel_age(age)}前")
        lines.append(f"{prefix} " + " · ".join(x for x in bits if x))
    print("\n".join(lines))


# ---------- 跨 agent 聚合 ----------

def hosts_command(args):
    repo = pick_repo(args)
    now = time.time()
    window_start = now - args.hours * 3600
    buckets = {}

    def bucket(host, model):
        key = f"{host}·{model}" if host else "未登记派发"
        return buckets.setdefault(key, {"wip": [], "human": [], "merged": 0, "dispatches": 0, "fails": 0})

    issue_host = {}
    wt_index = worktree_index(repo)
    for feat in find_features(repo):
        events = load_events(feat)
        issues = load_issues(repo, feat, events, wt_index)
        for it in issues:
            host = model = None
            ev = last_event(events, it["id"], "dispatch")
            if ev:
                host, model = ev.get("host"), ev.get("model")
            elif isinstance(it.get("fm", {}).get("dispatch"), dict):
                d = it["fm"]["dispatch"]
                host, model = d.get("host"), d.get("model")
            if host:
                issue_host[it["id"]] = (host, model)
            if it["status"] in ("in-progress", "in-review"):
                bucket(host, model)["wip"].append(it)
            if it["status"] == "needs-human":
                bucket(host, model)["human"].append(it)
            if it["verify_fails"]:
                bucket(host, model)["fails"] += it["verify_fails"]
        for e in events:
            if e["_ts"] < window_start:
                continue
            host, model = e.get("host"), e.get("model")
            ih = issue_host.get(e.get("issue"))
            if ih:
                if not host:
                    host = ih[0]
                if not model:
                    model = ih[1]
            if e["event"] == "dispatch":
                bucket(host, model)["dispatches"] += 1
            elif e["event"] == "merged":
                bucket(host, model)["merged"] += 1
    wip_total = sum(len(b["wip"]) for b in buckets.values())
    human_total = sum(len(b["human"]) for b in buckets.values())
    print(f"跨 agent 聚合 —— 在制 {wip_total} · 近 {args.hours:.0f} 小时：派发 "
          f"{sum(b['dispatches'] for b in buckets.values())} · 合并 "
          f"{sum(b['merged'] for b in buckets.values())} · 等你 {human_total}")
    print()
    order = sorted(buckets,
                   key=lambda k: (-(len(buckets[k]["wip"]) + len(buckets[k]["human"])),
                                  -buckets[k]["merged"], k))
    for key in order:
        b = buckets[key]
        bits = []
        for it in b["wip"]:
            if it["status"] == "in-review":
                bits.append(f"{it['id']}（评审中）")
                continue
            p = it.get("probe")
            note = ""
            if p:
                age = (now - p["ts"]) / 60
                note = f"（⚠ {rel_age(age)}无动静）" if age >= args.stall_min else (
                    f"（{rel_age(age)}前活跃）" if age < 120 else "")
            bits.append(f"{it['id']}{note}")
        for it in b["human"]:
            bits.append(f"{it['id']}（等人）")
        if b["wip"] and b["human"]:
            left = f"在制 {len(b['wip'])} + 等你 {len(b['human'])}"
        elif b["wip"]:
            left = f"在制 {len(b['wip'])}"
        elif b["human"]:
            left = f"等你 {len(b['human'])}"
        else:
            left = "空闲"
        right = []
        if b["merged"]:
            right.append(f"合并 {b['merged']}")
        if b["dispatches"]:
            right.append(f"派发 {b['dispatches']}")
        if b["fails"]:
            right.append(f"打回 {b['fails']}")
        line = f"  ⚙ {key}   {left}"
        if bits:
            line += f"：{'、'.join(bits)}"
        if right:
            line += f"   {' · '.join(right)}"
        print(line)


# ---------- 渲染：replay ----------

EVENT_WIDTH = 13


def fmt_event(ev, now):
    t = ev["_ts"]
    clock = datetime.fromtimestamp(t).strftime("%H:%M") if t else "  ??:??"
    name = ev["event"]
    issue = ev.get("issue", "")
    detail = []
    if name == "dispatch":
        detail.append(f"→ {ev.get('host', '?')}·{ev.get('model', '?')}")
        if ev.get("attempts", 1) > 1:
            detail.append(f"（第 {ev['attempts']} 次）")
    elif name == "verify-fail":
        detail.append(f"第 {ev.get('n', '?')} 次")
    elif name in ("merged", "feature-merged", "accepted"):
        if ev.get("target"):
            detail.append(str(ev["target"]))
        if ev.get("commit"):
            detail.append(ev["commit"])
    elif name in ("feature-verified", "feature-confirmed"):
        if ev.get("tree"):
            detail.append(f"tree {ev['tree'][:8]}")
    elif name in ("close-clean", "reconcile"):
        if ev.get("state"):
            detail.append(str(ev["state"]))
        if ev.get("cleanup_operation_id"):
            detail.append("op " + str(ev["cleanup_operation_id"]))
    if ev.get("note"):
        detail.append(ev["note"])
    age = (now - t) / 60 if t else 0
    age_s = f"（{rel_age(age)}前）" if t and age < 120 else ""
    return f"  {clock}  {name.ljust(EVENT_WIDTH)}{issue.ljust(11)}{' '.join(detail)}{age_s}"


def replay_command(args):
    projects = resolve_projects(args)
    now = time.time()
    cutoff = now - args.hours * 3600
    for name, repo in projects:
        if args.project and name != args.project:
            continue
        for feat in find_features(repo):
            events = load_events(feat)
            shown = []
            for ev in events:
                if ev["_ts"] < cutoff:
                    continue
                if args.host and ev.get("host") != args.host:
                    continue
                if args.issue and ev.get("issue") != args.issue:
                    continue
                shown.append(ev)
            if not shown:
                continue
            slug = artifact_scope.scope_key(feat)
            span = ""
            if shown[0]["_ts"] and shown[-1]["_ts"]:
                a = datetime.fromtimestamp(shown[0]["_ts"]).strftime("%m-%d %H:%M")
                b_fmt = "%H:%M" if datetime.fromtimestamp(shown[0]["_ts"]).date() == datetime.fromtimestamp(shown[-1]["_ts"]).date() else "%m-%d %H:%M"
                b = datetime.fromtimestamp(shown[-1]["_ts"]).strftime(b_fmt)
                span = f"（{a} → {b}，共 {len(shown)} 条）"
            print(f"【{name}】{slug} —— 事件流{span}")
            for ev in shown:
                print(fmt_event(ev, now))
            print()


# ---------- 注册表 ----------

def parse_registry(path):
    projects, cur = [], None
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("- name:") or line.startswith("- name :"):
            cur = {"name": line.split(":", 1)[1].strip()}
            projects.append(cur)
        elif line.startswith("path:") and cur:
            cur["path"] = line.split(":", 1)[1].strip()
    return [(p["name"], p["path"]) for p in projects if p.get("path")]


def resolve_projects(args):
    if getattr(args, "repo", None):
        r = Path(args.repo).resolve()
        return [(r.name, str(r))]
    for cand in [getattr(args, "registry", None), "./progress.projects.yml",
                 os.path.expanduser("~/.config/ch-progress/projects.yml")]:
        if cand and Path(cand).exists():
            return parse_registry(cand)
    # 单仓库便捷路径：从当前目录向上找 dev/features
    p = Path.cwd().resolve()
    for d in [p, *p.parents]:
        if (d / "dev" / "features").is_dir():
            return [(d.name, str(d))]
    print("定位不到项目：在项目仓库根目录直接运行，或用 --repo 指定仓库根，或用 --registry 指定注册表。\n"
          "", file=sys.stderr)
    sys.exit(2)



# ---------- 树形 payload（DSH 插件 / 富渲染数据源） ----------

def build_tree_payload(repo, stall_min, now=None):
    """按分支嵌套产出面板 payload：main + feature(宿主徽章/进度) + 分支/票树。
    分支父子用 git 祖先链（最深祖先），票吃掉自己的在途分支元数据。"""
    from datetime import datetime
    now = now or time.time()
    KEYS = ["total", "done", "merged", "run", "review", "mr", "human", "ready"]
    CANON = ["in-progress", "in-review", "mr-submitted", "merged", "needs-human"]
    CANON_S = set(CANON)

    main = detect_main_branch(repo)
    if not main:
        return {"repo": Path(repo).resolve().name, "error": "未识别主干分支"}
    branches = collect_branches(repo, main, inspect=False)
    wt_index = worktree_index(repo, branches)
    tix_multi, features = {}, []
    for feat in find_features(repo):
        events = load_events(feat)
        issues = load_issues(repo, feat, events, wt_index)
        for it in issues:
            tix_multi.setdefault(it["id"], []).append(it)
        features.append((feat, events, issues))
    all_slugs = [(artifact_scope.scope_key(feat) if artifact_scope.campaign_id(feat) else feat.name) for feat, _, _ in features]
    bindings = load_session_bindings(repo)

    mb = branches.pop(main, None)
    rows = []
    for name, b in branches.items():
        mt = ISSUE_ID_RE.search(name)
        it = resolve_ticket(tix_multi, mt.group(0).lower(), f"{name} {b.get('worktree') or ''}") if mt else None
        r = {"name": name, "iid": mt.group(0).lower() if mt else None,
             "resolved_key": it["key"] if it else None, "status": it["status"] if it else None,
             "ahead": b["ahead"], "behind": b["behind"], "dirty": b["dirty"], "ts": b["ts"],
             "worktree": bool(b["worktree"]), "worktree_path": b["worktree"],
             "feature": (it["feature"] if it and "/campaigns/" in it["feature"] else it["feature"].split("/")[-1] if it else None) or (next((s for s in all_slugs if (artifact_scope.branch_key(Path("dev/features") / s) if "/campaigns/" in s else s) in name), None))}
        if name.startswith(("backup/", "codex/preserve")):
            r["hint"] = "residue"
            r["protected"] = True
        elif it and it["status"] == "done":
            r["hint"] = "done_residue"
        elif it and it["status"] == "merged":
            r["hint"] = "merged"
        elif not mt and r["worktree"]:
            r["hint"] = "integration"
            r["protected"] = True
        else:
            r["hint"] = "live"
        rows.append(r)

    tk = {}
    for r in rows:
        if r["hint"] != "residue" and r["resolved_key"] and r["status"] in CANON_S:
            tk.setdefault(r["resolved_key"], r)
    consumed = {id(r) for r in tk.values()}
    residue = {"backup": 0, "done": 0, "retired": 0, "other": 0}
    brows = []
    for r in rows:
        if id(r) in consumed:
            continue
        if r["hint"] == "residue":
            residue["backup" if r["name"].startswith("backup/") else "other"] += 1
        elif r["worktree"] or r["hint"] in ("integration", "merged"):
            brows.append(r)
        elif r["hint"] == "done_residue":
            residue["done"] += 1
        else:
            residue["retired"] += 1

    # 在途票、活跃/集成分支才计算完整 git 指标；done 残留只展示，清理时单独预检
    brow_ids = {id(r) for r in brows}
    active_records = [r for r in rows if id(r) in consumed
                      or (id(r) in brow_ids and r["hint"] in ("live", "integration"))]
    inspect_branches(repo, main, active_records)

    def sev_of(s):
        return {"needs-human": 0, "in-progress": 1, "mr-submitted": 2,
                "in-review": 3, "merged": 4}.get(s, 9)

    fnodes = []
    for feat, events, issues in features:
        slug = artifact_scope.scope_key(feat) if artifact_scope.campaign_id(feat) else feat.name
        inflight = [it for it in issues if it["status"] in CANON_S]
        fbrs = [r for r in brows if r["feature"] == slug]
        if not inflight and not fbrs:
            continue
        # 祖先链只在 feature 内的相关行之间算（嵌套不跨 feature），用 for-each-ref --merged 从 O(M*K) 降到 M 次 git 调用
        rel = list(dict.fromkeys(
            [r["name"] for r in fbrs]
            + [tk[it["key"]]["name"] for it in inflight if it["key"] in tk and tk[it["key"]]]))
        rel_set = set(rel)
        anc = {n: set() for n in rel}
        # 只需为在途/集成子节点找父；64 个 done 残留之间不做无意义的两两拓扑检查
        active_children = ({r["name"] for r in fbrs if r["hint"] in ("live", "integration", "merged")}
                           | {tk[it["key"]]["name"] for it in inflight
                              if it["key"] in tk and tk[it["key"]]})
        active_list = [b for b in rel if b in active_children]
        if len(rel) > 1 and active_list:
            def ancestors_of(b):
                rc = git_run(repo, "for-each-ref", "--merged", "refs/heads/" + b,
                             "refs/heads", "--format=%(refname:short)")
                if rc and rc.returncode == 0:
                    merged_refs = {ln.strip() for ln in rc.stdout.splitlines() if ln.strip()}
                    return b, (merged_refs & rel_set) - {b}
                found = set()
                for a in rel:
                    if a == b:
                        continue
                    chk = git_run(repo, "merge-base", "--is-ancestor", a, b)
                    if chk and chk.returncode == 0:
                        found.add(a)
                return b, found

            if len(active_list) == 1:
                b, found = ancestors_of(active_list[0])
                anc[b].update(found)
            else:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(GIT_WORKERS, len(active_list))) as pool:
                    for b, found in pool.map(ancestors_of, active_list):
                        anc[b].update(found)

        def nearest_displayed(n, displayed):
            cands = [c for c in anc.get(n, ()) if c in displayed and c != n]
            if not cands:
                return None
            deep = [c for c in cands if not any(c in anc.get(o, ()) for o in cands if o != c)]
            return sorted(deep, key=len)[0] if deep else sorted(cands, key=len)[0]

        counts = dict.fromkeys(KEYS, 0)
        counts["total"] = len(issues)
        for it in issues:
            k = {"done": "done", "merged": "merged", "in-progress": "run", "in-review": "review",
                 "mr-submitted": "mr", "needs-human": "human", "confirmed": "ready"}.get(it["status"])
            if k:
                counts[k] += 1
        agents = sorted({b["host"] for b in bindings if not b["paused"] and (b["feature"] if artifact_scope.campaign_id(feat) else b["feature"].split("/")[-1]) == slug})
        # 需求态与「开发中」视图同一判定：无在制票即非开发中，呈现时须弱化并标明原因
        retired = sum(1 for it in issues if it.get("closed_as"))
        if inflight:
            fstate = None
        elif retired:
            fstate = "closed"
        elif counts["ready"]:
            fstate = "ready"
        else:
            fstate = "done"

        def ticket_node(it, r):
            p = (it.get("probe") or {})
            return {"kind": "ticket", "id": it["id"], "key": it["key"], "title": it["title"][:44],
                    "feature": it["feature"], "issue_path": it["issue_path"],
                    "status": it["status"], "age_ts": p.get("ts"), "round": (p.get("round") or "")[:56],
                    "verify_fails": it["verify_fails"], "review_rounds": it.get("review_rounds", 0),
                    "human_note": it.get("human_note", ""), "decision": it.get("decision"),
                    "contract_error": it.get("contract_error"),
                    "branch": ({"name": r["name"], "ahead": r["ahead"], "behind": r["behind"],
                                "dirty": r["dirty"], "ts": r["ts"]} if r else None), "children": []}

        nodes_by_name = {}
        displayed = {r["name"] for r in fbrs}
        for r in sorted(fbrs, key=lambda r: -r["ts"]):
            nodes_by_name[r["name"]] = {"kind": "branch", "name": r["name"], "iid": r["iid"],
                                        "resolved_key": r.get("resolved_key"), "protected": bool(r.get("protected")),
                                        "feature": slug, "status": r["status"],
                                        "hint": {"integration": "集成", "merged": "已合入保留"}.get(r["hint"], "残留可删"),
                                        "ahead": r["ahead"], "behind": r["behind"], "dirty": r["dirty"],
                                        "ts": r["ts"], "children": []}
        top = []
        for r in fbrs:
            node = nodes_by_name[r["name"]]
            pn = nearest_displayed(r["name"], displayed)
            if pn and pn != r["name"]:
                nodes_by_name[pn]["children"].append(node)
            else:
                top.append(node)
        for it in sorted(inflight, key=lambda x: (sev_of(x["status"]), x["id"])):
            r = tk.get(it["key"])
            node = ticket_node(it, r)
            pn = nearest_displayed(r["name"], displayed) if r else None
            if pn:
                nodes_by_name[pn]["children"].append(node)
            else:
                top.append(node)
        fnodes.append({"kind": "feature", "slug": slug, "agents": agents, "counts": counts,
                       "closed": not bool(inflight), "fstate": fstate,
                       "sev": min(sev_of(it["status"]) for it in inflight) if inflight else 9,
                       "children": top})

    fnodes.sort(key=lambda f: (f["sev"], f["slug"]))
    for r in sorted(brows, key=lambda r: -r["ts"]):
        if r["feature"] is None:
            fnodes.append({"kind": "branch", "name": r["name"], "iid": r["iid"], "status": r["status"],
                           "resolved_key": r.get("resolved_key"), "protected": bool(r.get("protected")),
                           "hint": {"integration": "集成", "merged": "已合入保留"}.get(r["hint"], ""),
                           "ahead": r["ahead"], "behind": r["behind"], "dirty": r["dirty"], "ts": r["ts"],
                           "children": []})

    def flatten(nodes, last_flags):
        out = []
        for i, n in enumerate(nodes):
            last = i == len(nodes) - 1
            kids = n.get("children") or []
            n2 = {k: v for k, v in n.items() if k != "children"}
            n2["prefix"] = "".join("│  " if not lf else "   " for lf in last_flags) + ("└─ " if last else "├─ ")
            out.append(n2)
            if kids:
                out += flatten(kids, last_flags + (last,))
        return out

    return {"repo": Path(repo).resolve().name, "stall_min": stall_min,
            "sessions": bindings,
            "generated": now, "hygiene": sum(1 for _, _, issues in features
                                             for it in issues if it["status"] not in CANON_S and it["status"] != "done"),
            "main": {"name": main, "sha": mb["sha"], "ts": mb["ts"]} if mb else None,
            "tree": flatten(fnodes, ()), "residue": residue}


def payload_command(args):
    repo = pick_repo(args)
    import json as _json
    print(_json.dumps(build_tree_payload(repo, args.stall_min), ensure_ascii=False))


# ---------- 开发中泳道 payload（横向泳道视图数据源） ----------

def _norm_feature_key(value):
    return re.sub(r"[\s/]+", "", str(value or "")).lower()


def _yaml_values(value):
    if not value:
        return []
    if not isinstance(value, list):
        value = [value]
    return [str(v).strip().strip("'\"") for v in value if str(v).strip().strip("'\"")]


def _split_external_ref(ref):
    """external-blocked-by 值形态：`模块/slug#issue-N`、`slug/issue-N`、非 issue 里程碑。
    返回 (feature 标签, 归一化 issue id)；非 issue 引用返回 (原值, None)。"""
    ref = str(ref).strip().strip("'\"")
    if "#" in ref:
        label, _, iid = ref.partition("#")
    elif "/" in ref and ISSUE_ID_RE.fullmatch(ref.rpartition("/")[2] or ""):
        label, _, iid = ref.rpartition("/")
    else:
        return ref, None
    iid = iid.strip()
    if iid and ISSUE_ID_RE.fullmatch(iid):
        return label.strip(), iid.lower()
    return ref, None


def _event_ts(ev):
    if not ev:
        return None
    ts = ev.get("_ts") or parse_ts(ev.get("ts"))
    if not ts and ev.get("ts"):
        try:
            ts = datetime.fromisoformat(str(ev["ts"]).replace("Z", "+00:00")).timestamp()
        except ValueError:
            ts = None
    return ts


def _done_ts(events, issue_id, text):
    """完结时间：accepted（feature 验收）优先；历史 done 票回退 merged 事件；
    再回退票 status 行内注释日期（`done  # 2026-10-12 合并…`）。
    三者都没有返回 None——由 UI 按「未知即过期」处理。"""
    ev = last_event(events, issue_id, "accepted")
    if ev:
        ts = _event_ts(ev)
        if ts:
            return ts
    ev = last_event(events, issue_id, "merged")
    if ev:
        ts = _event_ts(ev)
        if ts:
            return ts
    m = re.search(r"^status:\s*done[^\n]*?(\d{4}-\d{2}-\d{2})", text or "", re.M)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d").timestamp()
        except ValueError:
            return None
    return None


def build_swim_payload(repo, now=None, sessions=None):
    """开发中泳道 payload：需求×issue 横向依赖图。
    只做 1 次分支名枚举（不做祖先链 / ahead-dirty），依赖全部显式：
    internal=blocked-by（同需求内解析）、external=external-blocked-by、
    body=正文「外部前置/外部依赖」（带 文件:行 证据）、milestone=非 issue 引用。
    目标缺失的引用保留 resolved=false，不把裸票号猜到别的需求上。"""
    now = now or time.time()
    repo = Path(repo)
    if sessions is None:
        sessions = load_session_bindings(repo)
    meta, tix_multi = [], {}
    for feat in find_features(repo):
        feature_id = artifact_scope.scope_key(feat)
        events = load_events(feat)
        rows = load_issues(repo, feat, events, {}, with_probe=False, keep_text=True)  # 泳道不做 worktree/impl 探针，单次读盘复用正文
        meta.append((feature_id, feat, events, rows))
        for it in rows:
            tix_multi.setdefault(it["id"], []).append(it)

    # 分支名 → 票：名称级弱线索（宿主前缀 + 票号作用域消歧），失败退回票文件 branch 字段
    branch_hint = {}
    try:
        main = detect_main_branch(repo)
        if main:
            r = git_run(repo, "for-each-ref", "refs/heads", "--format=%(refname:short)")
            if r is not None and r.returncode == 0:
                for name in (ln.strip() for ln in r.stdout.splitlines()):
                    m = ISSUE_ID_RE.search(name)
                    if not m:
                        continue
                    it = resolve_ticket(tix_multi, m.group(0).lower(), name)
                    if it:
                        branch_hint.setdefault(it["key"], name)
    except Exception:
        branch_hint = {}

    def agent_rows(it, events):
        out = []
        fm_dispatch = it["fm"].get("dispatch")
        if not isinstance(fm_dispatch, dict):
            fm_dispatch = {}
        host = str(fm_dispatch.get("host") or "").strip()
        model = str(fm_dispatch.get("model") or "").strip()
        if not host:
            ev = last_event(events, it["id"], "dispatch")
            if ev:
                host = str(ev.get("host") or "").strip()
                model = str(ev.get("model") or "").strip()
        if host:
            out.append({"host": host, "source": "dispatch", "issue": it["id"], "model": model})
        for b in sessions:
            if not b.get("paused") and b.get("feature") == it["feature"] and b.get("issue") == it["id"]:
                out.append({"host": b["host"], "source": "session", "issue": it["id"], "title": b.get("title") or ""})
        branch = branch_hint.get(it["key"]) or str(it["fm"].get("branch") or "").strip() or None
        if branch:
            prefix = branch.split("/", 1)[0].lower()
            if prefix in BRANCH_HOSTS:
                out.append({"host": prefix, "source": "branch", "issue": it["id"], "branch": branch})
        return out, branch

    features_out, issues_by_uid, it_by_uid = [], {}, {}
    for feature_id, feat, events, rows in meta:
        counts = dict.fromkeys(("total", "done", "merged", "run", "review", "mr",
                                "human", "ready", "other"), 0)
        counts["total"] = len(rows)
        fissues = []
        for it in rows:
            k = {"done": "done", "merged": "merged", "in-progress": "run", "in-review": "review",
                 "mr-submitted": "mr", "needs-human": "human", "confirmed": "ready"}.get(it["status"], "other")
            counts[k] += 1
            agents, branch = agent_rows(it, events)
            try:
                rel_path = str(Path(it["issue_path"]).relative_to(repo))
            except ValueError:
                rel_path = it["issue_path"]
            uid = f"{feature_id}#{it['id']}"
            node = {"uid": uid, "id": it["id"], "key": it["key"], "feature": feature_id,
                    "title": it["title"], "status": it["status"], "issue_path": rel_path,
                    "branch": branch, "agents": agents,
                    "verify_fails": it.get("verify_fails", 0),
                    "human_note": it.get("human_note", ""),
                    "decision": it.get("decision"), "contract_error": it.get("contract_error"),
                    "review_rounds": it.get("review_rounds", 0)}
            if it["status"] == "merged":
                node["merged_ts"] = _event_ts(last_event(events, it["id"], "merged"))
                node["merged_target"] = it.get("merged_target") or ""
                node["merged_commit"] = it.get("merged_commit") or ""
            if it["status"] == "done":
                txt = it.get("_text")
                if txt is None:
                    try:
                        txt = Path(it["issue_path"]).read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        txt = ""
                node["done_ts"] = _done_ts(events, it["id"], txt)
            fissues.append(node)
            issues_by_uid[uid] = node
            it_by_uid[uid] = it
        feature_agents, seen = [], set()
        for node in fissues:
            if node["status"] in CANON_STATUSES:
                for a in node["agents"]:
                    kk = (a["host"], a["source"], a.get("issue"))
                    if kk not in seen:
                        seen.add(kk)
                        feature_agents.append(a)
        for b in sessions:
            if not b.get("paused") and b.get("feature") == feature_id:
                kk = (b["host"], "session", b.get("issue"))
                if kk not in seen:
                    seen.add(kk)
                    feature_agents.append({"host": b["host"], "source": "session",
                                           "issue": b.get("issue"), "title": b.get("title") or ""})
        # 需求态三分类（与分支树同一口径）：closed=有已关闭/退役票；ready=仅剩可派发；done=全部完结
        retired = sum(1 for it in rows if it.get("closed_as"))
        active = any(n["status"] in CANON_STATUSES for n in fissues)
        if active:
            fstate = None
        elif retired:
            fstate = "closed"
        elif counts["ready"]:
            fstate = "ready"
        else:
            fstate = "done"
        features_out.append({"id": feature_id, "module": artifact_scope.feature_root(feat).parent.name, "slug": artifact_scope.feature_root(feat).name, "campaign": artifact_scope.campaign_id(feat),
                             "active": active, "fstate": fstate,
                             "counts": counts, "agents": feature_agents, "issues": fissues})

    by_key, by_slug = {}, {}
    for f in features_out:
        by_key.setdefault(_norm_feature_key(f["id"]), []).append(f["id"])
        by_slug.setdefault(_norm_feature_key(f["slug"]), []).append(f["id"])

    def match_feature(label):
        key = _norm_feature_key(label)
        if not key:
            return None
        for table in (by_key, by_slug):
            hits = table.get(key)
            if hits and len(hits) == 1:
                return hits[0]
        return None

    edges = []

    def add_edge(src, target_uid, target_feature, kind, origin, ref, evidence=""):
        edges.append({"from": src["uid"], "from_feature": src["feature"], "to": target_uid,
                      "to_feature": target_feature, "kind": kind, "origin": origin,
                      "ref": str(ref), "resolved": bool(target_uid), "evidence": evidence})

    for uid, it in it_by_uid.items():
        node = issues_by_uid[uid]
        for ref in (it["blocked_by"] or []):
            ref = str(ref).strip().strip("'\"")
            if not ref:
                continue
            target = issues_by_uid.get(f"{node['feature']}#{ref.lower()}")
            add_edge(node, target["uid"] if target else None, node["feature"], "internal", "blocked-by", ref)
        for ref in _yaml_values(it["fm"].get("external-blocked-by")):
            label, iid = _split_external_ref(ref)
            if iid is None:
                add_edge(node, None, None, "milestone", "external-blocked-by", ref)
                continue
            tf = match_feature(label)
            target = issues_by_uid.get(f"{tf}#{iid}") if tf else None
            add_edge(node, target["uid"] if target else None, tf, "external", "external-blocked-by", ref)
        text = it.get("_text")
        if text is None:
            try:
                text = Path(it["issue_path"]).read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
        if len(text) <= 200_000:
            for lineno, line in enumerate(text.splitlines(), 1):
                m = EXTERNAL_BODY_RE.search(line)
                if not m:
                    continue
                tf = match_feature(m.group(1))
                target = issues_by_uid.get(f"{tf}#{m.group(2).lower()}") if tf else None
                add_edge(node, target["uid"] if target else None, tf, "body", "正文外部前置",
                         f"{tf or m.group(1).strip()}#{m.group(2).lower()}",
                         f"{node['issue_path']}:{lineno} {line.strip()[:200]}")

    cross = [e for e in edges if e["kind"] in ("external", "body")]
    stats = {
        "features": len(features_out),
        "issues": len(issues_by_uid),
        "developing_features": sum(1 for f in features_out if f["active"]),
        "active_issues": sum(1 for n in issues_by_uid.values() if n["status"] in CANON_STATUSES),
        "internal_edges": sum(1 for e in edges if e["kind"] == "internal"),
        "missing_internal": sum(1 for e in edges if e["kind"] == "internal" and not e["resolved"]),
        "cross_issue_refs": len(cross),
        "resolved_cross": sum(1 for e in cross if e["resolved"]),
        "unresolved_cross": sum(1 for e in cross if not e["resolved"]),
        "milestone_refs": sum(1 for e in edges if e["kind"] == "milestone"),
    }
    return {"repo": repo.name, "generated": now,
            "generated_label": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S %z"),
            "stats": stats, "features": features_out, "dependencies": edges}


def swim_command(args):
    repo = pick_repo(args)
    import json as _json
    print(_json.dumps(build_swim_payload(repo), ensure_ascii=False))




# ---------- 冷启动续跑摘要包（resume-pack） ----------

def _active_integration_dir(feat):
    integ = Path(feat) / "integration"
    if not integ.is_dir():
        return integ
    markers = ("feature-review-receipt.json", "review-receipt.json", "candidate.json")
    candidates = []
    direct_mtimes = [(integ / name).stat().st_mtime for name in markers if (integ / name).is_file()]
    if direct_mtimes:
        candidates.append((max(direct_mtimes), 0, "", integ))
    for child in integ.iterdir():
        if not child.is_dir() or child.is_symlink() or child.name in ("raw", "stack-sources"):
            continue
        mtimes = [(child / name).stat().st_mtime for name in markers if (child / name).is_file()]
        if mtimes:
            candidates.append((max(mtimes), 1, child.name, child))
    if candidates:
        candidates.sort(reverse=True)
        return candidates[0][3]
    return integ


def build_resume_pack(repo, feature_dir=None):
    """Compact cold-start context pack for a resumed/new session (replaces full re-reads)."""
    repo = Path(repo).resolve()
    features = [Path(feature_dir).resolve()] if feature_dir else find_features(repo)
    campaigns = []
    for feat in features:
        if not feat.is_dir():
            continue
        events = load_events(feat)
        issues = load_issues(repo, feat, events, {}, with_probe=False)
        counts = {}
        in_progress, next_runnable, merged_ids = [], [], []
        for item in issues:
            st = item.get("status") or "unknown"
            counts[st] = counts.get(st, 0) + 1
            if st in ("in-progress", "in-review", "mr-submitted", "needs-human"):
                in_progress.append({"id": item["id"], "status": st, "title": item.get("title", ""), "path": item.get("issue_path")})
            elif st == "confirmed":
                if item.get("ready"):
                    next_runnable.append({"id": item["id"], "title": item.get("title", ""), "path": item.get("issue_path")})
            elif st == "merged":
                merged_ids.append(item["id"])
        active_decisions = []
        try:
            import artifact_scope, human_decision
            scope = artifact_scope.scope_key(feat)
            active_decisions = [
                {"id": d.get("id"), "status": d.get("status"), "issue": (d.get("scope") or {}).get("issue"), "question": d.get("question")}
                for d in human_decision.active_for_feature(repo, scope)
            ]
        except Exception:
            pass
        integ_dir = _active_integration_dir(feat)
        cand_info = None
        cand_path = integ_dir / "candidate.json"
        if not cand_path.is_file() and integ_dir != feat / "integration":
            cand_path = feat / "integration" / "candidate.json"
        if cand_path.is_file():
            try:
                cand = json.loads(cand_path.read_text(encoding="utf-8"))
                cand_info = {
                    "candidate": cand.get("candidate"),
                    "branch": cand.get("integration_branch"),
                    "mode": cand.get("mode"),
                    "merged_commit": cand.get("merged_commit"),
                }
            except (OSError, ValueError):
                pass
        open_findings = []
        receipt_candidates = [
            integ_dir / "feature-review-receipt.json",
            integ_dir / "review-receipt.json",
        ]
        if integ_dir != feat / "integration":
            receipt_candidates.extend([
                feat / "integration" / "feature-review-receipt.json",
                feat / "integration" / "review-receipt.json",
            ])
        rr_path = next((p for p in receipt_candidates if p.is_file()), None)
        if rr_path is not None:
            try:
                rr_doc = json.loads(rr_path.read_text(encoding="utf-8"))
                open_findings = [
                    {"id": f.get("id"), "severity": f.get("severity"), "location": f.get("location"), "message": f.get("message")}
                    for f in (rr_doc.get("findings") or []) if f.get("status") != "closed"
                ]
            except (OSError, ValueError):
                pass
        specs = sorted(str(s.relative_to(repo)) for s in feat.glob("*tech-spec*.md"))
        plan_file = feat / "acceptance-plan.yaml"
        campaigns.append({
            "feature_dir": str(feat.relative_to(repo)) if feat.is_relative_to(repo) else str(feat),
            "counts": counts,
            "in_progress": in_progress,
            "next_runnable": next_runnable,
            "merged": merged_ids,
            "active_decisions": active_decisions,
            "latest_candidate": cand_info,
            "open_findings": open_findings,
            "key_files": specs + ([str(plan_file.relative_to(repo))] if plan_file.is_file() else []),
        })
    return {"repo": str(repo), "campaigns": campaigns}


def resume_pack_command(args):
    repo = pick_repo(args)
    pack = build_resume_pack(repo, feature_dir=args.feature_dir)
    if args.verbose:
        print(json.dumps(pack, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(pack, ensure_ascii=False, separators=(",", ":")))


# ---------- 授权清场与崩溃恢复（永不合并代码） ----------

def find_ticket(repo, issue, key=None):
    """Resolve exactly one main-worktree ticket and attach its feature directory."""
    repo_path = Path(repo).resolve()
    issue_str = str(issue)
    cand_path = Path(issue_str)
    if not cand_path.is_absolute():
        cand_path = repo_path / cand_path
    try:
        resolved_cand = cand_path.resolve()
    except OSError:
        resolved_cand = None
    features = find_features(repo_path)
    if (resolved_cand is not None and resolved_cand.suffix == ".md"
            and resolved_cand.is_file() and resolved_cand.parent.name == "issues"):
        feat_resolved = resolved_cand.parent.parent.resolve()
        feat_match = next((feat for feat in features if feat.resolve() == feat_resolved), None)
        if feat_match is not None:
            for item in load_issues(repo_path, feat_match, load_events(feat_match), {}, with_probe=False):
                if str(Path(item["issue_path"]).resolve()) == str(resolved_cand):
                    if key and item["key"] != key:
                        return None
                    value = dict(item)
                    value["feature_dir"] = str(feat_match)
                    return value
    target_resolved = str(resolved_cand) if resolved_cand is not None else str((repo_path / issue_str).resolve())
    matches = []
    for feat in features:
        for item in load_issues(repo_path, feat, load_events(feat), {}, with_probe=False):
            if item["id"] != issue and item["key"] != issue and str(Path(item["issue_path"]).resolve()) != target_resolved:
                continue
            if key and item["key"] != key:
                continue
            value = dict(item)
            value["feature_dir"] = str(feat)
            matches.append(value)
    if len(matches) == 1:
        return matches[0]
    return None


def cleanup_plan(repo, branch=None, issue=None, feature_dir=None, intent="close",
                 operation_id=None, authorize=True, round=None):
    """Build/preview a v2 plan. ``branch`` remains only an internal resolver input."""
    import progress_cleanup as pc
    repo = Path(repo).resolve()
    if feature_dir is not None:
        return pc.make_plan(repo, feature_dir=feature_dir, intent=intent,
                            operation_id=operation_id, authorize=authorize, round=round)
    ticket = find_ticket(repo, issue) if issue else None
    if issue and not ticket:
        return {"ok": False, "eligible": False, "error": f"票号不存在或不唯一：{issue}",
                "reason": f"票号不存在或不唯一：{issue}"}
    if not ticket and branch:
        candidates = []
        for feat in find_features(repo):
            for item in load_issues(repo, feat, load_events(feat), {}, with_probe=False):
                if pc._branch_matches(dict(item, feature_dir=str(feat)), branch):
                    value = dict(item)
                    value["feature_dir"] = str(feat)
                    candidates.append(value)
        if len(candidates) == 1:
            ticket = candidates[0]
    if not ticket:
        return {"ok": False, "eligible": False, "error": "需要可唯一归属的 issue 或 feature-dir",
                "reason": "需要可唯一归属的 issue 或 feature-dir"}
    return pc.make_plan(repo, ticket=ticket, intent=intent,
                        operation_id=operation_id, authorize=authorize)


def _cleanup_error(exc):
    return {"ok": False, "state": "protected" if getattr(exc, "protected", False) else "needs-attention",
            "error": str(exc), "code": getattr(exc, "code", "cleanup-failed"),
            "stale": getattr(exc, "code", None) == "stale",
            "protected": bool(getattr(exc, "protected", False))}


def close_clean_command(args):
    import progress_cleanup as pc
    try:
        if args.apply and (not args.operation_id or not args.confirm):
            raise pc.CleanupError("--apply 必须同时提供 --operation-id 与 --confirm", code="invalid-confirmation")
        if not args.apply:
            plan = cleanup_plan(pick_repo(args), issue=args.issue, feature_dir=args.feature_dir,
                                intent=args.intent, operation_id=args.operation_id,
                                round=getattr(args, "round", None))
            print(json.dumps(pc.public_plan(plan), ensure_ascii=False))
            if not plan.get("eligible"):
                sys.exit(1)
            return
        result = pc.apply_operation(pick_repo(args), args.operation_id, args.confirm)
        print(json.dumps(result, ensure_ascii=False))
        if not result.get("ok"):
            sys.exit(1)
    except (pc.CleanupError, OSError, ValueError) as exc:
        print(json.dumps(_cleanup_error(exc), ensure_ascii=False))
        sys.exit(1)


def _read_delivery_operations(repo, operation_id=None):
    """Delegate ticket/rebase/feature discovery to delivery's read-only API."""
    import delivery
    return delivery.discover_operations(repo, operation_id)


def _read_human_decisions(repo, operation_id=None):
    import human_decision
    packets = human_decision.list(repo, active=True)
    if operation_id:
        packets = [packet for packet in packets if packet.get("id") == operation_id]
    contract_errors = []
    for feature in find_features(repo):
        for item in load_issues(repo, feature, load_events(feature), {}, with_probe=False):
            if item.get("contract_error"):
                contract_errors.append({"issue": item["id"], "feature": item["feature"],
                                        "error": item["contract_error"]})
    unknown_routes = [{"decision_id": packet.get("id"), "route_id": (packet.get("route") or {}).get("route_id")}
                      for packet in packets if packet.get("status") == "routing"]
    return {"kind": "human_decision", "ok": not contract_errors and not unknown_routes,
            "applied": False, "active": packets, "unknown_routes": unknown_routes,
            "state": "needs-attention" if unknown_routes or contract_errors else "observed",
            "contract_errors": contract_errors}


def aggregate_reconcile(repo, operation_id=None):
    """Read-only aggregate; every provider failure is surfaced in its own category."""
    import progress_cleanup as pc
    import integration_runtime
    categories = {}
    readers = {
        "cleanup": lambda: pc.reconcile_operations(repo, operation_id, apply=False),
        "delivery": lambda: _read_delivery_operations(repo, operation_id),
        "human_decision": lambda: _read_human_decisions(repo, operation_id),
        "runtime": lambda: integration_runtime.reconcile(repo, apply=False),
    }
    for kind, reader in readers.items():
        try:
            result = reader()
            if not isinstance(result, dict):
                raise ValueError("provider returned a non-object")
            if kind == "cleanup" and not result.get("operations") and not result.get("error"):
                result["ok"] = True  # no cleanup journals is a valid empty observation
            categories[kind] = result
        except Exception as exc:
            categories[kind] = {"kind": kind, "ok": False, "applied": False,
                                "state": "needs-attention", "error": str(exc)}
    errors = [{"kind": kind, "error": value["error"]}
              for kind, value in categories.items() if value.get("error")]
    for kind, value in categories.items():
        for route in value.get("unknown_routes") or []:
            errors.append({"kind": kind, "error": "宿主路由结果未知，需要原宿主对账", **route})
    needs_attention = bool(errors) or any(value.get("ok") is not True for value in categories.values())
    return {"ok": not needs_attention,
            "applied": False, "categories": categories, "errors": errors,
            "state": "needs-attention" if needs_attention else "observed"}


def apply_reconcile(repo, args):
    """Apply only an explicitly selected provider category."""
    kind = args.kind
    if not kind:
        raise ValueError("reconcile --apply 必须显式指定 --kind cleanup|delivery|human_decision|runtime")
    try:
        if kind == "cleanup":
            if not args.operation_id:
                raise ValueError("cleanup 恢复需要 operation-id")
            import progress_cleanup as pc
            return pc.reconcile_operations(repo, args.operation_id, apply=True)
        if kind == "delivery":
            candidate_path = getattr(args, "candidate_path", None)
            context = getattr(args, "context", None)
            if not candidate_path and not context:
                raise ValueError("delivery 恢复需要 --context ticket-context.json 或 --candidate-path candidate.json --candidate-repo WORKTREE")
            if candidate_path and not getattr(args, "candidate_repo", None):
                raise ValueError("feature delivery 恢复需要 --candidate-repo")
            import delivery
            result = delivery.reconcile_operations(
                repo, getattr(args, "operation_id", None), apply=True,
                context=context, candidate_path=candidate_path,
                candidate_repo=getattr(args, "candidate_repo", None),
                main_repo=repo, strategy=getattr(args, "strategy", None))
        elif kind == "human_decision":
            import human_decision
            result = human_decision.reconcile(repo, args.feature, main_session=True)
        elif kind == "runtime":
            import integration_runtime
            result = integration_runtime.reconcile(repo, args.operation_id, args.candidate, apply=True)
        else:
            raise ValueError("未知 reconcile 类别：" + kind)
        if not isinstance(result, dict):
            raise ValueError("provider returned a non-object")
        result.setdefault("kind", kind)
        result.setdefault("applied", True)
        result.setdefault("ok", result.get("state") == "completed")
        return result
    except Exception as exc:
        return {"kind": kind, "ok": False, "applied": True,
                "state": "needs-attention", "error": str(exc)}


def reconcile_command(args):
    import progress_cleanup as pc
    try:
        if args.apply and not args.kind:
            raise pc.CleanupError("reconcile --apply 必须显式指定 --kind", code="invalid-operation")
        result = (apply_reconcile(pick_repo(args), args) if args.apply
                  else aggregate_reconcile(pick_repo(args), args.operation_id))
        print(json.dumps(result, ensure_ascii=False))
        if args.apply and not result.get("ok"):
            sys.exit(1)
    except (pc.CleanupError, OSError, ValueError) as exc:
        print(json.dumps(_cleanup_error(exc), ensure_ascii=False))
        sys.exit(1)


# ---------- 入口 ----------

def main():
    ap = argparse.ArgumentParser(
        prog="progress",
        description="单仓库开发调度台（原型）：需求进度 + 分支树 + 跨 agent 聚合 + 事件流回放。"
                    "在项目仓库根目录裸跑即出状态句。")
    sub = ap.add_subparsers(dest="cmd")

    p1 = sub.add_parser("status", help="状态句 + 在制票活性行（需求/票进度）")
    p1.add_argument("--registry", help="项目注册表 yml（可选，默认单仓库）")
    p1.add_argument("--repo", help="仓库根目录（默认从当前目录向上找）")
    p1.add_argument("--project", help="只看某个注册项目")
    p1.add_argument("--stall-min", type=int, default=STALL_DEFAULT_MIN, help="无动静判卡阈值（分钟）")
    p1.set_defaults(func=status_command)

    p2 = sub.add_parser("tree", help="分支树：main + feat 分支 × 票状态 × 宿主 × 活性")
    p2.add_argument("--repo", help="仓库根目录（默认从当前目录向上找）")
    p2.add_argument("--stall-min", type=int, default=STALL_DEFAULT_MIN, help="无动静判卡阈值（分钟）")
    p2.set_defaults(func=tree_command)

    p3 = sub.add_parser("hosts", help="跨 agent 聚合：按宿主·模型汇总在制 / 产出 / 异常")
    p3.add_argument("--repo", help="仓库根目录（默认从当前目录向上找）")
    p3.add_argument("--hours", type=float, default=24, help="产出统计窗口（小时，默认 24）")
    p3.add_argument("--stall-min", type=int, default=STALL_DEFAULT_MIN, help="无动静判卡阈值（分钟）")
    p3.set_defaults(func=hosts_command)

    p4 = sub.add_parser("replay", help="事件流时间线回放")
    p4.add_argument("--registry", help="项目注册表 yml（可选）")
    p4.add_argument("--repo", help="仓库根目录（默认从当前目录向上找）")
    p4.add_argument("--project", help="只看某个注册项目")
    p4.add_argument("--host", help="只看某宿主")
    p4.add_argument("--issue", help="只看某票")
    p4.add_argument("--hours", type=float, default=12, help="回放最近 N 小时（默认 12）")
    p4.set_defaults(func=replay_command)

    p6 = sub.add_parser("payload", help="树形 payload JSON（DSH 插件 / 富渲染数据源）")
    p6.add_argument("--repo", help="仓库根目录（默认从当前目录向上找）")
    p6.add_argument("--stall-min", type=int, default=STALL_DEFAULT_MIN, help="无动静判卡阈值（分钟）")
    p6.set_defaults(func=payload_command)

    p9 = sub.add_parser("swim", help="开发中泳道 payload JSON：需求×issue 横向依赖图")
    p9.add_argument("--repo", help="仓库根目录（默认从当前目录向上找）")
    p9.set_defaults(func=swim_command)

    p10 = sub.add_parser("resume-pack", help="冷启动续跑紧凑上下文包（替代全量重读与事件回放）")
    p10.add_argument("--repo", help="仓库根目录（默认从当前目录向上找）")
    p10.add_argument("--feature-dir", help="限定单个 campaign 目录")
    p10.add_argument("--verbose", action="store_true")
    p10.set_defaults(func=resume_pack_command)

    p7 = sub.add_parser("close-and-clean", help="授权收尾/丢弃清理与 merged 票释放 worktree：默认 preview；apply 需 operation-id + confirm")
    p7.add_argument("--repo", help="仓库根目录（默认从当前目录向上找）")
    target = p7.add_mutually_exclusive_group(required=True)
    target.add_argument("--issue", help="票文件 stem 或票号")
    target.add_argument("--feature-dir", help="已 feature-merged 的主工作区需求目录")
    p7.add_argument("--round", help="--feature-dir 为多轮复用目录时指定本轮 round 名（与 freeze --round 一致）")
    p7.add_argument("--intent", choices=["close", "discard", "release-worktree"], default="close")
    p7.add_argument("--apply", action="store_true", help="执行；缺省只 preview 并授权 journal")
    p7.add_argument("--operation-id", help="preview 返回的授权操作 ID")
    p7.add_argument("--confirm", help="preview 返回的完整状态确认指纹")
    p7.set_defaults(func=close_clean_command)



    p8 = sub.add_parser("reconcile", help="默认只读聚合 cleanup/delivery/human_decision/runtime；--apply 需显式 --kind")
    p8.add_argument("--repo", help="仓库根目录（默认从当前目录向上找）")
    p8.add_argument("--operation-id", help="cleanup operation / runtime service 或 lease ID")
    p8.add_argument("--kind", choices=["cleanup", "delivery", "human_decision", "runtime"],
                    help="恢复类别；只在 --apply 时使用")
    p8.add_argument("--context", help="delivery 恢复所需 ticket-context.json")
    p8.add_argument("--feature", help="human_decision 只恢复指定 module/slug")
    p8.add_argument("--candidate", help="runtime 恢复所需的完整 candidate OID")
    p8.add_argument("--candidate-path", help="delivery feature 的 candidate.json 路径")
    p8.add_argument("--candidate-repo", help="delivery feature 的集成 worktree")
    p8.add_argument("--strategy", choices=["no-ff", "squash"], default="no-ff",
                    help="delivery feature 的原授权合并策略")
    p8.add_argument("--apply", action="store_true", help="恢复已授权 journal，不生成新授权")
    p8.set_defaults(func=reconcile_command)

    args = ap.parse_args()
    if not args.cmd:
        args.cmd = "status"
        args.registry = None
        args.repo = None
        args.project = None
        args.stall_min = STALL_DEFAULT_MIN
        args.func = status_command
    args.func(args)


if __name__ == "__main__":
    main()
