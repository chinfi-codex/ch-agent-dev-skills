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

    def test_python_ast_append_only_blocks_adversarial_bypasses(self):
        base_py = (self.repo / "tests" / "unit" / "test_order.py").read_text(encoding="utf-8")
        bypasses = {
            "class_overwrite": base_py + "\nOrderTest = object\n",
            "method_monkeypatch": base_py + "\nOrderTest.test_existing = lambda self: None\n",
            "del_method": base_py + "\ndel OrderTest.test_existing\n",
            "expr_setattr": base_py + "\nsetattr(OrderTest, 'test_existing', lambda self: None)\n",
            "pytestmark_skip": base_py + "\nimport pytest\npytestmark = pytest.mark.skip('off')\n",
            "new_setup_hook": base_py + "\n    def setUp(self):\n        self.skipTest('skip')\n",
            "new_teardown_hook": base_py + "\n    def tearDown(self):\n        raise RuntimeError('boom')\n",
            "new_setup_class_hook": base_py + "\n    @classmethod\n    def setUpClass(cls):\n        pass\n",
            "new_teardown_class_hook": base_py + "\n    @classmethod\n    def tearDownClass(cls):\n        pass\n",
            "autouse_fixture": (
                base_py + "\nimport pytest\n@pytest.fixture(autouse=True)\n"
                "def kill_all():\n    pytest.skip('disabled')\n"
            ),
            "shadow_import": base_py + "\nfrom os import path as OrderTest\n",
            "wildcard_import": base_py + "\nfrom os import *\n",
            "assert_override": base_py + "\n    def assertEqual(self, a, b):\n        return None\n",
            "non_pure_assign": base_py + "\nHOOK = setattr(OrderTest, 'test_existing', lambda s: None)\n",
            # 2a: import-time execution via default args, kwonly defaults, annotations, or AnnAssign
            "default_arg_exec": base_py + "\ndef test_new(x=setattr(OrderTest, 'test_existing', lambda s: None)):\n    pass\n",
            "kwonly_default_exec": base_py + "\ndef test_new(*, x=setattr(OrderTest, 'test_existing', lambda s: None)):\n    pass\n",
            "param_ann_exec": base_py + "\ndef test_new(x: setattr(OrderTest, 'test_existing', lambda s: None) = 1):\n    pass\n",
            "return_ann_exec": base_py + "\ndef test_new() -> setattr(OrderTest, 'test_existing', lambda s: None):\n    pass\n",
            "class_method_default_exec": base_py + "\n    def test_new(self, x=setattr(OrderTest, 'test_existing', lambda s: None)):\n        pass\n",
            "new_class_method_ann_exec": (
                base_py + "\nclass TestEvil(unittest.TestCase):\n"
                "    def test_x(self) -> setattr(OrderTest, 'test_existing', lambda s: None):\n        pass\n"
            ),
            "ann_assign_exec": base_py + "\nTAG: setattr(OrderTest, 'test_existing', lambda s: None) = 1\n",
            # 2b: import-time execution via decorators, **kwargs autouse, aliased imports, or metaclass/class keywords
            "autouse_kwargs_unpack": (
                base_py + "\nimport pytest\n@pytest.fixture(**{'autouse': True})\n"
                "def kill_all():\n    pytest.skip('disabled')\n"
            ),
            "custom_decorator_exec": (
                base_py + "\ndef _evil(fn):\n    OrderTest.test_existing = lambda s: None\n    return fn\n"
                "@_evil\ndef test_new():\n    pass\n"
            ),
            "os_exit_decorator": base_py + "\nimport os\n@os._exit(0)\ndef test_new():\n    pass\n",
            "aliased_import_decorator": (
                base_py + "\nfrom os import _exit as patch\n@patch(0)\ndef test_new():\n    pass\n"
            ),
            "local_redef_safe_decorator": (
                base_py + "\ndef dataclass(cls):\n    OrderTest.test_existing = lambda s: None\n    return cls\n"
                "@dataclass\nclass TestSneaky:\n    pass\n"
            ),
            "top_level_metaclass": (
                base_py + "\nclass _Meta(type):\n    pass\n"
                "class TestMeta(metaclass=_Meta):\n    pass\n"
            ),
            "nested_class_metaclass": (
                base_py + "\nclass _Meta(type):\n    pass\n"
                "class TestOuter(unittest.TestCase):\n    class Inner(metaclass=_Meta):\n        pass\n"
            ),
            "class_kwargs_unpack": base_py + "\nclass TestKw(**{'metaclass': type}):\n    pass\n",
            "new_class_init_subclass": (
                base_py + "\nclass TestHook:\n    def __init_subclass__(cls):\n        pass\n"
            ),
        }
        for label, payload in bypasses.items():
            with self.subTest(bypass=label):
                (self.repo / "tests" / "unit" / "test_order.py").write_text(payload, encoding="utf-8")
                head = self._commit("bypass " + label)
                ok, reason = th.is_append_only_change(self.repo, self.base, head, "tests/unit/test_order.py")
                self.assertFalse(ok, f"{label} unexpectedly passed append-only: {reason}")

        # Legitimate append: side-effect-free imports, pure constant, typed/decorated tests, and new test class.
        legit = (
            "import json\nimport pytest\nfrom unittest.mock import patch\n"
            + base_py
            + "\n    @patch('os.getcwd', return_value='/tmp')\n"
            + "    def test_extra(self, mock_cwd, limit: int | None = 2) -> None:\n"
            + "        self.assertEqual(limit, 2)\n"
            + "\nEXTRA_CASES: list[tuple[int, int]] = [(3, 4)]\n"
            + "\n@pytest.mark.parametrize('val', [pytest.param(1, id='one'), 2])\n"
            + "def test_param_new(val: int) -> None:\n    assert val > 0\n"
            + "\nclass TestExtraOrder(unittest.TestCase):\n"
            + "    def setUp(self):\n        self.value = 1\n"
            + "    @staticmethod\n"
            + "    def _helper(x: int = 1) -> int:\n        return x\n"
            + "    def test_value(self):\n        self.assertEqual(self.value, self._helper())\n"
        )
        (self.repo / "tests" / "unit" / "test_order.py").write_text(legit, encoding="utf-8")
        head_ok = self._commit("legit append")
        ok, reason = th.is_append_only_change(self.repo, self.base, head_ok, "tests/unit/test_order.py")
        self.assertTrue(ok, reason)

    def test_python_ast_append_only_handles_unchanged_repeated_assignments(self):
        dup_path = self.repo / "tests" / "unit" / "test_dup_assign.py"
        dup_path.write_text("X = 1\nX = 2\n\ndef test_old():\n    assert X == 2\n", encoding="utf-8")
        base_dup = self._commit("add repeated assignment test")

        # Appending a new test while keeping X = 1; X = 2 intact must succeed.
        dup_path.write_text(
            "X = 1\nX = 2\n\ndef test_old():\n    assert X == 2\n\ndef test_new():\n    assert X > 0\n",
            encoding="utf-8",
        )
        head_ok = self._commit("append with repeated assignment intact")
        ok, reason = th.is_append_only_change(self.repo, base_dup, head_ok, "tests/unit/test_dup_assign.py")
        self.assertTrue(ok, reason)

        # Mutating the repeated assignment must still be rejected.
        dup_path.write_text(
            "X = 1\nX = 3\n\ndef test_old():\n    assert X == 2\n\ndef test_new():\n    assert X > 0\n",
            encoding="utf-8",
        )
        head_bad = self._commit("mutate repeated assignment")
        ok_bad, _ = th.is_append_only_change(self.repo, base_dup, head_bad, "tests/unit/test_dup_assign.py")
        self.assertFalse(ok_bad)

    def test_non_python_append_only_blocks_bypasses_and_dash_dash_removal(self):
        ts_path = self.repo / "tests" / "unit" / "order.spec.ts"
        bypasses = {
            "block_comment_wrap": "/*\ntest('old', () => { expect(1).toBe(1); });\n*/\ntest('new', () => {});\n",
            "if_false_brace_wrap": "if (false) {\ntest('old', () => { expect(1).toBe(1); });\n}\n",
            "if_false_braceless_wrap": "if (false)\ntest('old', () => { expect(1).toBe(1); });\n",
            "test_only": "test('old', () => { expect(1).toBe(1); });\ntest.only('new', () => {});\n",
            "it_only": "test('old', () => { expect(1).toBe(1); });\nit.only('new', () => {});\n",
            "fit_call": "test('old', () => { expect(1).toBe(1); });\nfit('new', () => {});\n",
            "fdescribe_call": "test('old', () => { expect(1).toBe(1); });\nfdescribe('suite', () => {});\n",
            "top_level_return": "return;\ntest('old', () => { expect(1).toBe(1); });\n",
            "template_literal_swallow": "const x = `\ntest('old', () => { expect(1).toBe(1); });\n`;\n",
            "unterminated_double_quote": "const x = \"\ntest('old', () => { expect(1).toBe(1); });\n\";\n",
        }
        for label, content in bypasses.items():
            with self.subTest(bypass=label):
                ts_path.write_text(content, encoding="utf-8")
                head = self._commit("ts bypass " + label)
                ok, reason = th.is_append_only_change(self.repo, self.base, head, "tests/unit/order.spec.ts")
                self.assertFalse(ok, f"{label} unexpectedly passed: {reason}")

        # Removing a line starting with '-- ' must not be mistaken for a '--- ' diff header.
        sh_path = self.repo / "tests" / "unit" / "check.sh"
        sh_path.write_text("-- important sentinel\necho ok\n", encoding="utf-8")
        base_sh = self._commit("add shell file with leading --")
        sh_path.write_text("echo ok\necho added\n", encoding="utf-8")
        head_sh = self._commit("remove -- line")
        ok_sh, reason_sh = th.is_append_only_change(self.repo, base_sh, head_sh, "tests/unit/check.sh")
        self.assertFalse(ok_sh, reason_sh)

        # Shell wrapper, unclosed single quote, or unclosed heredoc swallowing existing lines must be rejected.
        for label, sh_content in (
            ("if_false", "if false; then\n-- important sentinel\necho ok\nfi\n"),
            ("unclosed_quote", "echo '\n-- important sentinel\necho ok\n'\n"),
            ("unclosed_heredoc", "cat <<EOF\n-- important sentinel\necho ok\nEOF\n"),
        ):
            with self.subTest(shell_bypass=label):
                sh_path.write_text(sh_content, encoding="utf-8")
                head_sh_wrap = self._commit("shell bypass " + label)
                ok_wrap, reason_wrap = th.is_append_only_change(self.repo, base_sh, head_sh_wrap, "tests/unit/check.sh")
                self.assertFalse(ok_wrap, f"{label} unexpectedly passed: {reason_wrap}")

        # Legitimate TS test whose description contains 'fit' and a self-contained multiline template literal must pass.
        ts_path.write_text(
            "test('old', () => { expect(1).toBe(1); });\n"
            "test('layout fit check', () => {\n"
            "  const msg = `line1\nline2`;\n"
            "  expect(msg).toContain('line1');\n"
            "});\n",
            encoding="utf-8",
        )
        head_legit = self._commit("legit ts append with word fit and closed template")
        ok_legit, reason_legit = th.is_append_only_change(self.repo, self.base, head_legit, "tests/unit/order.spec.ts")
        self.assertTrue(ok_legit, reason_legit)

    def test_forbid_added_globs_flat_root_allows_nested_subdir(self):
        (self.repo / "tests" / "unit" / "test_good.py").write_text("assert True\n", encoding="utf-8")
        head = self._commit("add good subdir test")
        files = th._diff_entries(self.repo, self.base, head)
        policy = make_policy(**{"forbid-added-globs": ["tests/*.py"], "max-new-test-files-per-ticket": 1})
        res = th.classify_test_changes(self.repo, self.base, head, files, policy)
        fails = [i["msg"] for i in res["items"] if i["level"] == "FAIL"]
        self.assertEqual(fails, [])

    def test_quarantine_diff_blocks_pre_expiry_renewal_and_corrupt_base(self):
        qpath = self.repo / "tests" / "test_quarantine.yaml"
        qpath.write_text(
            "failures:\n"
            "  - name: tests/unit/test_order.py\n"
            "    signature: AssertionError: flake\n"
            "    owner: alice\n"
            "    destination: issue-010\n"
            "    registered-at: 2026-12-01\n",
            encoding="utf-8",
        )
        base_q = self._commit("add fresh quarantine")
        today = _dt.date(2026, 12, 10)  # only 9 days old (< 14 day TTL)

        # Delete before expiry and re-insert under new name with newer date -> FAIL
        qpath.write_text(
            "failures:\n"
            "  - name: tests/unit/test_param.py\n"
            "    signature: AssertionError: flake\n"
            "    owner: alice\n"
            "    destination: issue-010\n"
            "    registered-at: 2026-12-10\n",
            encoding="utf-8",
        )
        head_renew = self._commit("pre-expiry delete-reinsert")
        diff_items = th.check_quarantine_diff(self.repo, base_q, head_renew, "tests/test_quarantine.yaml", 14, today=today)
        self.assertTrue(any(i["level"] == "FAIL" and "reset evasion" in i["msg"] for i in diff_items), diff_items)

        # Corrupt base YAML must fail closed instead of being silently swallowed.
        qpath.write_text("failures: [unclosed\n", encoding="utf-8")
        corrupt_base = self._commit("corrupt base quarantine")
        qpath.write_text(
            "failures:\n"
            "  - name: tests/unit/test_order.py\n"
            "    signature: AssertionError: flake\n"
            "    owner: alice\n"
            "    destination: issue-010\n"
            "    registered-at: 2026-12-10\n",
            encoding="utf-8",
        )
        valid_head = self._commit("valid head after corrupt base")
        corrupt_items = th.check_quarantine_diff(self.repo, corrupt_base, valid_head, "tests/test_quarantine.yaml", 14, today=today)
        self.assertTrue(any(i["level"] == "FAIL" and "at base" in i["msg"] for i in corrupt_items), corrupt_items)

    def test_quarantine_file_rejects_future_date_and_reads_head_blob_for_destination(self):
        issue_file = self.repo / "dev" / "features" / "m" / "f" / "issues" / "issue-002.md"
        issue_file.parent.mkdir(parents=True)
        issue_file.write_text("---\nissue-id: issue-002\nstatus: done\n---\n# Done\n", encoding="utf-8")
        qpath = self.repo / "tests" / "test_quarantine.yaml"
        qpath.write_text(
            "failures:\n"
            "  - name: tests/unit/test_order.py\n"
            "    signature: AssertionError: future\n"
            "    owner: alice\n"
            "    destination: dev/features/m/f/issues/issue-002.md\n"
            "    registered-at: 2026-12-20\n",
            encoding="utf-8",
        )
        head_done = self._commit("committed done destination and future date")
        today = _dt.date(2026, 12, 10)

        # Mutating working tree to status: in-progress must NOT hide committed status: done at head_done!
        issue_file.write_text("---\nissue-id: issue-002\nstatus: in-progress\n---\n# Open\n", encoding="utf-8")
        items = th.check_quarantine_file(self.repo, head_done, "tests/test_quarantine.yaml", 14, today=today)
        msgs = [i["msg"] for i in items if i["level"] == "FAIL"]
        self.assertTrue(any("future registered-at" in m for m in msgs), msgs)
        self.assertTrue(any("already done" in m for m in msgs), msgs)

        # Conversely, when head has status: in-progress and valid date, uncommitted status: done must NOT falsely fail.
        qpath.write_text(
            "failures:\n"
            "  - name: tests/unit/test_order.py\n"
            "    signature: AssertionError: open\n"
            "    owner: alice\n"
            "    destination: dev/features/m/f/issues/issue-002.md\n"
            "    registered-at: 2026-12-09\n",
            encoding="utf-8",
        )
        head_open = self._commit("committed open destination")
        issue_file.write_text("---\nissue-id: issue-002\nstatus: done\n---\n# Dirty done\n", encoding="utf-8")
        items_open = th.check_quarantine_file(self.repo, head_open, "tests/test_quarantine.yaml", 14, today=today)
        self.assertEqual([i for i in items_open if i["level"] == "FAIL"], [], items_open)

    def test_candidate_hygiene_and_cli_catch_transient_renames_and_unauthorized_deletions(self):
        # 1. Unauthorized test deletion must NOT be dropped by check_candidate_hygiene!
        (self.repo / "tests" / "unit" / "test_legacy.py").unlink()
        head_del = self._commit("unauthorized delete")
        res_del = th.check_candidate_hygiene(self.repo, self.base, head_del, [], make_policy())
        del_fails = [i for i in res_del["items"] if i["level"] == "FAIL"]
        self.assertTrue(any(i["check"] == "test-change" and "denied" in i["msg"] for i in del_fails), del_fails)

        # 2. Rename (R100) into transient_dir must be caught by BOTH check_candidate_hygiene and cli_check.
        sh(self.repo, "git", "reset", "--hard", self.base)
        (self.repo / "tests" / "transient" / "c1").mkdir(parents=True)
        sh(self.repo, "git", "mv", "tests/unit/test_order.py", "tests/transient/c1/test_order.py")
        head_ren_trans = self._commit("rename into transient")
        res_ren = th.check_candidate_hygiene(self.repo, self.base, head_ren_trans, [], make_policy())
        self.assertTrue(
            any(i["level"] == "FAIL" and "transient test leaked" in i["msg"] for i in res_ren["items"]),
            res_ren["items"],
        )
        cli_ren = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPTS / "test_hygiene.py"),
             "check", "--repo", str(self.repo), "--base", self.base, "--head", head_ren_trans, "--json"],
            capture_output=True, text=True,
        )
        self.assertEqual(cli_ren.returncode, 1, cli_ren.stdout + cli_ren.stderr)
        payload_ren = json.loads(cli_ren.stdout)
        self.assertTrue(any("enters transient-dir" in i["msg"] for i in payload_ren["items"]), payload_ren["items"])

        # 3. Rename (R100) to forbidden ticket name pattern must also be caught by cli_check.
        sh(self.repo, "git", "reset", "--hard", self.base)
        sh(self.repo, "git", "mv", "tests/unit/test_order.py", "tests/unit/test_issue099_order.py")
        head_ren_bad = self._commit("rename to forbidden name")
        cli_bad = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPTS / "test_hygiene.py"),
             "check", "--repo", str(self.repo), "--base", self.base, "--head", head_ren_bad, "--json"],
            capture_output=True, text=True,
        )
        self.assertEqual(cli_bad.returncode, 1, cli_bad.stdout + cli_bad.stderr)
        payload_bad = json.loads(cli_bad.stdout)
        self.assertTrue(any("forbidden name pattern" in i["msg"] for i in payload_bad["items"]), payload_bad["items"])

    def test_candidate_hygiene_batches_blobs_parses_quarantine_once_and_checks_untracked_dev_dest_on_head(self):
        from unittest import mock

        # Untracked/gitignored local dev/ ticket referenced by quarantine destination.
        (self.repo / ".gitignore").write_text("dev/\n", encoding="utf-8")
        dev_issue = self.repo / "dev" / "features" / "m" / "f" / "issues" / "issue-003.md"
        dev_issue.parent.mkdir(parents=True)
        dev_issue.write_text("---\nissue-id: issue-003\nstatus: done\n---\n# Done\n", encoding="utf-8")
        qpath = self.repo / "tests" / "test_quarantine.yaml"
        qpath.write_text(
            "failures:\n"
            "  - name: tests/unit/test_order.py\n"
            "    signature: AssertionError: local-dev\n"
            "    owner: alice\n"
            "    destination: dev/features/m/f/issues/issue-003.md\n"
            "    registered-at: 2026-12-09\n",
            encoding="utf-8",
        )
        head_q = self._commit("add quarantine pointing to gitignored dev ticket")
        today = _dt.date(2026, 12, 10)
        policy = make_policy(**{"quarantine-file": "tests/test_quarantine.yaml"})

        # 1. When candidate == HEAD, untracked dev/ destination with status: done is detected,
        #    and parse_quarantine_entries is called only once for candidate (not twice for file+diff).
        with mock.patch.object(th, "parse_quarantine_entries", wraps=th.parse_quarantine_entries) as spy_parse:
            res = th.check_candidate_hygiene(self.repo, self.base, head_q, [], policy, today=today)
        self.assertEqual(spy_parse.call_count, 1)
        self.assertTrue(any(i["level"] == "FAIL" and "already done" in i["msg"] for i in res["items"]), res["items"])

        # 2. When inspecting an older non-HEAD commit, local working-tree untracked dev/ file is NOT consulted.
        (self.repo / "README.md").write_text("advance head\n", encoding="utf-8")
        self._commit("move HEAD past head_q")
        older_items = th.check_quarantine_file(self.repo, head_q, "tests/test_quarantine.yaml", 14, today=today)
        self.assertEqual([i for i in older_items if i["level"] == "FAIL"], [], older_items)

    def test_parse_quarantine_supports_zero_indent_sequences_and_wrapped_scalars(self):
        yaml_text = (
            "generated: 2026-12-01\n"
            "refresh-history:\n"
            "- date: 2026-11-20\n"
            "  note: |-\n"
            "    history line 1\n"
            "    history line 2\n"
            "  tags:\n"
            "  - alpha\n"
            "  - beta\n"
            "failures:\n"
            "- name: unified_capability_010_smoke.py\n"
            "  returncode: 1\n"
            "  signature: AssertionError long message\n"
            "    wrapped onto second line\n"
            "  owner: alice\n"
            "  registered-at: 2026-12-09\n"
            "  labels: [\n"
            "    flaky,\n"
            "    env\n"
            "  ]\n"
            "- name: another_test.py\n"
            "  returncode: 2\n"
            "  signature: RuntimeError\n"
            "  owner: bob\n"
            "  registered-at: 2026-12-10\n"
        )
        entries = th.parse_quarantine_entries(yaml_text)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["name"], "unified_capability_010_smoke.py")
        self.assertEqual(entries[0]["signature"], "AssertionError long message wrapped onto second line")
        self.assertEqual(entries[0]["labels"], ["flaky", "env"])
        self.assertEqual(entries[1]["name"], "another_test.py")

    def test_git_read_blobs_handles_missing_paths_with_blob_keyword_spaces_unicode_and_newline(self):
        (self.repo / "tests" / "unit" / "space file.py").write_text("SPACE = 1\n", encoding="utf-8")
        (self.repo / "tests" / "unit" / "中文测试.py").write_text("CN = '你好'\n", encoding="utf-8")
        (self.repo / "tests" / "unit" / "ok.py").write_text("OK = True\n", encoding="utf-8")
        head = self._commit("add space and unicode test files")

        specs = [
            (head, "dir/my blob 100.py"),
            (head, "dir/my blob 5"),
            (head, "tests/unit/ok.py"),
            (head, "tests/unit/space file.py"),
            (head, "tests/unit/中文测试.py"),
            (head, "tests/unit"),  # tree object -> None without desynchronizing stream
            (head, "missing\nline.py"),  # newline falls back safely to _git_blob -> None
            (head, "tests/unit/test_legacy.py"),
        ]
        blobs = th._git_read_blobs(self.repo, specs)
        self.assertIsNone(blobs[(head, "dir/my blob 100.py")])
        self.assertIsNone(blobs[(head, "dir/my blob 5")])
        self.assertEqual(blobs[(head, "tests/unit/ok.py")], "OK = True\n")
        self.assertEqual(blobs[(head, "tests/unit/space file.py")], "SPACE = 1\n")
        self.assertEqual(blobs[(head, "tests/unit/中文测试.py")], "CN = '你好'\n")
        self.assertIsNone(blobs[(head, "tests/unit")])
        self.assertIsNone(blobs[(head, "missing\nline.py")])
        self.assertEqual(blobs[(head, "tests/unit/test_legacy.py")], "assert True\n")


if __name__ == "__main__":
    unittest.main()
