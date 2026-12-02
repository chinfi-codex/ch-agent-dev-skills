#!/usr/bin/env python3
"""swim 数据层测试：开发中判定、依赖显式分类（结构化/正文/里程碑/缺失）与 agent 来源标注。"""
import json
import os
import sys
import contextlib
import io
from datetime import datetime, timezone
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
import progress

ISSUE = "---\nissue-id: {iid}\ntitle: {title}\nstatus: {status}\n{extra}---\n\n# {title}\n{body}\n"


def write_issue(repo, module, slug, iid, title, status, extra="", body=""):
    d = repo / "dev" / "features" / module / slug / "issues"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{iid}-{title}.md").write_text(
        ISSUE.format(iid=iid, title=title, status=status, extra=extra, body=body), encoding="utf-8")


class ParseFrontmatterTest(unittest.TestCase):
    def _parse(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "issue.md"
            path.write_text(text, encoding="utf-8")
            return progress.parse_frontmatter(path)

    def test_empty_scalar_is_none_not_mapping(self):
        fm = self._parse("---\nissue-id: issue-001\ntarget-branch:\nstatus: done\n---\n")
        self.assertIsNone(fm["target-branch"])

    def test_empty_block_with_children_stays_mapping(self):
        fm = self._parse("---\nissue-id: issue-001\ndispatch:\n  host: zcode\n  attempts: 2\n---\n")
        self.assertEqual({"host": "zcode", "attempts": 2}, fm["dispatch"])

    def test_blank_block_without_children_is_none(self):
        fm = self._parse("---\nissue-id: issue-001\ndispatch:\nstatus: done\n---\n")
        self.assertIsNone(fm["dispatch"])


def edge_map(payload):
    return {(e["from"], e["to"], e["kind"]) for e in payload["dependencies"]}


class SwimFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        (self.repo / "dev").mkdir(parents=True)
        (self.repo / "dev" / "agents-config.md").write_text(
            "---\nmain-branch: main\n---\n", encoding="utf-8")
        # 需求甲：在制（issue-001 在跑）+ 已完结 issue-002 依赖 issue-001（status 注释带旧日期）
        write_issue(self.repo, "模块A", "需求甲", "issue-001", "基础", "in-progress",
                    extra="dispatch:\n  host: codex\n  model: gpt-x\n  attempts: 1\n")
        write_issue(self.repo, "模块A", "需求甲", "issue-002", "后续", "done           # 2025-01-01 旧标记",
                    extra="blocked-by: [issue-001]\n")
        # 需求乙：仅待派发（confirmed）——不算开发中；跨需求结构化依赖 + 里程碑 + 正文外部前置
        write_issue(self.repo, "模块B", "需求乙", "issue-001", "消费", "confirmed",
                    extra='external-blocked-by: ["模块A/需求甲#issue-002", "M0-merged-baseline"]\n',
                    body="\n外部前置：模块A 需求甲 issue-001 须先合入 main。\n")
        # 需求丙：全部完结，带悬空跨需求引用
        write_issue(self.repo, "模块C", "需求丙", "issue-009", "悬空", "done",
                    extra='external-blocked-by: ["模块A/需求甲#issue-999"]\n')
        # 需求丁：唯一票被关闭（deferred）→ 需求态应为 closed
        write_issue(self.repo, "模块D", "需求丁", "issue-001", "搁置", "deferred")

    def tearDown(self):
        self.tmp.cleanup()

    def swim(self, sessions=None):
        return progress.build_swim_payload(self.repo, sessions=sessions or [])

    def test_developing_only_by_issue_status(self):
        p = self.swim()
        active = [f["id"] for f in p["features"] if f["active"]]
        self.assertEqual(active, ["模块A/需求甲"])
        self.assertEqual(p["stats"]["developing_features"], 1)
        self.assertEqual(p["stats"]["active_issues"], 1)

    def test_dependency_kinds_explicit(self):
        p = self.swim()
        edges = edge_map(p)
        from_a1 = "模块A/需求甲#issue-001"
        from_b1 = "模块B/需求乙#issue-001"
        # 约定与原型一致：from=依赖声明方（后续），to=被依赖的前置；绘制时箭头 前置 → 后续
        self.assertIn(("模块A/需求甲#issue-002", from_a1, "internal"), edges)
        # 结构化跨需求：需求乙#issue-001 声明依赖 需求甲#issue-002
        self.assertIn((from_b1, "模块A/需求甲#issue-002", "external"), edges)
        # 正文外部前置（带证据）指向 issue-001
        body = [e for e in p["dependencies"] if e["kind"] == "body"]
        self.assertEqual(len(body), 1)
        self.assertEqual(body[0]["from"], from_b1)
        self.assertEqual(body[0]["to"], from_a1)
        self.assertIn("issue-001-消费.md:", body[0]["evidence"])
        self.assertIn("外部前置", body[0]["evidence"])
        # 里程碑单独成类，不伪装成 issue 节点
        ms = [e for e in p["dependencies"] if e["kind"] == "milestone"]
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["ref"], "M0-merged-baseline")
        self.assertIsNone(ms[0]["to"])
        # 悬空引用保留 resolved=false，目标 issue 号来自原文
        missing = [e for e in p["dependencies"] if e["kind"] == "external" and not e["resolved"]]
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0]["ref"], "模块A/需求甲#issue-999")
        # 可解析跨需求 = 结构化 issue-002 + 正文 issue-001；待核对 = 悬空 issue-999
        self.assertEqual(p["stats"]["resolved_cross"], 2)
        self.assertEqual(p["stats"]["unresolved_cross"], 1)
        self.assertEqual(p["stats"]["milestone_refs"], 1)

    def test_agent_sources_kept_apart(self):
        p = self.swim(sessions=[{"host": "zcode", "paused": False,
                                 "feature": "模块A/需求甲", "issue": "issue-001", "title": "x"}])
        node = next(i for f in p["features"] for i in f["issues"] if i["id"] == "issue-001"
                    and i["feature"] == "模块A/需求甲")
        sources = {(a["host"], a["source"]) for a in node["agents"]}
        self.assertIn(("codex", "dispatch"), sources)
        self.assertIn(("zcode", "session"), sources)
        feature = next(f for f in p["features"] if f["id"] == "模块A/需求甲")
        self.assertIn(("zcode", "session"), {(a["host"], a["source"]) for a in feature["agents"]})

    def test_branch_prefix_is_weak_hint(self):
        import subprocess
        for cmd in (["git", "init", "-q", "-b", "main"],
                    ["git", "config", "user.email", "t@t"],
                    ["git", "config", "user.name", "t"],
                    ["git", "commit", "--allow-empty", "-m", "init"],
                    ["git", "branch", "codex/需求甲-issue-001"]):
            subprocess.run(cmd, cwd=self.repo, check=True, capture_output=True)
        p = self.swim()
        node = next(i for f in p["features"] for i in f["issues"]
                    if i["id"] == "issue-001" and i["feature"] == "模块A/需求甲")
        branch_agents = [a for a in node["agents"] if a["source"] == "branch"]
        self.assertEqual(len(branch_agents), 1)
        self.assertEqual(branch_agents[0]["host"], "codex")
        self.assertEqual(node["branch"], "codex/需求甲-issue-001")

    def test_feature_state_alignment(self):
        """需求态三分类与「开发中」判定同源：active→None，仅可派发→ready，全完结→done，有退役票→closed"""
        p = self.swim()
        states = {f["id"]: f["fstate"] for f in p["features"]}
        self.assertIsNone(states["模块A/需求甲"])
        self.assertEqual(states["模块B/需求乙"], "ready")
        self.assertEqual(states["模块C/需求丙"], "done")
        self.assertEqual(states["模块D/需求丁"], "closed")
        active = {f["id"] for f in p["features"] if f["active"]}
        self.assertEqual(active, {"模块A/需求甲"})

    def test_done_ts_sources(self):
        """完结时间：accepted 优先，历史 done 票回退 merged；再回退 status 注释；皆无为 None"""
        from datetime import datetime
        feat = self.repo / "dev" / "features" / "模块A" / "需求甲"
        (feat / "progress.jsonl").write_text(
            '{"ts": "2026-01-02 10:00", "event": "merged", "issue": "issue-002"}\n'
            '{"ts": "2026-01-03 09:00", "event": "merged", "issue": "issue-006"}\n'
            '{"ts": "2026-01-04 11:30", "event": "accepted", "issue": "issue-006"}\n',
            encoding="utf-8")
        write_issue(self.repo, "模块E", "需求戊", "issue-001", "注释完结", "done           # 2026-01-01 合并收口")
        write_issue(self.repo, "模块A", "需求甲", "issue-006", "验收完结", "done")
        p = self.swim()
        by_uid = {i["uid"]: i for f in p["features"] for i in f["issues"]}
        self.assertEqual(by_uid["模块A/需求甲#issue-002"]["done_ts"],
                         datetime(2026, 1, 2, 10, 0).timestamp())
        self.assertEqual(by_uid["模块A/需求甲#issue-006"]["done_ts"],
                         datetime(2026, 1, 4, 11, 30).timestamp())
        self.assertEqual(by_uid["模块E/需求戊#issue-001"]["done_ts"],
                         datetime(2026, 1, 1).timestamp())
        self.assertIsNone(by_uid["模块C/需求丙#issue-009"]["done_ts"])

    def test_merged_unlocks_blocked_by_but_is_not_done(self):
        write_issue(self.repo, "模块F", "需求己", "issue-001", "已合入", "merged")
        write_issue(self.repo, "模块F", "需求己", "issue-002", "下游", "confirmed",
                    extra="blocked-by: [issue-001]\n")
        feat = self.repo / "dev" / "features" / "模块F" / "需求己"
        (feat / "progress.jsonl").write_text(json.dumps({
            "ts": "2026-01-02 10:00", "event": "merged", "issue": "issue-001",
            "target": "feat/需求己", "commit": "b" * 40}) + "\n", encoding="utf-8")
        issues = progress.load_issues(self.repo, feat, progress.load_events(feat), {})
        merged = next(it for it in issues if it["id"] == "issue-001")
        child = next(it for it in issues if it["id"] == "issue-002")
        self.assertEqual(merged["status"], "merged")
        self.assertEqual(merged["merged_target"], "feat/需求己")
        self.assertTrue(child["ready"], "merged dependency must unlock downstream")
        p = self.swim()
        feature = next(f for f in p["features"] if f["id"] == "模块F/需求己")
        self.assertEqual(feature["counts"]["merged"], 1)
        self.assertEqual(feature["counts"]["done"], 0)
        self.assertTrue(feature["active"])
        node = next(i for i in feature["issues"] if i["id"] == "issue-001")
        self.assertEqual(node["status"], "merged")
        self.assertEqual(node["merged_target"], "feat/需求己")
        self.assertEqual(node["merged_ts"], datetime(2026, 1, 2, 10, 0).timestamp())
        self.assertNotIn("done_ts", node)

    def test_progress_line_shows_merged_status(self):
        write_issue(self.repo, "模块F", "需求己", "issue-001", "已合入", "merged")
        feat = self.repo / "dev" / "features" / "模块F" / "需求己"
        (feat / "progress.jsonl").write_text(json.dumps({
            "ts": "2026-01-02 10:00", "event": "merged", "issue": "issue-001",
            "target": "feat/需求己", "commit": "b" * 40}) + "\n", encoding="utf-8")
        it = progress.load_issues(self.repo, feat, progress.load_events(feat), {})[0]
        line, mark = progress.issue_line(it, datetime(2026, 1, 2, 12, 0).timestamp(), 30)
        self.assertIn("待验收", mark)
        self.assertIn("已合入 feat/需求己", line)
        self.assertIn("等 feature 验收", line)
        self.assertEqual(progress.STATUS_LABEL["merged"], "已合入待验收")
        self.assertIn("merged", progress.STATUS_ORDER)
        self.assertIn("merged", progress.CANON_STATUSES)
        chunk, counts = progress.render_project(
            "repo", self.repo, 30, datetime(2026, 1, 2, 12, 0).timestamp())
        self.assertIn("已合入待验收", chunk)
        self.assertEqual(counts["merged"], 1)

    def test_summary_facts_include_decision_contract_errors(self):
        """旧 needs-human note 缺活动包时显式报契约错误，不充当决定真源。"""
        feat = self.repo / "dev" / "features" / "模块A" / "需求甲"
        write_issue(self.repo, "模块A", "需求甲", "issue-003", "卡点票", "needs-human",
                    extra="verify-fails: 2\n")
        (feat / "progress.jsonl").write_text(
            '{"ts": "2026-01-02 10:00", "event": "needs-human", "issue": "issue-003", "note": "旧备注"}\n',
            encoding="utf-8")
        p = self.swim()
        node = next(i for f in p["features"] if f["id"] == "模块A/需求甲"
                    for i in f["issues"] if i["id"] == "issue-003")
        self.assertEqual(node["verify_fails"], 2)
        self.assertIsNone(node["decision"])
        self.assertIn("缺少活动", node["contract_error"])
        self.assertEqual(node["human_note"], "")

    def test_tree_and_swim_project_same_active_decision(self):
        import subprocess
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "--allow-empty", "-q", "-m", "init"], check=True)
        feat = self.repo / "dev" / "features" / "模块A" / "需求甲"
        (feat / "decisions").mkdir()
        packet = {"id": "decision-1", "status": "waiting",
                  "question": {"decision": "请决定发布范围"},
                  "scope": {"issue": "issue-001"}}
        with mock.patch("human_decision.active_for_issue", return_value=packet):
            swim = self.swim()
            tree = progress.build_tree_payload(self.repo, 30)
        swim_node = next(i for f in swim["features"] if f["id"] == "模块A/需求甲"
                         for i in f["issues"] if i["id"] == "issue-001")
        tree_node = next(n for n in tree["tree"] if n.get("kind") == "ticket" and n["id"] == "issue-001")
        self.assertEqual(swim_node["decision"], packet)
        self.assertEqual(tree_node["decision"], packet)
        self.assertIsNone(swim_node["contract_error"])
        self.assertEqual(swim_node["human_note"], "请决定发布范围")

    def test_rfc3339_merged_event_feeds_hosts_and_replay(self):
        timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        self.assertEqual(progress.parse_ts(timestamp), datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp())
        feat = self.repo / "dev" / "features" / "模块A" / "需求甲"
        (feat / "progress.jsonl").write_text(json.dumps({
            "ts": timestamp, "event": "merged", "issue": "issue-001", "host": "zcode",
            "model": "model-x", "commit": "a" * 40}) + "\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            progress.hosts_command(SimpleNamespace(repo=self.repo, hours=24, stall_min=30))
        self.assertIn("合并 1", output.getvalue())
        self.assertIn("zcode·model-x", output.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as output:
            progress.replay_command(SimpleNamespace(repo=self.repo, registry=None, project=None,
                                                    host="zcode", issue="issue-001", hours=24))
        self.assertIn("merged", output.getvalue())
        self.assertIn("a" * 40, output.getvalue())
        self.assertNotIn("??:??", output.getvalue())

    def test_resume_pack_returns_compact_campaign_summary(self):
        pack_all = progress.build_resume_pack(self.repo)
        self.assertGreaterEqual(len(pack_all["campaigns"]), 1)
        fdir = self.repo / "dev" / "features" / "模块A" / "需求甲"
        pack = progress.build_resume_pack(self.repo, feature_dir=fdir)
        self.assertEqual(len(pack["campaigns"]), 1)
        camp = pack["campaigns"][0]
        self.assertIn("in-progress", camp["counts"])
        self.assertEqual(camp["in_progress"][0]["id"], "issue-001")

    def test_works_without_git(self):
        with tempfile.TemporaryDirectory() as bare:
            repo = Path(bare) / "r"
            (repo / "dev").mkdir(parents=True)
            write_issue(repo, "模块A", "需求甲", "issue-001", "基础", "in-progress")
            p = progress.build_swim_payload(repo, sessions=[])
            self.assertEqual(p["stats"]["developing_features"], 1)
            self.assertEqual(p["stats"]["issues"], 1)


if __name__ == "__main__":
    unittest.main()
