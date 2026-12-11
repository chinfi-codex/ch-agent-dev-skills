#!/usr/bin/env python3
"""Identity, dispatch, coverage and freshness tests for review_receipt.py."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import review_receipt as rr
import ticket_context as tc
import verify_issue as vi
from test_verify_issue import CONFIG, ISSUE, sh


SCRIPT = SCRIPTS / "review_receipt.py"


class FeatureReviewReceiptTest(unittest.TestCase):
    """Whole-feature review receipts bound to integration/candidate.json."""

    def linked_candidate(self):
        candidate = self.root / ".linked-candidate"
        sh(self.root, "git", "worktree", "add", "-q", "--detach", str(candidate), self.candidate)
        config = candidate / "dev" / "agents-config.md"
        config.parent.mkdir()
        return candidate, config

    def test_feature_config_uses_authoritative_feature_workspace(self):
        candidate, candidate_config = self.linked_candidate()
        candidate_config.write_text("obsolete candidate checkout config\n", encoding="utf-8")
        self.assertEqual(rr._load_feature_config(candidate, self.feature)["enforcement"]["review-trust"],
                         "host-verified")

    def test_feature_config_rejects_invalid_authoritative_config(self):
        candidate, candidate_config = self.linked_candidate()
        candidate_config.write_text(CONFIG, encoding="utf-8")
        self.config.write_text(CONFIG.replace("verify-policy:\n", "verify-policy:\n  known-failures: []\n"),
                               encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unknown property 'known-failures'"):
            rr._load_feature_config(candidate, self.feature)

    def test_feature_config_does_not_fall_back_when_authoritative_config_missing(self):
        candidate, candidate_config = self.linked_candidate()
        candidate_config.write_text(CONFIG, encoding="utf-8")
        self.config.unlink()
        with self.assertRaises(ValueError):
            rr._load_feature_config(candidate, self.feature)

    def test_feature_config_rejects_unrelated_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            other_repo = Path(directory)
            sh(other_repo, "git", "init", "-q", "-b", "main")
            with self.assertRaisesRegex(rr.ReceiptError, "same Git repository"):
                rr._load_feature_config(other_repo, self.feature)

    def test_feature_config_rejects_noncanonical_feature_path(self):
        outside = self.root / "outside" / "m" / "demo"
        outside.mkdir(parents=True)
        with self.assertRaisesRegex(rr.ReceiptError, "dev/features"):
            rr._load_feature_config(self.root, outside)

    def test_feature_config_rejects_symlinked_policy(self):
        candidate, candidate_config = self.linked_candidate()
        candidate_config.write_text(CONFIG, encoding="utf-8")
        self.config.unlink()
        self.config.symlink_to(candidate_config)
        with self.assertRaisesRegex(rr.ReceiptError, "regular file"):
            rr._load_feature_config(candidate, self.feature)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        sh(self.root, "git", "init", "-q", "-b", "main")
        sh(self.root, "git", "config", "user.email", "test@example.com")
        sh(self.root, "git", "config", "user.name", "Test")
        (self.root / "src").mkdir()
        (self.root / "tests").mkdir()
        (self.root / "src/a.py").write_text("a = 1\n", encoding="utf-8")
        (self.root / "tests/test_fast.py").write_text('print("fast-ok")\n', encoding="utf-8")
        self.config = self.root / "dev/agents-config.md"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(CONFIG.replace("review-trust: operator-attested",
                                              "review-trust: host-verified"), encoding="utf-8")
        sh(self.root, "git", "add", "src", "tests")
        sh(self.root, "git", "commit", "-qm", "base")
        self.main_head = sh(self.root, "git", "rev-parse", "HEAD")
        self.main_tree = sh(self.root, "git", "rev-parse", "HEAD^{tree}")

        sh(self.root, "git", "checkout", "-qb", "feat/demo")
        (self.root / "src/a.py").write_text("a = 2\n", encoding="utf-8")
        (self.root / "src/b.py").write_text("b = 1\n", encoding="utf-8")
        sh(self.root, "git", "add", "src")
        sh(self.root, "git", "commit", "-qm", "implement feature")
        self.candidate = sh(self.root, "git", "rev-parse", "HEAD")
        self.tree = sh(self.root, "git", "rev-parse", "HEAD^{tree}")

        self.feature = self.root / "dev/features/m/demo"
        (self.feature / "issues").mkdir(parents=True)
        (self.feature / "integration").mkdir()
        (self.feature / "issues/issue-001-demo.md").write_text(
            "---\nfeature-slug: demo\nissue-id: issue-001\nstatus: done\n"
            "dispatch:\n  host: zcode\n  model: provider/dev\n"
            "  session_id: impl-session-1\n  agent: development\n---\n# One\n",
            encoding="utf-8")
        (self.feature / "issues/issue-002-demo.md").write_text(
            "---\nfeature-slug: demo\nissue-id: issue-002\nstatus: done\n"
            "dispatch:\n  host: zcode\n  model: provider/dev\n"
            "  session_id: impl-session-2\n  agent: development\n---\n# Two\n",
            encoding="utf-8")
        self.plan = self.feature / "acceptance-plan.yaml"
        self.plan.write_text("schema: agent-dev.feature-acceptance/v2\ncases: {}\n", encoding="utf-8")
        self.plan_sha = hashlib.sha256(self.plan.read_bytes()).hexdigest()

        self.reviewer = {
            "host": "zcode", "agent": "supervisor-review", "session": "review-session",
            "model": "provider/supervisor", "effort": "high", "role": "review",
        }
        self.report = self.feature / "integration/review-report.md"
        self.report.write_text("# Feature review\n\npass\n", encoding="utf-8")
        self.preview = self.feature / "integration/coverage-preview.json"
        self.write_preview()
        self.process = self.feature / "integration/process-check-review.json"
        self.write_process()
        self.proof = self.feature / "integration/feature-review-host-proof.json"
        self.receipt_path = self.feature / "integration/review-receipt.json"
        self.candidate_json = self.feature / "integration/candidate.json"
        self.write_candidate()

    def tearDown(self):
        self.tmp.cleanup()

    def write_preview(self, files=None):
        self.preview.write_text(json.dumps({"files": files if files is not None else [
            {"path": "src/a.py", "status": "reviewed", "reason": ""},
            {"path": "src/b.py", "status": "reviewed", "reason": ""},
        ]}), encoding="utf-8")

    def write_process(self):
        self.process.write_text(json.dumps({
            "feature": "m/demo", "candidate": self.candidate, "candidate_tree": self.tree,
            "main_head": self.main_head, "verdict": "PASS",
        }), encoding="utf-8")

    def payload(self, **overrides):
        value = {
            "schema": "agent-dev.feature-candidate/v2",
            "feature": "m/demo",
            "round": 1,
            "integration_branch": "feat/demo",
            "main_head": self.main_head,
            "merge_base": self.main_head,
            "candidate": self.candidate,
            "candidate_tree": self.tree,
            "frozen_at": "2026-11-16T00:00:00Z",
            "issues": [{"id": "issue-001"}, {"id": "issue-002"}],
            "acceptance_plan": {"path": "acceptance-plan.yaml", "sha256": self.plan_sha,
                                "cases": ["AC-1"]},
            "reviewer": copy.deepcopy(self.reviewer),
            "findings": [],
            "previous_receipt_sha256": None,
            "trust": "host-verified",
            "attestation": None,
            "host_verification": {
                "verified": True, "host": "zcode", "session": "review-session",
                "proof": str(self.proof), "proof_sha256": "0" * 64,
            },
        }
        value.update(overrides)
        return value

    def write_candidate(self, **overrides):
        value = self.payload(**overrides)
        self.candidate_json.write_text(json.dumps(value, indent=2), encoding="utf-8")
        return value

    def create(self, output=None, preview=None, **overrides):
        if overrides:
            self.write_candidate(**overrides)
        return rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=self.report,
            coverage_preview=preview if preview is not None else self.preview,
            output=output or self.receipt_path)

    def validate(self, path=None):
        return rr.validate_feature_receipt(self.feature, self.root, path or self.receipt_path)

    def advance_feature(self):
        (self.root / "src/b.py").write_text("b = 2\n", encoding="utf-8")
        sh(self.root, "git", "commit", "-qam", "rework")
        self.candidate = sh(self.root, "git", "rev-parse", "HEAD")
        self.tree = sh(self.root, "git", "rev-parse", "HEAD^{tree}")

    def test_pass_receipt_binds_whole_diff_and_native_feature_action(self):
        receipt, errors = self.create()
        self.assertEqual(errors, [])
        self.assertTrue(self.receipt_path.is_file())
        self.assertEqual(receipt["base"], self.main_head)
        self.assertEqual(receipt["head"], self.candidate)
        self.assertEqual(receipt["tree"], self.tree)
        self.assertEqual(receipt["plan_sha256"], self.plan_sha)
        self.assertEqual(receipt["diff_sha256"],
                         rr._feature_diff_sha(self.root, self.main_head, self.candidate))
        self.assertEqual((receipt["total_files"], receipt["reviewed_files"],
                          receipt["skipped_files"]), (2, 2, 0))
        self.assertEqual([item["issue"] for item in receipt["implementers"]],
                         ["issue-001", "issue-002"])
        self.assertEqual(receipt["reviewer"]["session"], "review-session")
        probes = json.loads((self.feature / "integration/host-probes.json").read_text())
        self.assertTrue(probes["written"])
        self.assertEqual(probes["review"]["feature"], "m/demo")
        self.assertEqual(probes["review"]["head"], self.candidate)
        self.assertEqual(probes["review"]["tree"], self.tree)
        proof = json.loads(self.proof.read_text())
        action = proof["native_proof"]["review"]
        self.assertEqual(action["feature"], "m/demo")
        self.assertEqual(action["candidate"], self.candidate)
        self.assertEqual(action["tree"], self.tree)
        self.assertEqual(action["main_head"], self.main_head)
        self.assertEqual(self.validate(), [])
        self.assertEqual(probes["channel"], "session-isolated")

    def test_coverage_must_exactly_match_feature_diff(self):
        self.write_preview([{"path": "src/a.py", "status": "reviewed", "reason": ""}])
        _, errors = self.create()
        self.assertTrue(any("feature diff file set" in error for error in errors), errors)
        self.assertFalse(self.receipt_path.exists())

        self.write_preview([
            {"path": "src/a.py", "status": "reviewed", "reason": ""},
            {"path": "src/b.py", "status": "skipped", "reason": ""},
        ])
        _, errors = self.create()
        self.assertTrue(any("skipped coverage lacks reason" in error for error in errors), errors)

        self.write_preview([
            {"path": "src/a.py", "status": "reviewed", "reason": ""},
            {"path": "src/b.py", "status": "skipped", "reason": "generated fixture"},
        ])
        receipt, errors = self.create()
        self.assertEqual(errors, [])
        self.assertEqual(receipt["skipped_files"], 1)

    def test_open_critical_or_high_cannot_get_pass_receipt(self):
        for severity in ("critical", "high"):
            with self.subTest(severity=severity):
                finding = {
                    "id": "F-1", "severity": severity, "status": "open",
                    "location": "src/a.py:1", "message": "bad", "closure": "",
                }
                _, errors = self.create(findings=[finding])
                self.assertTrue(any("not closed" in error for error in errors), errors)
                self.assertFalse(self.receipt_path.exists())
        _, errors = self.create(findings=[{
            "id": "F-2", "severity": "critical", "status": "closed",
            "location": "src/a.py:1", "message": "bad", "closure": "",
        }])
        self.assertTrue(any("not closed" in error for error in errors), errors)

    def test_reviewer_must_differ_from_every_ticket_implementer(self):
        reviewer = copy.deepcopy(self.reviewer)
        reviewer["session"] = "impl-session-2"
        _, errors = self.create(reviewer=reviewer)
        self.assertTrue(any("reviewer session equals implementer session for issue-002" in error
                            for error in errors), errors)
        reviewer = copy.deepcopy(self.reviewer)
        reviewer["agent"] = "development"
        _, errors = self.create(reviewer=reviewer)
        self.assertTrue(any("reviewer agent equals implementer agent for issue-001" in error
                            for error in errors), errors)

    def test_candidate_tree_or_branch_change_invalidates_receipt(self):
        _, errors = self.create()
        self.assertEqual(errors, [])
        self.advance_feature()
        errors = self.validate()
        self.assertTrue(any("integration branch advanced" in error for error in errors), errors)

        receipt = json.loads(self.receipt_path.read_text())
        receipt["tree"] = self.main_tree
        self.receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        errors = self.validate()
        self.assertTrue(any("tree does not match" in error for error in errors), errors)

        self.write_candidate(candidate=self.main_head, candidate_tree=self.main_tree)
        errors = self.validate()
        self.assertTrue(any("head differs from candidate.json" in error for error in errors), errors)

    def test_report_coverage_and_process_check_tampering_fails(self):
        receipt, errors = self.create()
        self.assertEqual(errors, [])
        original_receipt = self.receipt_path.read_bytes()
        self.report.write_text("tampered report", encoding="utf-8")
        errors = self.validate()
        self.assertTrue(any("report is missing or tampered" in error for error in errors), errors)

        self.receipt_path.write_bytes(original_receipt)
        receipt = json.loads(self.receipt_path.read_text())
        receipt["report_sha256"] = "0" * 64
        self.receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        errors = self.validate()
        self.assertTrue(any("report" in error for error in errors), errors)

        self.receipt_path.write_bytes(original_receipt)
        self.preview.write_text(json.dumps({"files": []}), encoding="utf-8")
        errors = self.validate()
        self.assertTrue(any("coverage preview is missing or tampered" in error for error in errors), errors)

        self.receipt_path.write_bytes(original_receipt)
        self.process.write_text(json.dumps({"verdict": "FAIL"}), encoding="utf-8")
        errors = self.validate()
        self.assertTrue(any("process_check is missing or tampered" in error for error in errors), errors)

    def test_re_review_chain_and_stale_previous_round(self):
        first = self.feature / "integration/review-receipt-r1.json"
        receipt1, errors = self.create(output=first)
        self.assertEqual(errors, [])
        first_sha = hashlib.sha256(first.read_bytes()).hexdigest()

        self.advance_feature()
        self.write_process()
        self.report.write_text("# Feature review round 2\n\npass\n", encoding="utf-8")
        second = self.feature / "integration/review-receipt-r2.json"
        receipt2, errors = self.create(
            output=second, round=2, previous_receipt_sha256=first_sha)
        self.assertEqual(errors, [])
        self.assertEqual(receipt2["round"], 2)
        self.assertEqual(receipt2["previous_receipt_sha256"], first_sha)
        self.assertEqual(receipt2["previous_receipt"]["sha256"], first_sha)
        self.assertEqual(self.validate(second), [])
        self.assertTrue(self.validate(first))

        receipt = json.loads(second.read_text())
        receipt["previous_receipt_sha256"] = "0" * 64
        second.write_text(json.dumps(receipt), encoding="utf-8")
        errors = self.validate(second)
        self.assertTrue(any("previous receipt" in error for error in errors), errors)

    def test_direct_isolated_cli_create_and_validate_feature(self):
        result = subprocess.run([
            sys.executable, "-I", str(SCRIPT), "create-feature",
            "--feature-dir", str(self.feature), "--repo", str(self.root),
            "--input", str(self.candidate_json), "--report", str(self.report),
            "--coverage-preview", str(self.preview), "--output", str(self.receipt_path),
        ], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = subprocess.run([
            sys.executable, "-I", str(SCRIPT), "validate-feature",
            "--feature-dir", str(self.feature), "--repo", str(self.root),
            "--receipt", str(self.receipt_path),
        ], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.validate(), [])

    def test_sibling_feature_review_metadata_is_accepted(self):
        review = self.candidate_json.with_name("feature-review.json")
        review.write_text(json.dumps({
            "reviewer": copy.deepcopy(self.reviewer), "findings": [], "round": 1,
            "trust": "host-verified",
            "host_verification": {
                "verified": True, "host": "zcode", "session": "review-session",
                "proof": str(self.proof), "proof_sha256": "0" * 64,
            },
        }), encoding="utf-8")
        pure = self.payload()
        for key in ("reviewer", "findings", "round", "trust", "host_verification"):
            pure.pop(key)
        self.candidate_json.write_text(json.dumps(pure), encoding="utf-8")
        receipt, errors = rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=self.report,
            coverage_preview=self.preview, output=self.receipt_path)
        self.assertEqual(errors, [])
        self.assertEqual(receipt["reviewer"]["session"], "review-session")

    def test_incremental_re_review_carries_over_unchanged_and_enforces_blocker_closure(self):
        # Round 1: full review with an open high BLOCKER F-1
        blocker = {"id": "F-1", "severity": "high", "status": "open",
                   "location": "src/b.py:1", "message": "boundary bug", "closure": ""}
        first = self.feature / "integration/review-receipt-r1.json"
        r1_head = self.candidate
        receipt1, errors = self.create(output=first, verdict="blocked", findings=[blocker])
        self.assertEqual(errors, [])
        first_sha = hashlib.sha256(first.read_bytes()).hexdigest()

        # Rework modifies src/b.py and adds src/c.py (src/a.py stays unchanged)
        (self.root / "src/b.py").write_text("b = 2\n", encoding="utf-8")
        (self.root / "src/c.py").write_text("c = 3\n", encoding="utf-8")
        sh(self.root, "git", "add", "src/b.py", "src/c.py")
        sh(self.root, "git", "commit", "-qm", "rework F-1")
        self.candidate = sh(self.root, "git", "rev-parse", "HEAD")
        self.tree = sh(self.root, "git", "rev-parse", "HEAD^{tree}")
        self.write_process()
        report_r2 = self.feature / "integration/feature-review-r2.md"
        report_r2.write_text("# Feature review round 2 incremental\n", encoding="utf-8")

        # Incremental preview covers ONLY incremental diff (src/b.py, src/c.py)
        inc_preview = self.feature / "integration/ocr-preview-r2.json"
        inc_preview.write_text(json.dumps({
            "files": [
                {"path": "src/b.py", "status": "reviewed", "reason": ""},
                {"path": "src/c.py", "status": "reviewed", "reason": ""},
            ]
        }), encoding="utf-8")

        # 1) Dropping unresolved BLOCKER F-1 must fail
        second = self.feature / "integration/review-receipt-r2.json"
        self.write_candidate(round=2, previous_receipt_sha256=first_sha,
                             review_scope="incremental", incremental_base=r1_head,
                             verdict="pass", findings=[])
        _, dropped_errors = rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=report_r2,
            coverage_preview=inc_preview, output=second)
        self.assertTrue(any("dropped unresolved previous BLOCKER: F-1" in e for e in dropped_errors), dropped_errors)

        # 2) Closing F-1 with evidence succeeds; src/a.py is auto-carried-over
        closed = dict(blocker, status="closed", closure="fixed in src/b.py + test in src/c.py")
        self.write_candidate(round=2, previous_receipt_sha256=first_sha,
                             review_scope="incremental", incremental_base=r1_head,
                             verdict="pass", findings=[closed])
        receipt2, errors = rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=report_r2,
            coverage_preview=inc_preview, output=second)
        self.assertEqual(errors, [])
        self.assertEqual(receipt2["review_scope"], "incremental")
        self.assertEqual(receipt2["incremental_base"], r1_head)
        self.assertEqual(receipt2["incremental_diff_sha256"],
                         rr._feature_diff_sha(self.root, r1_head, self.candidate))
        self.assertEqual((receipt2["total_files"], receipt2["reviewed_files"],
                          receipt2["skipped_files"], receipt2["carried_over_files"]), (3, 2, 0, 1))
        by_path = {e["path"]: e for e in receipt2["coverage"]["files"]}
        self.assertEqual(by_path["src/a.py"]["status"], "carried-over")
        self.assertEqual(by_path["src/b.py"]["status"], "reviewed")
        self.assertEqual(by_path["src/c.py"]["status"], "reviewed")
        self.assertEqual(self.validate(second), [])

        # 3) Marking an incrementally changed file as carried-over must fail validation
        tampered = json.loads(second.read_text(encoding="utf-8"))
        for entry in tampered["coverage"]["files"]:
            if entry["path"] == "src/b.py":
                entry["status"] = "carried-over"
                entry["reason"] = "fake"
        tampered["reviewed_files"] = 1
        tampered["carried_over_files"] = 2
        second.write_text(json.dumps(tampered), encoding="utf-8")
        tamper_errors = self.validate(second)
        self.assertTrue(any("changed in incremental diff cannot be carried-over" in e for e in tamper_errors), tamper_errors)

    def test_incremental_re_review_reverted_file_succeeds_without_deadlock(self):
        # Round 1 modifies src/a.py and src/b.py (b.py is new compared to base).
        blocker = {"id": "F-1", "severity": "high", "status": "open",
                   "location": "src/b.py:1", "message": "revert unnecessary src/b.py", "closure": ""}
        first = self.feature / "integration/feature-review-receipt-r1.json"
        r1_head = self.candidate
        _, errors = self.create(output=first, verdict="blocked", findings=[blocker])
        self.assertEqual(errors, [])
        first_sha = hashlib.sha256(first.read_bytes()).hexdigest()

        # Round 2 reverts src/b.py back to base (removes it): actual_diff=['src/a.py'], inc_diff=['src/b.py'].
        (self.root / "src/b.py").unlink()
        sh(self.root, "git", "add", "-u", "src/b.py")
        sh(self.root, "git", "commit", "-qm", "revert src/b.py")
        self.candidate = sh(self.root, "git", "rev-parse", "HEAD")
        self.tree = sh(self.root, "git", "rev-parse", "HEAD^{tree}")
        self.write_process()
        report_r2 = self.feature / "integration/feature-review-r2.md"
        report_r2.write_text("# Round 2 revert\n", encoding="utf-8")
        closed = dict(blocker, status="closed", closure="reverted src/b.py")
        self.write_candidate(round=2, previous_receipt_sha256=first_sha,
                             review_scope="incremental", incremental_base=r1_head,
                             verdict="pass", findings=[closed])

        # (a) Preview containing the reverted file from r1..r2 diff succeeds.
        p_with_reverted = self.feature / "integration/preview-reverted.json"
        p_with_reverted.write_text(json.dumps({
            "files": [{"path": "src/b.py", "status": "reviewed", "reason": ""}],
        }), encoding="utf-8")
        out_a = self.feature / "integration/r2-a.json"
        rec_a, errs_a = rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=report_r2,
            coverage_preview=p_with_reverted, output=out_a)
        self.assertEqual(errs_a, [])
        self.assertEqual([e["path"] for e in rec_a["coverage"]["files"]], ["src/a.py"])
        self.assertEqual(rec_a["coverage"]["files"][0]["status"], "carried-over")
        self.assertEqual(self.validate(out_a), [])

        # (b) Empty preview (since inc_diff ∩ actual_diff is empty) also succeeds.
        p_empty = self.feature / "integration/preview-empty.json"
        p_empty.write_text(json.dumps({"files": []}), encoding="utf-8")
        out_b = self.feature / "integration/r2-b.json"
        _, errs_b = rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=report_r2,
            coverage_preview=p_empty, output=out_b)
        self.assertEqual(errs_b, [])
        self.assertEqual(self.validate(out_b), [])

        # (c) No preview at all (default_paths) also succeeds cleanly.
        out_c = self.feature / "integration/r2-c.json"
        _, errs_c = rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=report_r2,
            coverage_preview=None, output=out_c)
        self.assertEqual(errs_c, [])
        self.assertEqual(self.validate(out_c), [])

        # (d) Unrelated bogus file in preview still fails.
        p_bogus = self.feature / "integration/preview-bogus.json"
        p_bogus.write_text(json.dumps({
            "files": [{"path": "src/bogus.py", "status": "reviewed", "reason": ""}],
        }), encoding="utf-8")
        _, errs_d = rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=report_r2,
            coverage_preview=p_bogus, output=self.feature / "integration/r2-d.json")
        self.assertTrue(errs_d)

    def test_default_filename_process_check_fail_closed_missing_plan_and_no_clobber_on_error(self):
        # 1) Default output path is unified to integration/feature-review-receipt.json.
        default_path = self.feature / "integration/feature-review-receipt.json"
        receipt, errors = rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=self.report,
            coverage_preview=self.preview)
        self.assertEqual(errors, [])
        self.assertTrue(default_path.is_file())
        self.assertEqual(rr.validate_feature_receipt(self.feature, self.root, default_path), [])

        # 2) Failed creation must NOT overwrite valid host-probes.json / host-proof / archive.
        probes_path = self.feature / "integration/host-probes.json"
        probes_before = probes_path.read_bytes()
        proof_before = self.proof.read_bytes()
        default_before = default_path.read_bytes()
        default_sha = hashlib.sha256(default_before).hexdigest()
        # Trigger validation failure AFTER native probe synthesis (empty {} process-check fails closed).
        self.process.write_text("{}", encoding="utf-8")
        self.write_candidate(round=2, previous_receipt_sha256=default_sha)
        _, bad_proc_errors = rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=self.report,
            coverage_preview=self.preview)
        self.assertTrue(any("non-empty JSON object" in e for e in bad_proc_errors), bad_proc_errors)
        self.assertEqual(probes_path.read_bytes(), probes_before)
        self.assertEqual(self.proof.read_bytes(), proof_before)
        self.assertEqual(default_path.read_bytes(), default_before)
        self.assertEqual(list((self.feature / "integration").glob("feature-review-receipt-r1-*.json")), [])

        # 3) Corrupt / non-dict process-check fails closed.
        for bad_text in ("{corrupt", "[]", '{"verdict": "PASS"}'):
            self.process.write_text(bad_text, encoding="utf-8")
            errs = rr._feature_process_errors(self.process, receipt)
            self.assertTrue(errs, f"expected fail-closed for {bad_text!r}")

        # 4) Missing acceptance plan file fails closed in both create and validate.
        self.write_process()
        self.plan.unlink()
        val_errors = rr.validate_feature_receipt(self.feature, self.root, default_path)
        self.assertTrue(any("acceptance plan is missing" in e for e in val_errors), val_errors)
        _, create_errors = rr.create_feature_receipt(
            self.feature, self.root, self.candidate_json, report=self.report,
            coverage_preview=self.preview, output=self.feature / "integration/missing-plan.json")
        self.assertTrue(any("acceptance plan file is missing" in e for e in create_errors), create_errors)

    def test_find_feature_receipt_skips_raw_and_create_reuses_precomputed_diff_and_probes(self):
        from unittest import mock

        # 1. _find_feature_receipt must skip raw/ subtrees while finding receipts under reviews/.
        raw_dir = self.feature / "integration/raw/gen-1"
        raw_dir.mkdir(parents=True, exist_ok=True)
        big_raw = raw_dir / "huge.json"
        big_raw.write_text('{"schema": "not-a-receipt"}\n', encoding="utf-8")
        reviews_dir = self.feature / "reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        out = reviews_dir / "r1.json"
        self.write_candidate(round=1)
        with mock.patch.object(rr, "_feature_diff_sha", wraps=rr._feature_diff_sha) as diff_spy, \
             mock.patch.object(rr, "_changed_paths", wraps=rr._changed_paths) as changed_spy, \
             mock.patch.object(rr, "_feature_capability_receipt", wraps=rr._feature_capability_receipt) as cap_spy:
            receipt, errors = rr.create_feature_receipt(
                self.feature, self.root, self.candidate_json, report=self.report,
                coverage_preview=self.preview, output=out)
            self.assertEqual(errors, [])
            self.assertEqual(diff_spy.call_count, 1)
            self.assertEqual(changed_spy.call_count, 1)
            self.assertEqual(cap_spy.call_count, 1)

        r1_sha = hashlib.sha256(out.read_bytes()).hexdigest()
        hashed_paths = []
        real_sha = rr._sha
        def spy_sha(p):
            hashed_paths.append(Path(p).resolve())
            return real_sha(p)
        with mock.patch.object(rr, "_sha", side_effect=spy_sha):
            found = rr._find_feature_receipt(self.feature, r1_sha)
        self.assertEqual(found.resolve(), out.resolve())
        self.assertNotIn(big_raw.resolve(), hashed_paths)


if __name__ == "__main__":
    unittest.main()
