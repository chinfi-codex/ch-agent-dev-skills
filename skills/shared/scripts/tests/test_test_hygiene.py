#!/usr/bin/env python3
"""Unit tests for test_hygiene anti-bloat engine, AST append-only and quarantine clock."""
from __future__ import annotations

import datetime as _dt
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import agents_config as ac
import spec_tree as st
import test_hygiene as th


def sh(repo: Path, *args: str) -> str:
    result = subprocess.run(args, cwd=str(repo), capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError("%s failed: %s\n%s" % (args, result.stdout, result.stderr))
    return result.stdout.strip()


def make_policy(**gov_overrides):
    gov = dict(ac._TEST_GOVERNANCE_DEFAULTS)
    gov["mode"] = "semantic-tiered"
    gov.update(gov_overrides)
    return {
        "test-change": ["tests/**"],
        "quarantine-max-age-days": 14,
        "test-governance": gov,
    }


class TestHygieneEngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        sh(self.repo, "git", "init", "-q", "-b", "main")
        sh(self.repo, "git", "config", "user.email", "test@example.com")
        sh(self.repo, "git", "config", "user.name", "Test")
        (self.repo / "tests" / "unit").mkdir(parents=True)
        (self.repo / "tests" / "unit" / "test_order.py").write_text(
            "import unittest\n\n"
            "CASES = [(1, 2)]\n\n"
            "class OrderTest(unittest.TestCase):\n"
            "    def test_existing(self):\n"
            "        self.assertEqual(1 + 1, 2)\n",
            encoding="utf-8",
        )
        (self.repo / "tests" / "unit" / "test_param.py").write_text(
            "import pytest\n\n"
            "@pytest.mark.parametrize('a,b', [\n"
            "    (1, 2)\n"
            "])\n"
            "def test_add(a, b):\n"
            "    assert a + 1 == b\n",
            encoding="utf-8",
        )
        (self.repo / "tests" / "unit" / "test_legacy.py").write_text(
            "assert True\n", encoding="utf-8"
        )
        (self.repo / "tests" / "unit" / "order.spec.ts").write_text(
            "test('old', () => { expect(1).toBe(1); });\n", encoding="utf-8"
        )
        sh(self.repo, "git", "add", ".")
        sh(self.repo, "git", "commit", "-qm", "base")
        self.base = sh(self.repo, "git", "rev-parse", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def _commit(self, msg: str = "change") -> str:
        sh(self.repo, "git", "add", "-A")
        sh(self.repo, "git", "commit", "-qm", msg)
        return sh(self.repo, "git", "rev-parse", "HEAD")

    def test_python_ast_append_only_accepts_new_method_and_parametrize_append(self):
        (self.repo / "tests" / "unit" / "test_order.py").write_text(
            "import unittest\n\n"
            "CASES = [(1, 2), (2, 3)]\n\n"
            "class OrderTest(unittest.TestCase):\n"
            "    def test_existing(self):\n"
            "        self.assertEqual(1 + 1, 2)\n\n"
            "    def test_new_case(self):\n"
            "        self.assertEqual(2 + 2, 4)\n",
            encoding="utf-8",
        )
        (self.repo / "tests" / "unit" / "test_param.py").write_text(
            "import pytest\n\n"
            "@pytest.mark.parametrize('a,b', [\n"
            "    (1, 2),\n"
            "    (3, 4),\n"
            "])\n"
            "def test_add(a, b):\n"
            "    assert a + 1 == b\n",
            encoding="utf-8",
        )
        head = self._commit("append tests")
        ok1, _ = th.is_append_only_change(self.repo, self.base, head, "tests/unit/test_order.py")
        ok2, _ = th.is_append_only_change(self.repo, self.base, head, "tests/unit/test_param.py")
        self.assertTrue(ok1)
        self.assertTrue(ok2)

    def test_adversarial_a_weakening_existing_assertion_while_appending_is_rejected(self):
        (self.repo / "tests" / "unit" / "test_order.py").write_text(
            "import unittest\n\n"
            "CASES = [(1, 2)]\n\n"
            "class OrderTest(unittest.TestCase):\n"
            "    def test_existing(self):\n"
            "        self.assertTrue(True)\n\n"
            "    def test_new_case(self):\n"
            "        self.assertEqual(2 + 2, 4)\n",
            encoding="utf-8",
        )
        head = self._commit("weaken while appending")
        ok, reason = th.is_append_only_change(self.repo, self.base, head, "tests/unit/test_order.py")
        self.assertFalse(ok)
        self.assertIn("test_existing", reason)

        files = th._diff_entries(self.repo, self.base, head)
        res = th.classify_test_changes(self.repo, self.base, head, files, make_policy())
        self.assertEqual(res["appended"], [])
        self.assertEqual(res["review_queue"], ["tests/unit/test_order.py"])
        self.assertEqual(res["disposition"][0]["category"], "contract-evolve")

    def test_non_python_append_only_and_skip_rejection(self):
        (self.repo / "tests" / "unit" / "order.spec.ts").write_text(
            "test('old', () => { expect(1).toBe(1); });\n"
            "test('new', () => { expect(2).toBe(2); });\n",
            encoding="utf-8",
        )
        head = self._commit("append ts")
        ok, _ = th.is_append_only_change(self.repo, self.base, head, "tests/unit/order.spec.ts")
        self.assertTrue(ok)

        (self.repo / "tests" / "unit" / "order.spec.ts").write_text(
            "test('old', () => { expect(1).toBe(1); });\n"
            "test.skip('bad', () => {});\n",
            encoding="utf-8",
        )
        head2 = self._commit("add skip")
        ok2, reason2 = th.is_append_only_change(self.repo, self.base, head2, "tests/unit/order.spec.ts")
        self.assertFalse(ok2)
        self.assertIn("skip", reason2)

    def test_adversarial_b_undeclared_delete_fails_but_declared_retire_passes(self):
        (self.repo / "tests" / "unit" / "test_legacy.py").unlink()
        head = self._commit("delete legacy test")
        files = th._diff_entries(self.repo, self.base, head)

        # Without spec declaration -> hard FAIL
        res_fail = th.classify_test_changes(self.repo, self.base, head, files, make_policy(), spec_entries=[])
        self.assertTrue(any(i["level"] == "FAIL" and "denied" in i["msg"] for i in res_fail["items"]))
        self.assertEqual(res_fail["metrics"]["deleted_unauthorized"], 1)

        # With frozen spec §3.1 [删除] -> PASS ticket gate & record disposition
        spec_entries = [{"path": "tests/unit/test_legacy.py", "action": "删除", "note": "随旧能力退役删除"}]
        res_ok = th.classify_test_changes(self.repo, self.base, head, files, make_policy(), spec_entries=spec_entries)
        self.assertFalse(any(i["level"] == "FAIL" for i in res_ok["items"]))
        self.assertEqual(res_ok["metrics"]["deleted_declared"], 1)
        self.assertEqual(res_ok["disposition"][0]["category"], "declared-retire")

    def test_forbid_added_globs_name_patterns_and_budget_warn(self):
        (self.repo / "tests" / "root_leak_smoke.py").write_text("assert True\n", encoding="utf-8")
        (self.repo / "tests" / "unit" / "test_issue042_retirement.py").write_text("assert True\n", encoding="utf-8")
        head = self._commit("add bad tests")
        files = th._diff_entries(self.repo, self.base, head)
        policy = make_policy(**{"forbid-added-globs": ["tests/*.py"], "max-new-test-files-per-ticket": 1})
        res = th.classify_test_changes(self.repo, self.base, head, files, policy)
        fails = [i["msg"] for i in res["items"] if i["level"] == "FAIL"]
        warns = [i["msg"] for i in res["items"] if i["level"] == "WARN"]
        self.assertTrue(any("forbidden added glob" in m for m in fails), fails)
        self.assertTrue(any("forbidden ticket/stage/tombstone" in m for m in fails), fails)
        self.assertTrue(any("new persistent test files 2 > max 1" in m for m in warns), warns)

    def test_adversarial_c_transient_plan_closure(self):
        entries = st.parse_tree(
            "---\nspec-tree-version: 1\n---\n### 3.1 模块拆解\n```text\n"
            "<repo>/\n"
            "  tests/transient/c1/slice_a.py [临时] 临时切片 A\n"
            "  tests/unit/test_order.py [修改] 归并切片\n"
            "```\n"
        )
        # Missing downstream cleanup ticket -> ERROR
        bad = th.check_plan_tests(
            entries,
            {"issue-001": ["tests/transient/c1/slice_a.py"], "issue-002": ["tests/unit/test_order.py"]},
            {"issue-001": [], "issue-002": ["issue-001"]},
            make_policy(),
        )
        self.assertTrue(any("downstream consolidation" in e for e in bad["errors"]), bad["errors"])

        # With downstream consolidator covering [临时] -> OK
        good = th.check_plan_tests(
            entries,
            {
                "issue-001": ["tests/transient/c1/slice_a.py"],
                "issue-002": ["tests/transient/c1/slice_a.py", "tests/unit/test_order.py"],
            },
            {"issue-001": [], "issue-002": ["issue-001"]},
            make_policy(),
        )
        self.assertEqual(good["errors"], [])
        self.assertEqual(good["summary"]["transient"], ["tests/transient/c1/slice_a.py"])
        self.assertEqual(good["summary"]["net_delta"], 0)

    def test_adversarial_d_candidate_hygiene_blocks_leaked_transient_and_unremoved_retire(self):
        (self.repo / "tests" / "transient" / "c1").mkdir(parents=True)
        (self.repo / "tests" / "transient" / "c1" / "slice_a.py").write_text("assert True\n", encoding="utf-8")
        head = self._commit("leak transient")
        spec_entries = [
            {"path": "tests/transient/c1/slice_a.py", "action": "临时", "note": "切片"},
            {"path": "tests/unit/test_legacy.py", "action": "删除", "note": "退役"},
        ]
        res = th.check_candidate_hygiene(self.repo, self.base, head, spec_entries, make_policy())
        fails = [i["msg"] for i in res["items"] if i["level"] == "FAIL"]
        self.assertTrue(any("uncleaned [临时]" in m for m in fails), fails)
        self.assertTrue(any("declared [删除]" in m for m in fails), fails)

        # Clean up both -> PASS
        (self.repo / "tests" / "transient" / "c1" / "slice_a.py").unlink()
        (self.repo / "tests" / "unit" / "test_legacy.py").unlink()
        head2 = self._commit("clean transient and retire")
        res2 = th.check_candidate_hygiene(self.repo, self.base, head2, spec_entries, make_policy())
        self.assertFalse(any(i["level"] == "FAIL" for i in res2["items"]), res2["items"])
        self.assertEqual(res2["test_delta"]["net_files"], -1)

    def test_adversarial_e_quarantine_clock_tamper_reinsert_overdue_dangling_and_closed_issue(self):
        qpath = self.repo / "tests" / "test_quarantine.yaml"
        qpath.write_text(
            "generated: 2026-11-01\n"
            "failures:\n"
            "  - name: tests/unit/test_order.py\n"
            "    returncode: 1\n"
            "    signature: AssertionError: old\n"
            "    owner: alice\n"
            "    destination: dev/features/m/f/issues/issue-001.md\n"
            "    registered-at: 2026-11-01\n"
            "    note: initial\n",
            encoding="utf-8",
        )
        issue_file = self.repo / "dev" / "features" / "m" / "f" / "issues" / "issue-001.md"
        issue_file.parent.mkdir(parents=True)
        issue_file.write_text("---\nissue-id: issue-001\nstatus: done\n---\n# Done\n", encoding="utf-8")
        base_q = self._commit("add quarantine")
        today = _dt.date(2026, 12, 10)

        # 1. File check: overdue + closed destination ticket
        file_items = th.check_quarantine_file(self.repo, base_q, "tests/test_quarantine.yaml", 14, today=today)
        msgs = [i["msg"] for i in file_items if i["level"] == "FAIL"]
        self.assertTrue(any("overdue" in m for m in msgs), msgs)
        self.assertTrue(any("already done" in m for m in msgs), msgs)

        # 2. Tamper registered-at forward -> FAIL
        qpath.write_text(qpath.read_text(encoding="utf-8").replace("2026-11-01", "2026-12-09"), encoding="utf-8")
        tamper_head = self._commit("tamper clock")
        diff_items = th.check_quarantine_diff(self.repo, base_q, tamper_head, "tests/test_quarantine.yaml", 14, today=today)
        self.assertTrue(any("clock tamper" in i["msg"] for i in diff_items if i["level"] == "FAIL"), diff_items)

        # 3. Delete-and-reinsert under new name with same signature + dangling test path -> FAIL
        qpath.write_text(
            "generated: 2026-12-10\n"
            "failures:\n"
            "  - name: tests/unit/nonexistent_test.py\n"
            "    returncode: 1\n"
            "    signature: AssertionError: old\n"
            "    owner: alice\n"
            "    destination: issue-009\n"
            "    registered-at: 2026-12-10\n"
            "    note: reinserted\n",
            encoding="utf-8",
        )
        reinsert_head = self._commit("reinsert overdue")
        reinsert_items = th.check_quarantine_diff(self.repo, base_q, reinsert_head, "tests/test_quarantine.yaml", 14, today=today)
        self.assertTrue(any("reset evasion" in i["msg"] for i in reinsert_items if i["level"] == "FAIL"), reinsert_items)
        dangling_items = th.check_quarantine_file(self.repo, reinsert_head, "tests/test_quarantine.yaml", 14, today=today)
        self.assertTrue(any("non-existent test file" in i["msg"] for i in dangling_items if i["level"] == "FAIL"), dangling_items)

    def test_python_ast_detects_silent_zero_collection_and_cli_check(self):
        silent_code = (
            "import unittest\n"
            "class SilentTest(unittest.TestCase):\n"
            "    def test_x(self):\n"
            "        self.assertEqual(1, 1)\n"
        )
        findings = th.check_python_test_ast("tests/unit/silent_smoke.py", silent_code)
        self.assertTrue(any(f["level"] == "FAIL" and "zero-collection" in f["msg"] for f in findings), findings)

        (self.repo / "tests" / "unit" / "silent_smoke.py").write_text(silent_code, encoding="utf-8")
        self._commit("add silent smoke")
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPTS / "test_hygiene.py"),
             "check", "--repo", str(self.repo), "--base", self.base, "--python-ast", "--json"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        self.assertTrue(any("zero-collection" in i["msg"] for i in payload["items"]))

    def test_parse_quarantine_supports_multiline_block_scalars(self):
        yaml_text = (
            "---\n"
            "generated: 2026-12-01\n"
            "refresh:\n"
            "  date: 2026-12-01\n"
            "  note: |-\n"
            "    第一行说明: 含冒号与 # 井号\n"
            "    第二行说明 \"引号\"\n"
            "refresh-history:\n"
            "  - date: 2026-11-20\n"
            "    note: |-\n"
            "      历史记录第一行\n"
            "      历史记录第二行\n"
            "  - note: >-\n"
            "      折叠第一行\n"
            "      折叠第二行\n"
            "    date: 2026-11-15\n"
            "failures:\n"
            "  - name: tests/unit/test_demo.py\n"
            "    returncode: 1\n"
            "    signature: AssertionError\n"
            "    owner: alice\n"
            "    registered-at: 2026-12-09\n"
            "    note: |\n"
            "      条目多行备注\n"
            "      第二行\n"
        )
        entries = th.parse_quarantine_entries(yaml_text)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["name"], "tests/unit/test_demo.py")
        self.assertEqual(entries[0]["registered-at"], "2026-12-09")
        self.assertEqual(entries[0]["note"], "条目多行备注\n第二行\n")


if __name__ == "__main__":
    unittest.main()
