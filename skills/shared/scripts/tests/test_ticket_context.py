#!/usr/bin/env python3
"""Temporary-Git contract tests for frozen v4 ticket contexts and DoD parsing."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ticket_context as tc


SCRIPT = Path(__file__).resolve().parent.parent / "ticket_context.py"
SPEC_SCRIPT = Path(__file__).resolve().parent.parent / "spec_tree.py"
CONFIG = """# markdown is retained
```yaml
schema-version: 2
tracker: local
main-branch: main
repo-level: C
quality-gate: {fast: 'python3 -I tests/test_unit.py'}
host-budget: {total: 2, max-runs: 1, queue-timeout: 30}
verify-policy:
  ticket-max-files: 10
  ticket-max-loc: 400
  deny: [protocols/**]
  test-change: [tests/**]
  generated-refresh: []
  base-freeze: true
  attribution: quarantine
  gate-scope: {categories-file: null, non-gating: [perf, display], env-skip: true}
feature-closeout:
  mode: cooperative-ci
  ci: {provider: gitlab, base-url: 'https://gitlab.example.com', repository: group/project, workflow: full, artifact: verdict.json, token-env: GITLAB_TOKEN}
dispatch:
  schema-version: 1
  executor: subagent
  parallel-max: 1
  hosts:
    codex:
      supervisor-review: {model: supervisor, effort: high}
      development:
        default: {model: dev, effort: medium}
        escalated: {model: dev, effort: high}
enforcement: {review-trust: operator-attested}
```
"""
ISSUE = """---
feature-slug: demo
issue-id: issue-001
type: feature
status: confirmed
created: 2026-11-14
target-branch:
declared-scope: [src/a.py, tests/**]
---

# Demo

## 要做什么（What to build）

Implement it.

## 验收标准（DoD，可自动判定）

- [ ] `python3 -I tests/test_a.py` → 退出码 `0`；期望输出 `ok`
- [x] `python3 -I tests/test_b.py` → 退出码 `0`

## 备注

上游：tech-spec `demo-tech-spec-2026-11-14.md`，相关节 `#3`。
"""


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class TicketContextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        sh(self.root, "git", "init", "-q", "-b", "main")
        sh(self.root, "git", "config", "user.email", "test@example.com")
        sh(self.root, "git", "config", "user.name", "Test")
        self.feature = self.root / "dev/features/m/demo"
        self.feature.mkdir(parents=True)
        (self.root / "src").mkdir()
        (self.root / "tests").mkdir()
        (self.root / "src/a.py").write_text("a = 1\n", encoding="utf-8")
        (self.root / "tests/test_a.py").write_text("assert True\n", encoding="utf-8")
        self.spec = self.feature / "demo-tech-spec-2026-11-14.md"
        self.spec.write_text("# Spec\n\n## 3. Interface\n", encoding="utf-8")
        self.config = self.root / "dev/agents-config.md"
        self.config.write_text(CONFIG, encoding="utf-8")
        self.issue = self.feature / "issues/issue-001-demo.md"
        self.issue.parent.mkdir()
        self.issue.write_text(ISSUE, encoding="utf-8")
        sh(self.root, "git", "add", ".")
        sh(self.root, "git", "commit", "-qm", "base")
        self.main = sh(self.root, "git", "rev-parse", "HEAD")
        sh(self.root, "git", "checkout", "-qb", "feat/demo-issue-001")
        (self.root / "src/a.py").write_text("a = 2\n", encoding="utf-8")
        sh(self.root, "git", "commit", "-qam", "implement")
        self.head = sh(self.root, "git", "rev-parse", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_freezes_full_oids_hashes_scope_dod_and_output(self):
        output = self.feature / "impl/issue-001/ticket-context.json"
        context = tc.create_context(self.issue, self.root, output)
        self.assertEqual(context["schema"], "agent-dev.ticket-context/v4")
        self.assertEqual(context["target_branch"], "main")
        self.assertEqual(context["target_commit"], self.main)
        self.assertEqual(context["base"], self.main)
        self.assertEqual(context["source_head"], self.head)
        self.assertEqual(context["source_tree"], sh(self.root, "git", "rev-parse", "HEAD^{tree}"))
        for key in ("target_commit", "base", "source_head", "source_tree"):
            self.assertRegex(context[key], r"^[0-9a-f]{40}$")
        self.assertEqual(context["declared_scope"], ["src/a.py", "tests/**"])
        self.assertEqual(context["hashes"]["issue"], tc.issue_content_hash(self.issue))
        self.assertEqual(context["hashes"]["spec"], hashlib.sha256(self.spec.read_bytes()).hexdigest())
        self.assertEqual(context["hashes"]["config"], hashlib.sha256(self.config.read_bytes()).hexdigest())
        self.assertEqual([item["id"] for item in context["dod"]], ["DoD-1", "DoD-2"])
        self.assertEqual(context["dod"][0]["expected_exit"], 0)
        self.assertEqual(context["dod"][0]["expected_output"], "ok")
        self.assertEqual(context["dod"][1]["expected_output"], "")
        self.assertEqual(context["gate2_context_digest"], tc.context_digest(context))
        self.assertEqual(tc.load_context(output), context)
        self.assertEqual(tc.create_context(self.issue, self.root), context)

    def test_context_survives_all_real_delivery_phases_without_mocks(self):
        output = self.feature / "impl/issue-001/ticket-context.json"
        frozen = tc.create_context(self.issue, self.root, output)
        phases = ("confirmed", "start", "in-progress", "in-review", "mr-submitted", "merged", "done")
        for index, phase in enumerate(phases):
            with self.subTest(phase=phase):
                text = ISSUE.replace("status: confirmed", "status: " + phase)
                delivery = (
                    "verify-fails: %d\n" % index
                    + "dispatch: {host: codex, model: dev, attempts: %d}\n" % (index + 1)
                    + "tracker-iid: %d\ntracker-url: 'https://tracker.invalid/issues/%d'\n" % (index + 1, index + 1)
                )
                text = text.replace("created: 2026-11-14", delivery + "created: 2026-11-14")
                self.issue.write_text(text, encoding="utf-8")
                current = tc.create_context(self.issue, self.root)
                self.assertEqual(current, frozen)
                self.assertEqual(tc.load_context(output), frozen)
                self.assertEqual(tc.issue_content_hash(self.issue), frozen["hashes"]["issue"])
                self.assertEqual(current["hashes"]["dod"], frozen["hashes"]["dod"])
        changed = self.issue.read_text(encoding="utf-8").replace("python3 -I tests/test_a.py", "python3 -I tests/test_b.py")
        # Duplicate commands are rejected independently of the immutable hash.
        self.issue.write_text(changed, encoding="utf-8")
        with self.assertRaises(tc.ContextError):
            tc.create_context(self.issue, self.root)
        self.issue.write_text(text.replace("期望输出 `ok`", "期望输出 `changed`"), encoding="utf-8")
        changed_context = tc.create_context(self.issue, self.root)
        self.assertNotEqual(changed_context["hashes"]["issue"], frozen["hashes"]["issue"])
        self.assertNotEqual(changed_context["hashes"]["dod"], frozen["hashes"]["dod"])
        self.assertNotEqual(changed_context["gate2_context_digest"], frozen["gate2_context_digest"])
        self.issue.write_text(text.replace("退出码 `0`", "退出码 `1`"), encoding="utf-8")
        changed_exit = tc.create_context(self.issue, self.root)
        self.assertNotEqual(changed_exit["hashes"]["dod"], frozen["hashes"]["dod"])
        self.assertNotEqual(changed_exit["gate2_context_digest"], changed_context["gate2_context_digest"])

    def test_candidate_versions_strict_validation_and_original_bytes(self):
        self.assertTrue(callable(getattr(tc, "load_candidate_context", None)), "candidate reader required")
        self.assertEqual(hashlib.sha256(tc.SCHEMA_PATH.with_name(
            "ticket-context-v3.schema.json").read_bytes()).hexdigest(),
            "269894d191abaaf4ec687b5a8bdc733637a3d3416244905666f53dc51330602e")
        for version in ("v3", "v4"):
            context = tc.create_context(self.issue, self.root)
            context["schema"] = "agent-dev.ticket-context/" + version
            if version == "v3":
                context["architecture_updates"] = ["docs/architecture/core.json"]
            context["gate2_context_digest"] = tc.context_digest(context)
            path = self._write_context(context)
            original = path.read_bytes()
            self.assertEqual(tc.load_candidate_context(path), context)
            self.assertEqual(path.read_bytes(), original)
            if version == "v3":
                with self.assertRaises(tc.ContextError):
                    tc.load_context(path)
            for field, replacement in (("schema", "agent-dev.ticket-context/v5"),
                                       ("unknown", True), ("target_branch", "../bad"),
                                       ("config_path", "../config.md"),
                                       ("gate2_context_digest", "0" * 64)):
                bad = copy.deepcopy(context)
                bad[field] = replacement
                if field != "gate2_context_digest":
                    bad["gate2_context_digest"] = tc.context_digest(bad)
                with self.subTest(version=version, field=field), self.assertRaises(tc.ContextError):
                    tc.load_candidate_context(self._write_context(bad))
            bad = copy.deepcopy(context)
            bad["dod"][0]["command"] = "changed"
            bad["gate2_context_digest"] = tc.context_digest(bad)
            with self.assertRaisesRegex(tc.ContextError, "DoD hash"):
                tc.load_candidate_context(self._write_context(bad))
            if version == "v3":
                bad = copy.deepcopy(context)
                bad["architecture_updates"].append("other")
                with self.assertRaisesRegex(tc.ContextError, "digest"):
                    tc.load_candidate_context(self._write_context(bad))
        path.write_text('{"schema": 1, "schema": 2}')
        with self.assertRaisesRegex(tc.ContextError, "duplicate"):
            tc.load_candidate_context(path)

    def archive_cli(self, source=None, sha=None):
        source = source or self.config
        sha = sha or hashlib.sha256(source.read_bytes()).hexdigest()
        return subprocess.run([sys.executable, "-I", str(SCRIPT), "archive-config",
                               "--feature-dir", str(self.feature), "--source", str(source),
                               "--expected-sha", sha], capture_output=True, text=True)

    def test_archive_config_cli_authentication_idempotency_conflict_and_boundaries(self):
        self.assertTrue(callable(getattr(tc, "archive_config", None)), "archive registration required")
        sha = hashlib.sha256(self.config.read_bytes()).hexdigest()
        original = self.config.read_bytes()
        result = self.archive_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt, {"source_path": str(self.config.resolve()), "sha256": sha, "size": len(original)})
        directory = self.feature / "config-snapshots"
        snapshot = directory / (sha + ".md")
        receipt_path = directory / (sha + ".receipt.json")
        receipt_bytes = receipt_path.read_bytes()
        self.assertEqual(snapshot.read_bytes(), original)
        self.assertEqual(self.archive_cli().returncode, 0)
        self.assertEqual(receipt_path.read_bytes(), receipt_bytes)
        self.assertEqual(self.archive_cli(sha="0" * 64).returncode, 2)
        invalid = self.feature / "invalid.md"
        invalid.write_text("invalid config")
        self.assertEqual(self.archive_cli(source=invalid).returncode, 2)
        snapshot.write_text("conflict")
        self.assertEqual(self.archive_cli().returncode, 2)
        self.assertEqual(snapshot.read_text(), "conflict")
        snapshot.unlink()
        snapshot.symlink_to(self.config)
        self.assertEqual(self.archive_cli().returncode, 2)
        snapshot.unlink()
        receipt_path.unlink()
        receipt_path.symlink_to(self.config)
        self.assertEqual(self.archive_cli().returncode, 2)
        receipt_path.unlink()
        directory.rmdir()
        directory.symlink_to(self.root / "tests", target_is_directory=True)
        self.assertEqual(self.archive_cli().returncode, 2)
        self.assertFalse((self.root / "tests" / (sha + ".md")).exists())
        self.assertEqual(self.config.read_bytes(), original)

    def test_v2_context_is_rejected_without_automatic_migration(self):
        context = tc.create_context(self.issue, self.root)
        context["schema"] = "agent-dev.ticket-context/v2"
        context["dod"] = [{"id": "DoD-1", "command": "python3 -I tests/test_a.py", "expected": "0"}]
        path = self._write_context(context)
        with self.assertRaisesRegex(tc.ContextError, "schema|const|expected"):
            tc.load_context(path)
        self.assertEqual(json.loads(path.read_text())["schema"], "agent-dev.ticket-context/v2")

    def test_target_branch_precedence_local_human_slug_and_legacy_since(self):
        config = {"main-branch": "main", "feature-closeout": {
            "mode": "local-human", "integration-branch": "feat/<feature-slug>", "since": None}}
        fm = {"feature-slug": "demo", "created": "2026-11-14"}
        self.assertEqual(tc.target_branch(config, fm), "feat/demo")
        fm["target-branch"] = "release/ticket"
        self.assertEqual(tc.target_branch(config, fm), "release/ticket")
        del fm["target-branch"]
        del fm["feature-slug"]
        self.assertEqual(tc.target_branch(config, fm, self.feature), "feat/demo")
        config["feature-closeout"]["since"] = "2026-11-01"
        fm["created"] = "2026-10-01"
        self.assertEqual(tc.target_branch(config, fm, self.feature), "main")
        for mode in ("server-enforced", "cooperative-ci"):
            config["feature-closeout"]["mode"] = mode
            self.assertEqual(tc.target_branch(config, fm), "main")
        config["feature-closeout"]["mode"] = "local-human"
        fm["target-branch"] = {}
        # 空块按未写处理：created 早于 since 时回落 main
        self.assertEqual(tc.target_branch(config, fm), "main")
        fm["created"] = "2026-11-14"
        self.assertEqual(tc.target_branch(config, fm, self.feature), "feat/demo")
        fm["created"] = "2026-10-01"
        fm["target-branch"] = "../bad"
        with self.assertRaisesRegex(tc.ContextError, "invalid target"):
            tc.target_branch(config, fm)

    def test_target_branch_pr_mode_uses_the_integration_branch(self):
        config = {"main-branch": "main", "feature-closeout": {
            "mode": "pr", "integration-branch": "feat/<feature-slug>", "since": None}}
        fm = {"feature-slug": "demo", "created": "2026-11-14"}
        self.assertEqual(tc.target_branch(config, fm), "feat/demo")
        config["feature-closeout"]["since"] = "2026-11-01"
        fm["created"] = "2026-10-01"
        self.assertEqual(tc.target_branch(config, fm, self.feature), "main")
        config["feature-closeout"]["mode"] = "pr-api"
        with self.assertRaisesRegex(tc.ContextError, "unsupported feature-closeout.mode"):
            tc.target_branch(config, {"feature-slug": "demo"})

    def test_dod_empty_duplicate_and_malformed_fail(self):
        good = tc.parse_issue(self.issue)
        self.assertEqual([item["command"] for item in good["dod"]],
                         ["python3 -I tests/test_a.py", "python3 -I tests/test_b.py"])
        bad_sections = (
            "## 验收标准（DoD）\n\n无\n",
            "## 验收标准（DoD）\n- [ ] plain-command\n",
            "## 验收标准（DoD）\n- [ ] ``\n",
            "## 验收标准（DoD）\n- [] `command`\n",
            "## 验收标准（DoD）\n- [ ] prefix `command`\n",
            "## 验收标准（DoD）\n- [ ] `same`\n- [x] `same`\n",
            "## 验收标准（DoD）\n- [ ] `unterminated\n",
            "## 验收标准（DoD）\n- [ ] `cmd` → 期望输出 `old`\n",
            "## 验收标准（DoD）\n- [ ] `cmd` → 退出码 `zero`\n",
            "## 验收标准（DoD）\n- [ ] `cmd` → 期望输出 `x`；退出码 `0`\n",
            "## 验收标准（DoD）\n- [ ] `cmd` → 退出码 `0`；退出码 `1`\n",
            "## 验收标准（DoD）\n- [ ] `cmd` → 退出码 `0`；期望输出 ``\n",
        )
        for section in bad_sections:
            with self.subTest(section=section):
                path = self.feature / "issues/bad.md"
                path.write_text("---\nissue-id: issue-002\n---\n" + section, encoding="utf-8")
                with self.assertRaises(tc.ContextError):
                    tc.parse_issue(path)

    def test_deterministic_fraction_sampling_and_tamper_detection(self):
        context = tc.create_context(self.issue, self.root)
        material = "%s:%s" % (context["gate2_context_digest"], context["issue_id"])
        position = int.from_bytes(hashlib.sha256(material.encode("utf-8")).digest(), "big")
        expected = Fraction(position, 1 << 256) < Fraction(1, 3)
        self.assertEqual(tc.select_conformance(context, "1/3"), expected)
        self.assertEqual(tc.select_conformance(copy.deepcopy(context), Fraction(1, 3)), expected)
        self.assertTrue(tc.select_conformance(context, 1))
        for rate in (0, -1, "2", "1/0", "bad", True, None):
            with self.subTest(rate=rate), self.assertRaises(tc.ContextError):
                tc.select_conformance(context, rate)
        tampered = copy.deepcopy(context)
        tampered["declared_scope"].append("src/other.py")
        with self.assertRaisesRegex(tc.ContextError, "digest mismatch"):
            tc.load_context(self._write_context(tampered))
        with self.assertRaisesRegex(tc.ContextError, "tampered"):
            tc.select_conformance(tampered, "1/3")

    def test_worktree_git_oids_with_primary_dev_symlink(self):
        worktree = self.root.parent / (self.root.name + "-worktree")
        sh(self.root, "git", "worktree", "add", "-q", str(worktree), "-b", "feat/context-worktree")
        shutil.rmtree(worktree / "dev")
        (worktree / "dev").symlink_to(self.root / "dev", target_is_directory=True)
        output = self.feature / "impl/issue-001/worktree-context.json"
        context = tc.create_context(self.issue, worktree, output, primary_repo=self.root)
        self.assertEqual(context["source_head"], self.head)
        self.assertEqual(context["target_commit"], self.main)
        self.assertEqual(context["config_path"], "dev/agents-config.md")
        self.assertTrue(output.is_file())
        self.assertEqual(tc.load_context(output), context)

    def _write_context(self, context):
        path = self.feature / "impl/issue-001/test-context.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(context), encoding="utf-8")
        return path

    def test_paths_outside_repo_missing_target_and_empty_scope_fail(self):
        outside = Path(self.tmp.name).parent / "outside-ticket-context-test.md"
        outside.write_text(ISSUE, encoding="utf-8")
        try:
            with self.assertRaisesRegex(tc.ContextError, "inside repo"):
                tc.create_context(outside, self.root)
            with self.assertRaisesRegex(tc.ContextError, "inside repo"):
                tc.create_context(self.issue, self.root, outside)
        finally:
            outside.unlink()

        self.issue.write_text(ISSUE.replace("tech-spec `demo-tech-spec-2026-11-14.md`",
                                            "tech-spec `../../../../etc/passwd`"), encoding="utf-8")
        with self.assertRaisesRegex(tc.ContextError, "inside repo|cannot be resolved"):
            tc.create_context(self.issue, self.root)
        self.issue.write_text(ISSUE.replace("declared-scope: [src/a.py, tests/**]",
                                            "declared-scope: []"), encoding="utf-8")
        with self.assertRaisesRegex(tc.ContextError, "non-empty"):
            tc.create_context(self.issue, self.root)
        self.issue.write_text(ISSUE.replace("target-branch:\n", "target-branch: missing\n"), encoding="utf-8")
        with self.assertRaisesRegex(tc.ContextError, "rev-parse"):
            tc.create_context(self.issue, self.root)

    def prepare_plan(self):
        self.spec.write_text("---\nstatus: 已确认（待拆解）\n---\n# Spec\n", encoding="utf-8")
        self.issue.write_text(ISSUE.replace("declared-scope: [src/a.py, tests/**]", "declared-scope: [src/a.py]"), encoding="utf-8")
        docs = self.root / "docs/features/m/demo"
        docs.mkdir(parents=True, exist_ok=True)
        prd = docs / "demo-prd-2026-11-14.md"
        prd.write_text("# PRD\n\n### 端到端验收场景\n- AC-1：Given 测试输入，When 执行测试，Then 退出码为 0\n", encoding="utf-8")
        digest = hashlib.sha256(prd.read_bytes()).hexdigest()
        (self.feature / "acceptance-plan.yaml").write_text(f"""schema: agent-dev.feature-acceptance/v2
tech_spec: demo-tech-spec-2026-11-14.md
documents:
  prd:
    path: docs/features/m/demo/demo-prd-2026-11-14.md
    sha256: {digest}
cases:
  AC-1:
    title: 命令验收
    source: {{document: prd, anchor: AC-1}}
    required: true
    executor: command
    oracle: auto
    preconditions: [环境：隔离测试环境]
    steps: [执行测试]
    expected: 退出码为 0
    command: python3 -I tests/test_a.py
    assertions: {{exit: 0}}
    evidence: [log]
""", encoding="utf-8")

    def write_second_plan_issue(self, blocked="[]", scope="src/b.py"):
        text = self.issue.read_text(encoding="utf-8").replace("issue-001", "issue-002")
        text = text.replace("status: confirmed", "status: proposed\nblocked-by: " + blocked)
        text = text.replace("declared-scope: [src/a.py]", "declared-scope: [" + scope + "]")
        path = self.feature / "issues/issue-002-demo.md"
        path.write_text(text, encoding="utf-8")
        return path

    def test_check_plan_validates_group_and_cli(self):
        self.prepare_plan()
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(result["ok"], result["errors"])
        cli = subprocess.run([sys.executable, "-I", str(SCRIPT), "check-plan", "--issue", str(self.issue),
                              "--repo", str(self.root)], capture_output=True, text=True)
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        self.assertTrue(json.loads(cli.stdout)["ok"])

    def test_check_plan_rejects_missing_source_ac(self):
        self.prepare_plan()
        prd = self.root / "docs/features/m/demo/demo-prd-2026-11-14.md"
        prd.write_text(prd.read_text() + "- AC-2：Given 新场景，When 未承接，Then 校验失败\n", encoding="utf-8")
        result = tc.check_plan(self.issue, self.root)
        self.assertFalse(result["ok"])
        self.assertTrue(any("sha256" in error or "覆盖不完整" in error for error in result["errors"]), result["errors"])

    def test_check_plan_rejects_cycles_and_unserialised_overlap(self):
        self.prepare_plan()
        self.issue.write_text(self.issue.read_text(encoding="utf-8").replace(
            "status: confirmed", "status: proposed\nblocked-by: [issue-002]"), encoding="utf-8")
        self.write_second_plan_issue(blocked="[issue-001]")
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(any("cycle" in error for error in result["errors"]), result["errors"])
        self.issue.write_text(self.issue.read_text(encoding="utf-8").replace("blocked-by: [issue-002]", "blocked-by: []"), encoding="utf-8")
        second = self.feature / "issues/issue-002-demo.md"
        second.write_text(second.read_text(encoding="utf-8").replace("blocked-by: [issue-001]", "blocked-by: []")
                          .replace("declared-scope: [src/b.py]", "declared-scope: [src/a.py]"), encoding="utf-8")
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(any("overlapping scope" in error for error in result["errors"]), result["errors"])

    # ---------- spec §3.1 tree closure and 方案切片 (spec-tree-version: 1) ----------

    def write_v1_spec(self, tree="src/\n  a.py [修改] a() 增加幂等校验\n  b.py [新增] 幂等键工具\n"):
        self.spec.write_text("---\nstatus: 已确认（待拆解）\nspec-tree-version: 1\n---\n\n# Spec\n\n"
                             "### 3.1 模块拆解\n\n```text\n%s```\n" % tree, encoding="utf-8")

    def scope_issue(self, scope):
        self.issue.write_text(ISSUE.replace("declared-scope: [src/a.py, tests/**]",
                                            "declared-scope: [%s]" % scope), encoding="utf-8")

    def generate_slice(self, issue=None):
        cli = subprocess.run([sys.executable, "-I", str(SPEC_SCRIPT), "slice",
                              "--issue", str(issue or self.issue), "--repo", str(self.root)],
                             capture_output=True, text=True)
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)

    def test_check_plan_v1_closure_accepts_full_projection(self):
        self.prepare_plan()
        self.write_v1_spec()
        self.scope_issue("src/*.py")
        self.generate_slice()
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["warnings"], [])
        cli = subprocess.run([sys.executable, "-I", str(SCRIPT), "check-plan", "--issue", str(self.issue),
                              "--repo", str(self.root)], capture_output=True, text=True)
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        self.assertEqual(json.loads(cli.stdout)["warnings"], [])
        context = tc.create_context(self.issue, self.root)
        self.assertEqual(context["declared_scope"], ["src/*.py"])

    def test_check_plan_v1_rejects_uncovered_tree_file(self):
        self.prepare_plan()
        self.write_v1_spec()
        self.scope_issue("src/a.py")
        self.generate_slice()
        result = tc.check_plan(self.issue, self.root)
        self.assertFalse(result["ok"])
        self.assertTrue(any("no active ticket declared-scope covers it" in error and "b.py" in error
                            for error in result["errors"]), result["errors"])

    def test_check_plan_v1_rejects_scope_beyond_tree_and_zero_hit_glob(self):
        self.prepare_plan()
        self.write_v1_spec()
        self.scope_issue("src/*.py, src/missing.py")
        self.generate_slice()
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(any("src/missing.py" in error and "absent from the spec 3.1 tree" in error
                            for error in result["errors"]), result["errors"])
        self.scope_issue("src/*.py, tests/*.py")
        self.generate_slice()
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(any("tests/*.py" in error and "matches no tree file" in error
                            for error in result["errors"]), result["errors"])

    def test_check_plan_v1_rejects_stale_and_missing_slice(self):
        self.prepare_plan()
        self.write_v1_spec()
        self.scope_issue("src/*.py")
        self.generate_slice()
        self.issue.write_text(self.issue.read_text(encoding="utf-8").replace(
            "declared-scope: [src/*.py]", "declared-scope: [src/a.py]"), encoding="utf-8")
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(any("stale" in error for error in result["errors"]), result["errors"])
        self.scope_issue("src/*.py")
        self.generate_slice()
        text = self.issue.read_text(encoding="utf-8")
        self.issue.write_text(re.sub(r"^## 方案切片.*?(?=^## )", "", text, flags=re.S | re.M), encoding="utf-8")
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(any("lacks a 方案切片" in error for error in result["errors"]), result["errors"])

    def test_create_context_freeze_verifies_slice(self):
        self.prepare_plan()
        self.write_v1_spec()
        self.scope_issue("src/*.py")
        self.generate_slice()
        output = self.feature / "impl/issue-001/slice-context.json"
        tc.create_context(self.issue, self.root, output)
        self.spec.write_text(self.spec.read_text(encoding="utf-8").replace(
            "a.py [修改] a() 增加幂等校验", "a.py [修改] a() 改为串行关单"), encoding="utf-8")
        with self.assertRaisesRegex(tc.ContextError, "stale|SHA256"):
            tc.create_context(self.issue, self.root)

    def test_check_plan_legacy_spec_gets_diagnostics_not_errors(self):
        self.prepare_plan()
        self.spec.write_text("---\nstatus: 已确认（待拆解）\n---\n# Spec\n\n### 3.1 模块拆解\n\n```text\n"
                             "src/\n  a.py [修改] 旧方案树\n  b.py [新增] 旧方案新增\n```\n", encoding="utf-8")
        self.scope_issue("src/a.py")
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(result["ok"], result["errors"])
        self.assertTrue(any("no active ticket declared-scope covers it" in warning and "b.py" in warning
                            for warning in result["warnings"]), result["warnings"])
        self.spec.write_text("---\nstatus: 已确认（待拆解）\n---\n# Spec\n", encoding="utf-8")
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(result["ok"], result["errors"])
        self.assertTrue(any("no §3.1" in warning for warning in result["warnings"]), result["warnings"])

    def test_check_plan_cancelled_ticket_stops_covering_tree(self):
        self.prepare_plan()
        self.write_v1_spec()
        self.scope_issue("src/a.py")
        self.generate_slice()
        second = self.write_second_plan_issue(blocked="[issue-001]", scope="src/b.py")
        self.generate_slice()
        self.generate_slice(second)
        result = tc.check_plan(self.issue, self.root)
        self.assertTrue(result["ok"], result["errors"])
        second.write_text(second.read_text(encoding="utf-8").replace("status: proposed", "status: cancelled"),
                          encoding="utf-8")
        result = tc.check_plan(self.issue, self.root)
        self.assertFalse(result["ok"])
        self.assertTrue(any("b.py" in error and "covers it" in error for error in result["errors"]), result["errors"])

    def test_check_plan_validates_transient_closure_and_reports_test_summary(self):
        self.prepare_plan()
        self.spec.write_text(
            "---\nstatus: 已确认（待拆解）\nspec-tree-version: 1\n---\n# Spec\n\n### 3.1 模块拆解\n\n```text\n"
            "<repo>/\n"
            "  src/a.py [修改] a\n"
            "  tests/transient/c1/slice_a.py [临时] 并行切片\n"
            "  tests/unit/test_a.py [修改] 收尾归并\n"
            "```\n",
            encoding="utf-8",
        )
        self.scope_issue("src/a.py")
        second = self.write_second_plan_issue(blocked="[issue-001]", scope="tests/unit/test_a.py")
        self.scope_issue("src/a.py, tests/transient/c1/slice_a.py")
        self.generate_slice()
        self.generate_slice(second)
        # Missing downstream cleanup of [临时] -> FAIL
        bad = tc.check_plan(self.issue, self.root)
        self.assertFalse(bad["ok"])
        self.assertTrue(any("downstream consolidation" in e for e in bad["errors"]), bad["errors"])
        # Downstream ticket covers [临时] -> PASS + test_plan_summary
        second.write_text(
            second.read_text(encoding="utf-8").replace(
                "declared-scope: [tests/unit/test_a.py]",
                "declared-scope: [tests/unit/test_a.py, tests/transient/c1/slice_a.py]",
            ),
            encoding="utf-8",
        )
        self.generate_slice(second)
        good = tc.check_plan(self.issue, self.root)
        self.assertTrue(good["ok"], good["errors"])
        self.assertEqual(good["test_plan_summary"]["transient"], ["tests/transient/c1/slice_a.py"])
        self.assertEqual(good["test_plan_summary"]["net_delta"], 0)

    def test_cli_create_show_validate(self):
        output = self.feature / "impl/issue-001/cli-context.json"
        create = subprocess.run([sys.executable, "-I", str(SCRIPT), "create", "--issue", str(self.issue),
                                 "--repo", str(self.root), "--output", str(output)],
                                capture_output=True, text=True)
        self.assertEqual(create.returncode, 0, create.stdout + create.stderr)
        created = json.loads(create.stdout)
        self.assertEqual(created["source_head"], self.head)
        show = subprocess.run([sys.executable, "-I", str(SCRIPT), "show", "--context", str(output)],
                              capture_output=True, text=True)
        self.assertEqual(show.returncode, 0, show.stdout + show.stderr)
        self.assertEqual(json.loads(show.stdout), created)
        validate = subprocess.run([sys.executable, "-I", str(SCRIPT), "validate", str(output)],
                                  capture_output=True, text=True)
        self.assertEqual(validate.returncode, 0, validate.stdout + validate.stderr)
        self.assertTrue(json.loads(validate.stdout)["ok"])

    def test_scopes_overlap_handles_double_star_and_dual_glob_parent_prefixes(self):
        # Single-glob vs concrete path via globmatch (must return strict bool)
        self.assertIs(tc._scopes_overlap("src/foo.py", "src/**/*.py"), True)
        self.assertIs(tc._scopes_overlap("src/**/*.py", "src/foo.py"), True)
        self.assertIs(tc._scopes_overlap("src/nested/foo.py", "src/**/*.py"), True)
        self.assertIs(tc._scopes_overlap("src/auth/secret.py", "src/*.py"), False)

        # Trailing-slash directory scopes (is_concrete_path("src/") == False)
        self.assertIs(tc._scopes_overlap("src/", "src/foo.py"), True)
        self.assertIs(tc._scopes_overlap("src/foo.py", "src/"), True)
        self.assertIs(tc._scopes_overlap("src/", "src/sub/"), True)
        self.assertIs(tc._scopes_overlap("src/", "src/sub/*.py"), True)
        self.assertIs(tc._scopes_overlap("a/", "b/"), False)
        self.assertIs(tc._scopes_overlap("a/", "a_extra/"), False)
        self.assertIs(tc._scopes_overlap("a/", "a_extra/foo.py"), False)

        # Dual-glob parent directory prefix checks
        self.assertIs(tc._scopes_overlap("src/test_*.py", "src/test_auth*.py"), True)
        self.assertIs(tc._scopes_overlap("src/a/**", "src/a/sub/*.py"), True)
        self.assertIs(tc._scopes_overlap("*.py", "foo_*.py"), True)
        self.assertIs(tc._scopes_overlap("src/a/*.py", "src/b/*.py"), False)
        self.assertIs(tc._scopes_overlap("pkg/foo_*.go", "cmd/bar_*.go"), False)

        # End-to-end check_plan rejects parallel unserialized tickets with overlapping dual-globs
        self.prepare_plan()

        def set_pair(scope1, scope2):
            self.scope_issue(scope1)
            text2 = ISSUE.replace("issue-001", "issue-002")
            text2 = text2.replace("status: confirmed", "status: proposed\nblocked-by: []")
            text2 = text2.replace("declared-scope: [src/a.py, tests/**]", "declared-scope: [%s]" % scope2)
            (self.feature / "issues/issue-002-demo.md").write_text(text2, encoding="utf-8")

        set_pair("src/test_*.py", "src/test_auth*.py")
        bad_dual = tc.check_plan(self.issue, self.root)
        self.assertFalse(bad_dual["ok"])
        self.assertTrue(any("overlapping scope" in e for e in bad_dual["errors"]), bad_dual["errors"])

        # End-to-end check_plan rejects concrete path vs ** glob and trailing-slash dir scope
        set_pair("src/foo.py", "src/**/*.py")
        bad_concrete = tc.check_plan(self.issue, self.root)
        self.assertFalse(bad_concrete["ok"])
        self.assertTrue(any("overlapping scope" in e for e in bad_concrete["errors"]), bad_concrete["errors"])

        set_pair("src/", "src/foo.py")
        bad_dir = tc.check_plan(self.issue, self.root)
        self.assertFalse(bad_dir["ok"])
        self.assertTrue(any("overlapping scope" in e for e in bad_dir["errors"]), bad_dir["errors"])

        # Sibling directory globs and sibling trailing-slash directories do not overlap
        set_pair("src/a/*.py", "src/b/*.py")
        good_sibling = tc.check_plan(self.issue, self.root)
        self.assertTrue(good_sibling["ok"], good_sibling["errors"])

        set_pair("a/", "a_extra/")
        good_dir_sibling = tc.check_plan(self.issue, self.root)
        self.assertTrue(good_dir_sibling["ok"], good_dir_sibling["errors"])

    def test_load_context_rejects_nan_archive_config_concurrent_atomic_and_single_issue_read(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest import mock

        # 1. _load_context rejects NaN / Infinity.
        nan_path = self.feature / "impl/issue-001/nan-context.json"
        nan_path.parent.mkdir(parents=True, exist_ok=True)
        nan_path.write_text('{"schema": "agent-dev.ticket-context/v4", "bad": NaN}\n', encoding="utf-8")
        with self.assertRaisesRegex(tc.ContextError, "non-finite JSON"):
            tc.load_context(nan_path)

        # 2. Concurrent archive_config calls succeed atomically without FileExistsError.
        cfg_path = self.root / "dev/agents-config.md"
        cfg_sha = hashlib.sha256(cfg_path.read_bytes()).hexdigest()
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(lambda _: tc.archive_config(self.feature, cfg_path, cfg_sha), range(4)))
        self.assertEqual(len(receipts), 4)
        self.assertTrue(all(r["sha256"] == cfg_sha for r in receipts))

        # 3. create_context reads issue.md only once (no redundant frontmatter/hash re-reads).
        issue_resolved = self.issue.resolve()
        reads = []
        real_read_text = Path.read_text
        def counting_read_text(p, *args, **kwargs):
            if p.resolve() == issue_resolved:
                reads.append(p)
            return real_read_text(p, *args, **kwargs)
        with mock.patch.object(Path, "read_text", autospec=True, side_effect=counting_read_text):
            ctx = tc.create_context(self.issue, self.root)
        self.assertEqual(ctx["issue_id"], "issue-001")
        self.assertEqual(len(reads), 1, f"expected 1 read of issue.md, got {len(reads)}")


class RepoRootCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        sh(self.root, "git", "init", "-q", "-b", "main")
        sh(self.root, "git", "config", "user.email", "test@example.com")
        sh(self.root, "git", "config", "user.name", "Test")
        (self.root / "a.txt").write_text("hi\n", encoding="utf-8")
        sh(self.root, "git", "add", "a.txt")
        sh(self.root, "git", "commit", "-qm", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def test_fast_path_skips_git_subprocess_for_repo_and_worktree(self):
        from unittest import mock
        import shared_common

        sub = self.root / "nested" / "dir"
        sub.mkdir(parents=True)
        wt = Path(self.tmp.name) / "wt"
        sh(self.root, "git", "worktree", "add", "-q", str(wt), "-b", "feat/wt")
        wt_sub = wt / "nested"
        wt_sub.mkdir()

        with mock.patch.object(shared_common, "git_run", side_effect=AssertionError("unexpected git subprocess")):
            self.assertEqual(shared_common.repo_root(self.root), self.root.resolve())
            self.assertEqual(shared_common.repo_root(sub), self.root.resolve())
            self.assertEqual(tc._repo_root(sub), self.root.resolve())
            self.assertEqual(shared_common.repo_root(wt_sub), wt.resolve())
            self.assertEqual(tc._repo_root(wt_sub), wt.resolve())

    def test_nested_repo_delete_reinit_dotgit_and_env_override(self):
        import os
        from unittest import mock
        import shared_common

        # Populate cache with outer repo.
        inner = self.root / "inner"
        inner.mkdir()
        self.assertEqual(tc._repo_root(inner), self.root.resolve())

        # Initializing a nested git repo after caching must immediately resolve to inner.
        sh(inner, "git", "init", "-q", "-b", "main")
        self.assertEqual(tc._repo_root(inner), inner.resolve())

        # Removing inner/.git must fall back cleanly to outer repo.
        shutil.rmtree(inner / ".git")
        self.assertEqual(tc._repo_root(inner), self.root.resolve())

        # Removing outer/.git must fail (and negative result must not be cached once re-inited).
        shutil.rmtree(self.root / ".git")
        with self.assertRaises(tc.ContextError):
            tc._repo_root(self.root)
        sh(self.root, "git", "init", "-q", "-b", "main")
        self.assertEqual(tc._repo_root(self.root), self.root.resolve())

        # Running inside `.git/` itself must still fail like `git rev-parse --show-toplevel`.
        with self.assertRaises(tc.ContextError):
            tc._repo_root(self.root / ".git")

        # Setting GIT_DIR bypasses fast path and invokes git_run.
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.root / ".git")}), \
             mock.patch.object(shared_common, "git_run", wraps=shared_common.git_run) as spy:
            shared_common.repo_root(self.root)
            self.assertTrue(spy.called)


if __name__ == "__main__":
    unittest.main()
