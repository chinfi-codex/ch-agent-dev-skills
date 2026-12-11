#!/usr/bin/env python3
"""v2 process-check aggregation tests, including v1 weak-semantics negative controls."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import agents_config as ac
import process_check as pc
import review_receipt as rr
import ticket_context as tc
import verify_issue as vi
from test_verify_issue import CONFIG, ISSUE, sh


SCRIPT = SCRIPTS / "process_check.py"

LOG = """# impl-log issue-001

## 需求覆盖矩阵

| 需求点 | 实现位置 | 覆盖测试 | evidence | 关键 |
|---|---|---|---|---|
| DoD-1 | src/a.py:f | tests/test_dod.py | verification-implementer.json#DoD-1 | ★ |

## 红线接触记录
无；登记不能豁免 deny。

## 范围变更记录
无；越界必须重新确认/再拆，登记不能豁免 scope。
"""

SUCCESSOR = """---
feature-slug: demo
issue-id: issue-002
type: feature
blocked-by: [issue-001]
---
# Next
## 验收标准（DoD）
- [ ] `python3 -I tests/test_fast.py`
"""


class ProcessCheckV2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        sh(self.root, "git", "init", "-q", "-b", "main")
        sh(self.root, "git", "config", "user.email", "test@example.com")
        sh(self.root, "git", "config", "user.name", "Test")
        self.feature = self.root / "dev/features/m/demo"
        self.impl = self.feature / "impl/issue-001"
        self.impl.mkdir(parents=True)
        (self.root / "src").mkdir()
        (self.root / "tests").mkdir()
        (self.root / "src/a.py").write_text("a = 1\n", encoding="utf-8")
        (self.root / "tests/test_dod.py").write_text('print("dod-ok")\n', encoding="utf-8")
        (self.root / "tests/test_fast.py").write_text('print("fast-ok")\n', encoding="utf-8")
        (self.root / "tests/test_existing.py").write_text("assert True\n", encoding="utf-8")
        self.config = self.root / "dev/agents-config.md"
        self.config.write_text(CONFIG.replace("review-trust: operator-attested", "review-trust: host-verified"),
                               encoding="utf-8")
        self.spec = self.feature / "demo-tech-spec-2026-11-14.md"
        self.spec.write_text("# Spec\n\n## 3. Behavior\n", encoding="utf-8")
        self.issue = self.feature / "issues/issue-001-demo.md"
        self.issue.parent.mkdir()
        self.issue.write_text(ISSUE.replace("declared-scope: [src/**, tests/**]",
                                            "declared-scope: [src/**, tests/**, docs/**, generated/**]"), encoding="utf-8")
        sh(self.root, "git", "add", "src", "tests")
        sh(self.root, "git", "commit", "-qm", "base")
        sh(self.root, "git", "checkout", "-qb", "feat/demo-issue-001")
        (self.root / "src/a.py").write_text("a = 1\na = 2\n", encoding="utf-8")
        sh(self.root, "git", "commit", "-qam", "implement")
        # Untracked Markdown is a ticket artifact, not source; successor semantics
        # still come from ticket_context.parse_issue.
        self.successor = self.feature / "issues/issue-002-next.md"
        self.successor.write_text(SUCCESSOR, encoding="utf-8")
        self.context_path = self.impl / "ticket-context.json"
        self.context = tc.create_context(self.issue, self.root, self.context_path)
        self.head = sh(self.root, "git", "rev-parse", "HEAD")
        self.tree = sh(self.root, "git", "rev-parse", "HEAD^{tree}")
        self.log = self.impl / "impl-log-issue-001.md"
        self.log.write_text(LOG, encoding="utf-8")
        self.old_human = sys.modules.get("human_decision")
        self.human = types.ModuleType("human_decision")
        self.human.active_for_issue = lambda repo, feature, issue: []
        sys.modules["human_decision"] = self.human
        self.run_verify("implementer")
        code, out = self.check("ticket")
        self.assertEqual(code, 0, out)

    def tearDown(self):
        if self.old_human is None:
            sys.modules.pop("human_decision", None)
        else:
            sys.modules["human_decision"] = self.old_human
        self.tmp.cleanup()

    def run_verify(self, runner, repo=None):
        repo = Path(repo or self.root)
        identity = (["--host", "zcode", "--agent", "development", "--session", "impl-session",
                     "--model", "provider/dev", "--effort", "medium"] if runner == "implementer" else
                    ["--host", "zcode", "--agent", "supervisor", "--session", "supervisor-session",
                     "--model", "provider/supervisor", "--effort", "high"])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = vi.main(["run", runner, "--issue", str(self.issue), "--repo", str(repo), *identity])
        self.assertEqual(code, 0, "verification fixture must pass")
        self.head = sh(self.root, "git", "rev-parse", "HEAD")
        self.tree = sh(self.root, "git", "rev-parse", "HEAD^{tree}")

    def check(self, phase, repo=None, direct=True):
        output = self.impl / ("process-check-%s.json" % phase)
        arguments = ["--issue", str(self.issue), "--repo", str(repo or self.root),
                     "--phase", phase, "--json", str(output)]
        if direct:
            result = subprocess.run([sys.executable, "-I", str(SCRIPT), *arguments],
                                    capture_output=True, text=True)
            return result.returncode, result.stdout + result.stderr
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stdout):
            code = pc.main(arguments)
        return code, stdout.getvalue()

    def changed_paths(self):
        return sh(self.root, "git", "diff", "--name-only", self.context["base"], "HEAD").splitlines()

    def make_receipt(self, semantic_closures=None):
        paths = self.changed_paths()
        self.preview.write_text(json.dumps({"files": paths}), encoding="utf-8")
        implementer = json.loads((self.impl / "verification-implementer.json").read_text())["identity"]
        candidate = {
            "verdict": "pass", "findings": [], "semantic_closures": semantic_closures or [],
            "round": 1, "previous_receipt": None, "implementer": implementer,
            "reviewer": self.reviewer, "trust": "host-verified", "attestation": None,
            "host_verification": {"verified": True, "host": "zcode", "session": "review-session",
                                  "proof": str(self.proof), "proof_sha256": "0" * 64},
            "coverage": {"preview_sha256": "0" * 64,
                         "files": [{"path": path, "status": "reviewed", "reason": ""} for path in paths]},
        }
        _, errors = rr.create_receipt(candidate, self.issue, self.root, report=self.report,
                                      process_check_review=self.impl / "process-check-review.json",
                                      coverage_preview=self.preview, output=self.receipt_path)
        return errors

    def write_conformance(self, verdict="conform", feature=True, sample=True, empty=False,
                          selected=True, rate="1", algorithm="sha256-v1"):
        requirement_rows = "" if empty else (
            "| 1 | 行为更新 | DoD-1 / spec#3-behavior | 已实现 | "
            "`src/a.py:f` + `tests/test_dod.py` + `verification-implementer.json#DoD-1` |\n"
        )
        sample_text = ("- DoD-1 `src/a.py:f` `tests/test_dod.py` `verification-implementer.json#DoD-1`\n"
                       if sample else "未打开关键代码\n")
        feature_text = """
## Feature 级覆盖核对（仅集成票）

| # | Feature 需求 | 判定 | 证据 |
|---|---|---|---|
| 1 | 完整行为 | 已实现 | `src/a.py:f` `tests/test_dod.py` `verification-supervisor.json#DoD-1` |
""" if feature else ""
        self.conformance.write_text(
            "```yaml\nissue: issue-001\ncontext_digest: %s\ncommit: %s\ntree: %s\n"
            "checker: main-session\nchecker_session: main-session-1\nverdict: %s\n"
            "selection:\n  algorithm: %s\n  rate: %s\n  selected: %s\ndate: 2026-11-15\n```\n\n"
            "## 需求点清单（反向枚举）\n\n"
            "| # | 需求点 | 来源 | 判定 | 核对依据 |\n|---|---|---|---|---|\n%s\n"
            "## 抽查记录\n\n%s\n%s" % (
                self.context["gate2_context_digest"], self.head, self.tree, verdict,
                algorithm, rate, str(selected).lower(), requirement_rows, sample_text, feature_text),
            encoding="utf-8")

    def config_patch(self, mutate):
        original = ac.load
        def load(path):
            value = original(path)
            mutate(value)
            return value
        return mock.patch.object(ac, "load", new=load)

    def test_ticket_phase_happy_path_and_exact_metadata(self):
        code, out = self.check("ticket")
        self.assertEqual(code, 0, out)
        result = json.loads((self.impl / "process-check-ticket.json").read_text())
        self.assertTrue(result["pass"])
        self.assertEqual(result["head"], self.head)
        self.assertEqual(result["tree"], self.tree)
        self.assertEqual(result["production-files"], 1)
        self.assertEqual(result["production-loc"], 1)
        self.assertTrue(result["verification-sha256"])
        self.assertFalse(result["integration-ticket"])

    def test_status_dispatch_and_verify_fail_phases_keep_context_valid_without_mocks(self):
        original = self.issue.read_text(encoding="utf-8")
        digest = self.context["gate2_context_digest"]
        for index, phase in enumerate(("confirmed", "start", "in-progress", "merged", "done")):
            with self.subTest(phase=phase):
                text = original.replace("status: in-progress", "status: " + phase)
                text = text.replace("created: 2026-11-14",
                                    "verify-fails: %d\ndispatch: {host: codex, model: provider/dev, attempts: %d}\ncreated: 2026-11-14" % (index, index + 1))
                self.issue.write_text(text, encoding="utf-8")
                code, out = self.check("ticket")
                self.assertEqual(code, 0, out)
                self.assertEqual(tc.load_context(self.context_path)["gate2_context_digest"], digest)
                self.assertEqual(tc.issue_content_hash(self.issue), self.context["hashes"]["issue"])

    def test_removed_legacy_phases_and_v1_cli_overrides_are_rejected(self):
        common = [sys.executable, "-I", str(SCRIPT), "--issue", str(self.issue),
                  "--repo", str(self.root)]
        invocations = [
            common + ["--phase", "promote"],
            common + ["--phase", "review"],
            common + ["--phase", "merge"],
            common + ["--phase", "close"],
            common + ["--phase", "ticket", "--base", self.context["base"]],
            common + ["--phase", "ticket", "--head", "HEAD"],
            common + ["--phase", "ticket", "--evidence", "evidence.md"],
            common + ["--phase", "ticket", "--impl-log", "impl.md"],
        ]
        for arguments in invocations:
            with self.subTest(arguments=arguments[-2:]):
                result = subprocess.run(arguments, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertRegex(result.stderr, "unrecognized arguments|invalid choice")

    def test_handwritten_yaml_evidence_is_not_accepted(self):
        (self.impl / "verification-implementer.json").unlink()
        (self.impl / "evidence-issue-001.md").write_text(
            "```yaml\ncommit: %s\nall-passed: true\n```\n" % self.head, encoding="utf-8")
        code, out = self.check("ticket")
        self.assertEqual(code, 1)
        self.assertIn("verification JSON missing", out)

    def test_short_head_prefix_is_never_accepted_as_fresh(self):
        path = self.impl / "verification-implementer.json"
        document = json.loads(path.read_text())
        document["head"] = self.head[:7]
        path.write_text(json.dumps(document), encoding="utf-8")
        code, out = self.check("ticket")
        self.assertEqual(code, 1)
        self.assertIn("git-sha", out)

    def test_any_head_change_requires_rerun(self):
        (self.root / "src/a.py").write_text("a = 3\n", encoding="utf-8")
        sh(self.root, "git", "commit", "-qam", "late")
        code, out = self.check("ticket")
        self.assertEqual(code, 1)
        self.assertIn("stale", out)

    def test_registered_deny_still_fails_for_modified_path(self):
        self.log.write_text(LOG + "\nsrc/a.py 已登记\n", encoding="utf-8")
        with self.config_patch(lambda c: c["verify-policy"].update({"deny": ["src/a.py"]})):
            code, out = self.check("ticket", direct=False)
        self.assertEqual(code, 1)
        self.assertIn("redline-deny", out)
        self.assertIn("never exempt", out)

    def test_out_of_scope_strict_for_B_and_adjacent_warn_for_C(self):
        other = self.root / "other"
        other.mkdir()
        (other / "b.py").write_text("b = 1\n", encoding="utf-8")
        sh(self.root, "git", "add", "other/b.py")
        sh(self.root, "git", "commit", "-qm", "out of scope")
        self.run_verify("implementer")
        self.log.write_text(LOG + "\nother/b.py 漂移已登记\n", encoding="utf-8")
        with self.config_patch(lambda c: c.update({"repo-level": "B"})):
            code, out = self.check("ticket", direct=False)
        self.assertEqual(code, 1)
        self.assertIn("outside declared-scope", out)
        self.assertIn("other/b.py", out)
        # repo-level C allows up to 2 adjacent non-deny files as WARN for review.
        with self.config_patch(lambda c: c.update({"repo-level": "C"})):
            code, out = self.check("ticket", direct=False)
        self.assertEqual(code, 0, out)
        self.assertIn("[WARN] scope", out)

    def test_rename_reconciles_old_and_new_paths(self):
        sh(self.root, "git", "mv", "src/a.py", "src/renamed.py")
        sh(self.root, "git", "commit", "-qm", "rename production")
        files = pc.changed_files(self.root, self.context["base"], "HEAD")
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0]["status"].startswith("R"))
        self.assertEqual(files[0]["old_path"], "src/a.py")
        self.assertEqual(files[0]["path"], "src/renamed.py")
        rep = pc.Report()
        pc._check_scope_redlines(rep, files, {"declared_scope": ["src/renamed.py"]},
                                 {"deny": ["src/a.py", "src/renamed.py"]})
        self.assertEqual(sum(item["check"] == "redline-deny" for item in rep.items), 2)
        self.assertTrue(any(item["check"] == "scope" and "src/a.py" in item["msg"] for item in rep.items))

    def test_ticket_size_is_advisory_warn_using_production_diff_only(self):
        (self.root / "src/a.py").write_text("a = 1\na = 2\nsecond = 3\n", encoding="utf-8")
        sh(self.root, "git", "commit", "-qam", "two production lines")
        self.run_verify("implementer")
        with self.config_patch(lambda c: c["verify-policy"].update({"ticket-max-loc": 1})):
            code, out = self.check("ticket", direct=False)
        self.assertEqual(code, 0, out)
        self.assertIn("[WARN] ticket-size", out)
        self.assertIn("production LOC 2 > 1", out)
        result = json.loads((self.impl / "process-check-ticket.json").read_text())
        self.assertEqual(result["production-files"], 1)
        self.assertEqual(result["production-loc"], 2)

    def test_ticket_phase_requires_implementer_and_active_decision_blocks(self):
        (self.impl / "verification-implementer.json").unlink()
        code, out = self.check("ticket")
        self.assertEqual(code, 1)
        self.assertIn("verification JSON missing", out)
        self.run_verify("implementer")
        self.human.active_for_issue = lambda repo, feature, issue: [{"id": "D-1"}]
        code, out = self.check("ticket", direct=False)
        self.assertEqual(code, 1)
        self.assertIn("active human decision", out)

    def test_ticket_phase_existing_test_change_queues_for_feature_review(self):
        self.prepare_existing_test_change()
        code, out = self.check("ticket")
        self.assertEqual(code, 0, out)
        self.assertIn("[REVIEW] test-change", out)

    def test_added_test_requires_structured_red_record(self):
        (self.root / "tests/test_new.py").write_text("assert True\n", encoding="utf-8")
        sh(self.root, "git", "add", "tests/test_new.py")
        sh(self.root, "git", "commit", "-qm", "add test")
        self.run_verify("implementer")
        code, out = self.check("ticket")
        self.assertEqual(code, 1)
        self.assertIn("added tests lack", out)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            red_code = vi.main([
                "red", "--issue", str(self.issue), "--repo", str(self.root), "--id", "red-new",
                "--command", 'python3 -I -c "raise AssertionError(\'first-red\')"',
                "--expected-output", "first-red", "--test-path", "tests/test_new.py",
                "--host", "codex", "--agent", "development", "--session", "impl-session",
                "--model", "provider/dev", "--effort", "medium",
            ])
        self.assertEqual(red_code, 0)
        self.run_verify("implementer")
        code, out = self.check("ticket")
        self.assertEqual(code, 0, out)

    def existing_test_mapping(self):
        return {
            "path": "tests/test_existing.py", "dod_id": "DoD-1",
            "spec_anchor": "dev/features/m/demo/demo-tech-spec-2026-11-14.md#3-behavior",
            "conflict": "DoD-1 behavior changed; old assertion conflicts with the approved spec",
            "scope": "src/a.py behavior and its direct assertion",
        }

    def prepare_existing_test_change(self):
        path = self.root / "tests/test_existing.py"
        path.write_text('# approved behavior update\nprint("dod-ok")\n', encoding="utf-8")
        sh(self.root, "git", "add", "tests/test_existing.py")
        sh(self.root, "git", "commit", "-qm", "update existing test")
        self.run_verify("implementer")

    def test_fake_dod_or_spec_anchor_and_test_deletion_fail(self):
        self.prepare_existing_test_change()
        mapping = self.existing_test_mapping()
        mapping["dod_id"] = "DoD-99"
        self.log.write_text(LOG + "\n```json\n" + json.dumps({"test-changes": [mapping]}) + "\n```\n", encoding="utf-8")
        code, out = self.check("ticket")
        self.assertEqual(code, 1)
        self.assertIn("real DoD ID", out)
        sh(self.root, "git", "rm", "-q", "tests/test_existing.py")
        sh(self.root, "git", "commit", "-qm", "delete test")
        self.run_verify("implementer")
        code, out = self.check("ticket")
        self.assertEqual(code, 1)
        self.assertIn("deletion is denied", out)

    def test_generator_reproduces_tree_and_rejects_out_of_glob_write(self):
        generated = self.root / "generated"
        generated.mkdir()
        (generated / "out.txt").write_text("ok\n", encoding="utf-8")
        sh(self.root, "git", "add", "generated/out.txt")
        sh(self.root, "git", "commit", "-qm", "generated output")
        head = sh(self.root, "git", "rev-parse", "HEAD")
        tree = sh(self.root, "git", "rev-parse", "HEAD^{tree}")
        good = {"id": "gen-1", "glob": "generated/**", "generator":
                'python3 -I -c "from pathlib import Path; Path(\'generated/out.txt\').write_text(\'ok\\n\')"'}
        rep = pc.Report()
        pc._run_generator(rep, self.root, head, tree, good, ["generated/out.txt"])
        self.assertFalse(rep.failed, rep.items)
        bad = dict(good, generator='python3 -I -c "from pathlib import Path; Path(\'src/a.py\').write_text(\'bad\\n\')"')
        rep = pc.Report()
        pc._run_generator(rep, self.root, head, tree, bad, ["generated/out.txt"])
        self.assertTrue(rep.failed)
        self.assertTrue(any("outside output glob" in item["msg"] for item in rep.items))
        stale = dict(good, generator='python3 -I -c "from pathlib import Path; Path(\'generated/out.txt\').write_text(\'stale\\n\')"')
        rep = pc.Report()
        pc._run_generator(rep, self.root, head, tree, stale, ["generated/out.txt"])
        self.assertTrue(any("exact HEAD tree" in item["msg"] for item in rep.items))
        rep = pc.Report()
        pc._check_generated(rep, self.root, [], {"generated-refresh": [{"glob": "generated/**", "generator": "x"}]}, head, tree)
        self.assertTrue(any("IDs" in item["msg"] for item in rep.items))

    def test_artifact_budget_and_raw_manifest_without_evidence_line_trap(self):
        with self.config_patch(lambda c: c["artifact-budget"].update({"impl-log-max-lines": 1})):
            code, out = self.check("ticket", direct=False)
        self.assertEqual(code, 1)
        self.assertIn("impl-log lines", out)
        # Auto-generated evidence-*.md must not fail on evidence-max-lines.
        with self.config_patch(lambda c: c["artifact-budget"].update({"evidence-max-lines": 1})):
            code, out = self.check("ticket", direct=False)
        self.assertEqual(code, 0, out)
        raw = self.impl / "raw/orphan.log"
        raw.parent.mkdir(exist_ok=True)
        raw.write_text("unindexed", encoding="utf-8")
        code, out = self.check("ticket")
        self.assertEqual(code, 1)
        self.assertIn("not manifest-indexed by any generation", out)
        raw.unlink()
        (self.impl / "large.bin").write_bytes(b"x" * (1024 * 1024 + 1))
        with self.config_patch(lambda c: c["artifact-budget"].update({"impl-dir-max-mb": 1})):
            code, out = self.check("ticket", direct=False)
        self.assertEqual(code, 1)
        self.assertIn("impl directory bytes", out)

    def test_raw_external_symlink_is_rejected(self):
        document = json.loads((self.impl / "verification-implementer.json").read_text())
        raw = self.impl / document["records"][0]["raw_log"]["path"]
        external = self.root / "outside.log"
        external.write_bytes(raw.read_bytes())
        raw.unlink()
        os.symlink(external, raw)
        code, out = self.check("ticket")
        self.assertEqual(code, 1)
        self.assertIn("raw log", out)

    def test_worktree_dev_broken_wrong_target_and_correct_link(self):
        worktree = self.root / ".worktrees/issue-001"
        sh(self.root, "git", "worktree", "add", "--detach", str(worktree), self.head)
        os.symlink(self.root / "missing-dev", worktree / "dev")
        code, out = self.check("ticket", repo=worktree)
        self.assertEqual(code, 1)
        self.assertIn("broken", out)
        (worktree / "dev").unlink()
        os.symlink(self.root / "tests", worktree / "dev")
        code, out = self.check("ticket", repo=worktree)
        self.assertEqual(code, 1)
        self.assertIn("wrong target", out)
        (worktree / "dev").unlink()
        os.symlink(self.root / "dev", worktree / "dev")
        self.run_verify("implementer", repo=worktree)
        code, out = self.check("ticket", repo=worktree)
        self.assertEqual(code, 0, out)
        sh(self.root, "git", "worktree", "remove", "--force", str(worktree))

    def mark_bug_ticket(self):
        self.issue.write_text(ISSUE.replace("type: feature", "type: bug").replace(
            "declared-scope: [src/**, tests/**]", "declared-scope: [src/**, tests/**, docs/**, generated/**]"),
            encoding="utf-8")
        self.context = tc.create_context(self.issue, self.root, self.context_path)

    def test_bug_markdown_section_is_not_structured_revert_proof(self):
        self.mark_bug_ticket()
        self.run_verify("implementer")
        evidence = self.impl / "evidence-issue-001.md"
        evidence.write_text(evidence.read_text() + "\n## 回归有效性\nrevert 后见红，恢复后见绿\n", encoding="utf-8")
        code, out = self.check("ticket")
        self.assertEqual(code, 1)
        self.assertIn("structured bug-regression.json", out)

    def test_bug_structured_revert_red_restore_green_binds_implementer(self):
        self.mark_bug_ticket()
        current = (self.root / "src/a.py").read_text(encoding="utf-8")
        test_command = ('python3 -I -c "from pathlib import Path; '
                        'assert Path(\'src/a.py\').read_text() == %r"' % current)
        revert = ('python3 -I -c "from pathlib import Path; '
                  'Path(\'src/a.py\').write_text(%r)"' % "a = 1\n")
        restore = ('python3 -I -c "from pathlib import Path; '
                   'Path(\'src/a.py\').write_text(%r)"' % current)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = vi.main([
                "bug-regression", "implementer", "--issue", str(self.issue), "--repo", str(self.root),
                "--command", test_command, "--expected-output", "AssertionError",
                "--test-path", "tests/test_dod.py", "--fix-path", "src/a.py",
                "--revert-command", revert, "--restore-command", restore,
                "--host", "codex", "--agent", "development", "--session", "impl-session",
                "--model", "provider/dev", "--effort", "medium",
            ])
        self.assertEqual(code, 0)
        self.run_verify("implementer")
        code, out = self.check("ticket")
        self.assertEqual(code, 0, out)

    def _enable_semantic_governance(self, **gov_overrides):
        gov_lines = [
            "  test-governance:",
            "    mode: semantic-tiered",
            "    allow-append-without-review: true",
            "    allow-declared-retire: true",
            "    require-red-on-append: true",
            "    max-new-test-files-per-ticket: 1",
            "    transient-dir: tests/transient",
        ]
        for k, v in gov_overrides.items():
            gov_lines.append("    %s: %s" % (k, v))
        text = self.config.read_text(encoding="utf-8").replace(
            "  test-change: [tests/**]",
            "  test-change: [tests/**]\n" + "\n".join(gov_lines),
        )
        self.config.write_text(text, encoding="utf-8")

    def test_semantic_governance_append_only_requires_red_and_skips_review_mapping(self):
        self._enable_semantic_governance()
        (self.root / "tests/test_existing.py").write_text(
            "import unittest\nclass OldTest(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(1, 1)\n",
            encoding="utf-8",
        )
        sh(self.root, "git", "checkout", "-q", "main")
        (self.root / "tests/test_existing.py").write_text(
            "import unittest\nclass OldTest(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(1, 1)\n",
            encoding="utf-8",
        )
        sh(self.root, "git", "commit", "-qam", "structured base test")
        sh(self.root, "git", "checkout", "-qB", "feat/demo-issue-001", "main")
        (self.root / "src/a.py").write_text("a = 1\na = 2\n", encoding="utf-8")
        (self.root / "tests/test_existing.py").write_text(
            "import unittest\nclass OldTest(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(1, 1)\n"
            "    def test_b(self):\n        self.assertEqual(2, 2)\n",
            encoding="utf-8",
        )
        sh(self.root, "git", "commit", "-qam", "append test_b")
        self.context = tc.create_context(self.issue, self.root, self.context_path)
        self.run_verify("implementer")
        # Without red record for appended test -> FAIL
        code, out = self.check("ticket")
        self.assertEqual(code, 1, out)
        self.assertIn("lack verify_issue red", out)

        # Record red with --selector -> PASS without REVIEW
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = vi.main([
                "red", "--issue", str(self.issue), "--repo", str(self.root),
                "--id", "red-append", "--command", 'python3 -I -c "assert False, \'boom\'"',
                "--test-path", "tests/test_existing.py", "--selector", "OldTest::test_b",
                "--host", "zcode", "--agent", "development", "--session", "impl-session",
                "--model", "provider/dev", "--effort", "medium",
            ])
        self.assertEqual(rc, 0)
        self.run_verify("implementer")
        code, out = self.check("ticket")
        self.assertEqual(code, 0, out)
        self.assertNotIn("[REVIEW] test-change", out)
        payload = json.loads((self.impl / "process-check-ticket.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["test-metrics"]["appended"], 1)
        self.assertEqual(payload["test-disposition"][0]["category"], "append-only")

    def test_semantic_governance_allows_declared_retire_and_blocks_undeclared_delete(self):
        self._enable_semantic_governance()
        self.spec.write_text(
            "---\nstatus: 已确认（待拆解）\nspec-tree-version: 1\n---\n# Spec\n\n"
            "### 3.1 模块拆解\n\n```text\n<repo>/\n"
            "  src/a.py [修改] a\n"
            "  tests/test_existing.py [删除] 随旧能力退役删除\n"
            "```\n",
            encoding="utf-8",
        )
        # Re-write issue with matching slice
        import spec_tree as st
        st.slice_issue(self.issue, self.root)
        (self.root / "tests/test_existing.py").unlink()
        sh(self.root, "git", "commit", "-qam", "retire old test")
        self.context = tc.create_context(self.issue, self.root, self.context_path)
        self.run_verify("implementer")
        code, out = self.check("ticket")
        self.assertEqual(code, 0, out)
        payload = json.loads((self.impl / "process-check-ticket.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["test-metrics"]["deleted_declared"], 1)
        self.assertEqual(payload["test-disposition"][0]["category"], "declared-retire")

        # Undeclared deletion of another test -> FAIL
        (self.root / "tests/test_fast.py").unlink()
        sh(self.root, "git", "commit", "-qam", "undeclared delete")
        code2, out2 = self.check("ticket")
        self.assertEqual(code2, 1, out2)
        self.assertIn("denied unless declared", out2)

    def test_evidence_pointer_accepts_polyglot_tests_pytest_selector_and_strict_supervisor(self):
        (self.root / "src" / "order.ts").write_text("export const close = () => true;\n", encoding="utf-8")
        (self.root / "src" / "order.test.ts").write_text("test('close', () => {});\n", encoding="utf-8")
        (self.root / "src" / "auth.spec.ts").write_text("it('auth', () => {});\n", encoding="utf-8")
        (self.root / "pkg").mkdir(parents=True, exist_ok=True)
        (self.root / "pkg" / "order_test.go").write_text("package pkg\n", encoding="utf-8")
        sh(self.root, "git", "add", "src/order.ts", "src/order.test.ts", "src/auth.spec.ts", "pkg/order_test.go")
        sh(self.root, "git", "commit", "-qm", "add polyglot test files")

        # Current candidate supervisor evidence has DoD-1; stale raw gen & impl/ have DoD-99.
        gen_cur = self.feature / "integration" / "raw" / "gen-cur" / "issue-001"
        gen_stale = self.feature / "integration" / "raw" / "zzz-stale" / "issue-001"
        gen_cur.mkdir(parents=True, exist_ok=True)
        gen_stale.mkdir(parents=True, exist_ok=True)
        (gen_cur / "verification-supervisor.json").write_text(
            json.dumps({"records": [{"id": "DoD-1"}]}), encoding="utf-8"
        )
        (gen_stale / "verification-supervisor.json").write_text(
            json.dumps({"records": [{"id": "DoD-99"}]}), encoding="utf-8"
        )
        (self.impl / "verification-supervisor.json").write_text(
            json.dumps({"records": [{"id": "DoD-99"}]}), encoding="utf-8"
        )
        (self.impl / "verification-implementer.json").write_text(
            json.dumps({"records": [{"id": "DoD-1"}]}), encoding="utf-8"
        )

        valid_cases = [
            "`src/order.ts:close` `src/order.test.ts` `verification-supervisor.json#DoD-1`",
            "`src/order.ts:close` `src/auth.spec.ts` `verification-supervisor.json#DoD-1`",
            "`src/order.ts:close` `pkg/order_test.go` `verification-supervisor.json#DoD-1`",
            "`src/a.py:f` `tests/test_dod.py::TestDod::test_ok` `verification-supervisor.json#DoD-1`",
            "`src/order.ts:close` `src/order.test.ts::should_close` `verification-supervisor.json#DoD-1`",
            "`src/a.py:f` `tests/test_dod.py::test_ok` `verification-implementer.json#DoD-1`",
        ]
        for text in valid_cases:
            with self.subTest(text=text):
                self.assertIsNone(
                    pc._evidence_pointer_problem(
                        text, self.root, self.impl, extra_dirs=[gen_cur], strict_supervisor=True
                    )
                )

        # Strict candidate binding refuses stale generation / impl fallback for verification-supervisor.json
        stale_err = pc._evidence_pointer_problem(
            "`src/a.py:f` `tests/test_dod.py::test_ok` `verification-supervisor.json#DoD-99`",
            self.root, self.impl, extra_dirs=[gen_cur], strict_supervisor=True,
        )
        self.assertIsNotNone(stale_err)
        self.assertIn("fragment is absent", stale_err)

        missing_ev = pc._evidence_pointer_problem(
            "`src/a.py:f` `tests/test_dod.py` `verification-supervisor.json#DoD-1`",
            self.root, self.impl, extra_dirs=[], strict_supervisor=True,
        )
        self.assertIsNotNone(missing_ev)
        self.assertIn("artifact is missing", missing_ev)

        absent_test = pc._evidence_pointer_problem(
            "`src/order.ts:close` `src/missing.test.ts` `verification-supervisor.json#DoD-1`",
            self.root, self.impl, extra_dirs=[gen_cur], strict_supervisor=True,
        )
        self.assertIsNotNone(absent_test)
        self.assertIn("absent at HEAD", absent_test)

    def test_medium_scope_production_exclude_red_binding_schema_list_and_internal_symlink(self):
        # #30: _production_files respects verify-policy.scope.production-exclude.
        sample_files = [
            {"status": "M", "path": "src/a.py", "old_path": None, "added": 1, "deleted": 0},
            {"status": "M", "path": "generated/x.py", "old_path": None, "added": 1, "deleted": 0},
            {"status": "M", "path": "docs/guide.md", "old_path": None, "added": 1, "deleted": 0},
        ]
        policy = {"scope": {"mode": "strict", "production-exclude": ["generated/**"]}}
        prod = [f["path"] for f in pc._production_files(sample_files, policy)]
        self.assertEqual(prod, ["src/a.py", "docs/guide.md"])

        # #34a: top-level JSON [] in manifest and verification-red.json fail via schema without AttributeError.
        rep = pc.Report()
        with tempfile.TemporaryDirectory() as tmp_dir:
            fake_impl = Path(tmp_dir)
            (fake_impl / "raw" / "g1").mkdir(parents=True)
            (fake_impl / "raw" / "g1" / pc.MANIFEST_NAME).write_text("[]\n", encoding="utf-8")
            pc._validate_manifest(rep, fake_impl, "issue-001", {}, "0" * 40)
            self.assertTrue(rep.failed)

            rep_red = pc.Report()
            (fake_impl / "verification-red.json").write_text("[]\n", encoding="utf-8")
            pc._validate_red(rep_red, fake_impl, ["tests/test_new.py"], self.root, self.context["base"],
                             issue_id="issue-001", head="HEAD")
            self.assertTrue(rep_red.failed)

            # #35: _safe_artifact rejects internal file and intermediate dir symlinks inside impl_dir.
            real_log = fake_impl / "raw" / "g1" / "real.log"
            real_log.write_text("ok\n", encoding="utf-8")
            (fake_impl / "raw" / "g1" / "link.log").symlink_to(real_log)
            with self.assertRaisesRegex(pc.InputError, "symlink"):
                pc._safe_artifact(fake_impl, "raw/g1/link.log")
            (fake_impl / "raw" / "dir_link").symlink_to(fake_impl / "raw" / "g1")
            with self.assertRaisesRegex(pc.InputError, "symlink"):
                pc._safe_artifact(fake_impl, "raw/dir_link/real.log")

        # #34b: _validate_red rejects cross-ticket issue mismatch, base mismatch, and non-ancestor commit.
        (self.root / "tests/test_new.py").write_text("assert True\n", encoding="utf-8")
        sh(self.root, "git", "add", "tests/test_new.py")
        sh(self.root, "git", "commit", "-qm", "add test")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = vi.main([
                "red", "--issue", str(self.issue), "--repo", str(self.root), "--id", "red-new",
                "--command", 'python3 -I -c "raise AssertionError(\'first-red\')"',
                "--expected-output", "first-red", "--test-path", "tests/test_new.py",
                "--host", "codex", "--agent", "development", "--session", "impl-session",
                "--model", "provider/dev", "--effort", "medium",
            ])
        self.assertEqual(rc, 0)
        red_path = self.impl / "verification-red.json"
        orig_red = json.loads(red_path.read_text(encoding="utf-8"))

        # Wrong issue -> FAIL
        rep_issue = pc.Report()
        bad_issue = dict(orig_red, issue="issue-999")
        red_path.write_text(json.dumps(bad_issue), encoding="utf-8")
        pc._validate_red(rep_issue, self.impl, ["tests/test_new.py"], self.root, self.context["base"],
                         issue_id="issue-001", head="HEAD")
        self.assertTrue(any("differs from ticket" in i["msg"] for i in rep_issue.items), rep_issue.items)

        # Wrong base -> FAIL
        rep_base = pc.Report()
        bad_base = dict(orig_red, base="f" * 40)
        red_path.write_text(json.dumps(bad_base), encoding="utf-8")
        pc._validate_red(rep_base, self.impl, ["tests/test_new.py"], self.root, self.context["base"],
                         issue_id="issue-001", head="HEAD")
        self.assertTrue(any("frozen context base" in i["msg"] for i in rep_base.items), rep_base.items)

        # Commit from an unrelated side branch (not ancestor of HEAD) -> FAIL
        cur_branch = sh(self.root, "git", "rev-parse", "--abbrev-ref", "HEAD")
        sh(self.root, "git", "checkout", "-q", "-b", "unrelated-branch", self.context["base"])
        (self.root / "src/a.py").write_text("a = 999\n", encoding="utf-8")
        sh(self.root, "git", "commit", "-qam", "unrelated commit")
        unrelated_sha = sh(self.root, "git", "rev-parse", "HEAD")
        sh(self.root, "git", "checkout", "-q", cur_branch)
        bad_commit = json.loads(json.dumps(orig_red))
        bad_commit["red_records"][0]["head"] = unrelated_sha
        red_path.write_text(json.dumps(bad_commit), encoding="utf-8")
        rep_anc = pc.Report()
        pc._validate_red(rep_anc, self.impl, ["tests/test_new.py"], self.root, self.context["base"],
                         issue_id="issue-001", head="HEAD")
        self.assertTrue(any("base..HEAD history" in i["msg"] for i in rep_anc.items), rep_anc.items)


if __name__ == "__main__":
    unittest.main()
