#!/usr/bin/env python3
"""Tests for simplified 3-state human_decision.py (open -> answered -> closed)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import human_decision as hd


class HumanDecisionV2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=self.repo, check=True)
        self.feature = "mod/demo/campaigns/2026-12-02-r1"

    def tearDown(self):
        self.tmp.cleanup()

    def test_three_state_lifecycle_and_blocking(self):
        pkt = hd.ask(
            self.repo, self.feature, issue="issue-001", kind="scope",
            question="Need a clarification on API retry timeout?",
            options=[{"id": "opt-a", "label": "Use a 30s timeout"}, {"id": "opt-b", "label": "Keep 10s default"}],
            recommended="opt-a",
            reason="Downstream API has a slow cold start under load.",
        )
        self.assertEqual(pkt["status"], "open")
        self.assertEqual(len(hd.active_for_issue(self.repo, self.feature, "issue-001")), 1)
        self.assertEqual(len(hd.active_for_feature(self.repo, self.feature)), 1)
        # Other issue is not blocked by issue-001 specific packet
        self.assertEqual(len(hd.active_for_issue(self.repo, self.feature, "issue-002")), 0)

        q = hd.to_question(pkt)
        self.assertIn("（推荐）", q["options"][0]["label"])

        answered = hd.answer(self.repo, pkt["id"], selected="opt-a", note="go with 30s", feature=self.feature)
        self.assertEqual(answered["status"], "answered")
        # Answered but not yet closed still blocks until applied/closed
        self.assertEqual(len(hd.active_for_issue(self.repo, self.feature, "issue-001")), 1)

        closed = hd.close(self.repo, pkt["id"], outcome="applied", note="updated timeout", feature=self.feature)
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(len(hd.active_for_issue(self.repo, self.feature, "issue-001")), 0)

    def test_english_article_a_and_tech_terms_are_not_rejected(self):
        # Regression for bug B3: re.I previously rejected the English word "a"
        # and common terms like worktree/BLOCKER/pending.
        pkt = hd.ask(
            self.repo, self.feature,
            question="Should we add a fallback when worktree is pending a BLOCKER fix?",
            options=[{"id": "yes", "label": "Add a fallback"}, {"id": "no", "label": "Keep strict"}],
            reason="Avoids a false block during routing.",
        )
        self.assertEqual(pkt["status"], "open")

    def test_legacy_v1_active_packet_still_blocks_fail_closed(self):
        d = self.repo / "dev" / "features" / "mod" / "demo" / "campaigns" / "2026-12-02-r1" / "decisions"
        d.mkdir(parents=True)
        (d / "legacy-1.json").write_text(json.dumps({
            "schema": "ch-agent.human-decision/v1",
            "id": "legacy-1",
            "status": "waiting",
            "scope": {"feature": "mod/demo", "campaign": "2026-12-02-r1", "issue": "issue-001"},
        }), encoding="utf-8")
        self.assertEqual(len(hd.active_for_issue(self.repo, self.feature, "issue-001")), 1)

    def test_corrupt_decision_file_fails_closed(self):
        d = self.repo / "dev" / "features" / "mod" / "demo" / "campaigns" / "2026-12-02-r1" / "decisions"
        d.mkdir(parents=True)
        (d / "bad.json").write_text("{not-json", encoding="utf-8")
        with self.assertRaises(hd.DecisionError):
            hd.active_for_feature(self.repo, self.feature)

    def test_cli_outputs_compact_json_by_default(self):
        res = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "human_decision.py"), "ask",
             "--repo", str(self.repo), "--feature", self.feature,
             "--question", "Choose a strategy?", "--reason", "Two valid designs.",
             "--option", "fast:Use fast path", "--option", "safe:Use safe path",
             "--recommended", "fast"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(len(res.stdout.strip().splitlines()), 1, "CLI stdout should be compact single-line JSON")
        summary = json.loads(res.stdout)
        self.assertEqual(summary["status"], "open")
        did = summary["id"]
        chk = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "human_decision.py"), "check",
             "--repo", str(self.repo), "--feature", self.feature],
            capture_output=True, text=True,
        )
        self.assertEqual(chk.returncode, 1)
        subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "human_decision.py"), "answer",
             "--repo", str(self.repo), "--feature", self.feature, "--id", did, "--selected", "fast"],
            capture_output=True, text=True, check=True,
        )
        subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "human_decision.py"), "close",
             "--repo", str(self.repo), "--feature", self.feature, "--id", did],
            capture_output=True, text=True, check=True,
        )
        chk2 = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "human_decision.py"), "check",
             "--repo", str(self.repo), "--feature", self.feature],
            capture_output=True, text=True,
        )
        self.assertEqual(chk2.returncode, 0)

    def test_close_legacy_v1_rejects_none_answer_and_locks_mutations(self):
        # 1. close() can close a legacy v1 active decision packet so it no longer blocks.
        d = self.repo / "dev" / "features" / "mod" / "demo" / "campaigns" / "2026-12-02-r1" / "decisions"
        d.mkdir(parents=True, exist_ok=True)
        (d / "legacy-v1.json").write_text(json.dumps({
            "schema": "ch-agent.human-decision/v1",
            "id": "legacy-v1",
            "status": "waiting",
            "scope": {"feature": "mod/demo", "campaign": "2026-12-02-r1", "issue": "issue-001"},
        }), encoding="utf-8")
        self.assertEqual(len(hd.active_for_issue(self.repo, self.feature, "issue-001")), 1)
        closed = hd.close(self.repo, "legacy-v1", outcome="cancelled", note="retired legacy", feature=self.feature)
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(len(hd.active_for_issue(self.repo, self.feature, "issue-001")), 0)

        # 2. answer(selected=None) or blank string must raise ValidationError instead of writing "None".
        pkt = hd.ask(
            self.repo, self.feature, issue="issue-001", kind="scope",
            question="Pick one?", options=[{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            reason="Need human choice.",
        )
        with self.assertRaises(hd.ValidationError):
            hd.answer(self.repo, pkt["id"], selected=None, feature=self.feature)
        with self.assertRaises(hd.ValidationError):
            hd.answer(self.repo, pkt["id"], selected="   ", feature=self.feature)


if __name__ == "__main__":
    unittest.main()
