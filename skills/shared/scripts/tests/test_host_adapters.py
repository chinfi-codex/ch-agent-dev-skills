#!/usr/bin/env python3
"""Tests for simplified host_adapters.py (no title steganography; inactive sessions unblock cleanup)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import host_adapters as ha
import session_title as st


class HostAdaptersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_probe_distinguishes_declared_available_unavailable_unknown(self):
        cfg = {"dispatch": {"hosts": {"codex": {
            "capabilities": {"independent_session": True, "browser": False, "runtime": {"probe": lambda ctx: True}},
            "development": {"default": {"model": "gpt-6", "effort": "medium"}},
        }}}}
        res = ha.probe_host("codex", cfg, probes={"session_activity": False})
        self.assertEqual(res["capabilities"]["independent_session"], "declared")
        self.assertEqual(res["capabilities"]["browser"], "unavailable")
        self.assertEqual(res["capabilities"]["runtime"], "available")
        self.assertEqual(res["capabilities"]["session_activity"], "unavailable")
        self.assertEqual(res["capabilities"]["resume_session"], "unknown")
        self.assertFalse(ha.independent_review_allowed("codex", cfg))
        self.assertTrue(ha.independent_review_allowed("codex", cfg, probes={"independent_session": True}))

    def test_inactive_session_does_not_block_cleanup_while_active_and_unknown_do(self):
        state_file = self.root / "claude-state.json"
        wt = self.root / "wt1"
        wt.mkdir()
        subject = {"kind": "issue", "id": "issue-001", "feature": "mod/demo"}

        def write_state(activity):
            state_file.write_text(json.dumps({"sessions": {
                "s1": {"repo_root": str(self.repo), "worktree": str(wt),
                       "feature": "mod/demo", "issue": "issue-001", "session_activity": activity}
            }}), encoding="utf-8")

        def fake_state_path(h):
            return state_file if h == "claude" else self.root / (h + "-missing.json")

        with mock.patch.object(st, "state_path", side_effect=fake_state_path):
            write_state("inactive")
            res = ha.session_resource_state(self.repo, subject, [wt])
            self.assertEqual(res["status"], "available", res)
            self.assertEqual(res["blockers"], [])

            write_state("active")
            res = ha.session_resource_state(self.repo, subject, [wt])
            self.assertEqual(res["status"], "blocked")
            self.assertTrue(any("活动会话" in b for b in res["blockers"]))

            write_state("unknown")
            res = ha.session_resource_state(self.repo, subject, [wt])
            self.assertEqual(res["status"], "blocked")
            self.assertTrue(any("活性未知" in b for b in res["blockers"]))

    def test_review_binding_enforces_writer_reviewer_separation_without_title_rpc(self):
        reviewer = {"host": "codex", "agent": "supervisor-review", "session": "rev-1", "model": "m", "effort": "high"}
        implementer = {"host": "codex", "agent": "development", "session": "impl-1"}
        binding = {"feature": "mod/demo", "round": 1, "head": "a" * 40, "tree": "b" * 40, "report_sha256": "c" * 64}

        wrote = ha.write_review_binding("codex", reviewer, implementer, binding)
        self.assertTrue(wrote["ok"])
        self.assertTrue(wrote["written"])
        self.assertEqual(wrote["channel"], "session-isolated")

        verified = ha.verify_review_session("codex", reviewer, implementer, {"review": binding})
        self.assertTrue(verified["verified"])
        self.assertEqual(verified["verification"], "session-isolated")

        # Same session MUST be rejected (write/review separation invariant)
        same_session = dict(reviewer, session="impl-1")
        with self.assertRaises(ha.HostCapabilityError):
            ha.verify_review_session("codex", same_session, implementer, {"review": binding})

        # Non-review agent role MUST be rejected
        wrong_role = dict(reviewer, agent="development")
        with self.assertRaises(ha.HostCapabilityError):
            ha.verify_review_session("codex", wrong_role, implementer, {"review": binding})


if __name__ == "__main__":
    unittest.main()
