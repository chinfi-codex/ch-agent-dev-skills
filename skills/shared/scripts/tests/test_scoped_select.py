#!/usr/bin/env python3
"""scoped_select.py 契约测试：合成小仓验证 import 反向闭包（含函数内惰性 import）、脚本引用、
dir-map 数据映射、忽略清单、enumerable 判定、deferred 语义、git diff 取变更与 --run 执行。

运行：python3 -m unittest discover -s skills/shared/scripts/tests -p "test_scoped_select.py" -v
"""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "scoped_select.py"
sys.path.insert(0, str(SCRIPT.parent))
import scoped_select

FILES = {
    'skills/s1/scripts/core.py': 'def f():\n    return 1\n',
    # 惰性 import：只在函数体内出现
    'skills/s1/scripts/lazy.py': 'def g():\n    import core\n    return core.f()\n',
    'skills/s1/scripts/cli.py': 'from lazy import g\n',
    'skills/s1/scripts/standalone.py': 'print("hi")\n',
    'skills/s1/scripts/pkg/__init__.py': '',
    'skills/s1/scripts/pkg/inner.py': 'from . import sibling\n',
    'skills/s1/scripts/pkg/sibling.py': 'X = 1\n',
    # 字面量 import_module 当作静态边
    'tools/helper.py': 'import importlib\nimportlib.import_module("core")\n',
    'tools/tests/a_smoke.py': ('import sys\nsys.path.insert(0, "skills/s1/scripts")\n'
                               'import cli\n'),
    'tools/tests/b_smoke.py': 'def t():\n    import helper\n',
    'tools/tests/c_smoke.py': ('import subprocess\n'
                               'subprocess.run(["python3", "skills/s1/scripts/standalone.py"])\n'),
    'tools/tests/d_smoke.py': 'print("unrelated")\n',
    'tools/tests/e_smoke.sh': 'cat method/x/rules.yaml\n',
    'tools/tests/f_smoke.py': 'DIR = "special_dir"\n',
    'tools/tests/g_smoke.py': 'import pkg.inner\n',
    'method/x/rules.yaml': 'a: 1\n',
    'method/special_dir/foo.json': '{}\n',
}


def build(root, files=FILES):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


class SyntheticRepo(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.addCleanup(self._td.cleanup)
        build(self.root)

    def pick(self, *changed):
        return scoped_select.select(self.root, list(changed))

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scoped_select.main(['--repo', str(self.root), *argv])
        return code, json.loads(out.getvalue())

    def test_reverse_closure_includes_lazy_imports(self):
        result = self.pick('skills/s1/scripts/core.py')
        # core ← lazy(函数内 import) ← cli ← a_smoke；core ← helper(import_module 字面量) ← b_smoke(函数内)
        self.assertEqual(result['selected'], ['a_smoke.py', 'b_smoke.py'])
        self.assertTrue(result['enumerable'])
        self.assertEqual(result['total'], 7)
        self.assertEqual(result['ratio'], round(2 / 7, 4))
        self.assertEqual(result['text_match'], {})

    def test_leaf_change_only_selects_its_dependents(self):
        self.assertEqual(self.pick('skills/s1/scripts/cli.py')['selected'], ['a_smoke.py'])
        self.assertEqual(self.pick('tools/helper.py')['selected'], ['b_smoke.py'])

    def test_script_path_literal_is_an_edge(self):
        self.assertEqual(self.pick('skills/s1/scripts/standalone.py')['selected'], ['c_smoke.py'])

    def test_package_relative_import(self):
        self.assertEqual(self.pick('skills/s1/scripts/pkg/sibling.py')['selected'], ['g_smoke.py'])

    def test_changed_test_is_selected_directly(self):
        result = self.pick('tools/tests/d_smoke.py')
        self.assertEqual(result['selected'], ['d_smoke.py'])
        self.assertEqual(result['direct'], ['d_smoke.py'])

    def test_helper_tests_excluded_via_categories(self):
        # 块形态分类清单：gate: helper 的 tests 不进测试清单与选择集
        build(self.root, {'tools/test_categories.yaml':
                          'schema: v1\ncategories:\n  helper:\n    gate: helper\n    tests:\n'
                          '      - b_smoke.py\n  env-x:\n    gate: env\n    tests:\n      - a_smoke.py\n'})
        result = self.pick('tools/helper.py')
        self.assertEqual(result['selected'], [])
        self.assertEqual(result['total'], 6)  # b_smoke.py 被排除
        # 内联形态：{gate: helper, tests: [...]}
        build(self.root, {'tools/test_categories.yaml':
                          'categories:\n  helper: {gate: helper, tests: [a_smoke.py]}\n'})
        self.assertEqual(self.pick('skills/s1/scripts/cli.py')['selected'], [])
        # 无分类清单时不排除
        (self.root / 'tools/test_categories.yaml').unlink()
        self.assertEqual(self.pick('tools/helper.py')['selected'], ['b_smoke.py'])

    def test_dir_map_covers_data_files(self):
        # dir-map 命中的数据文件：入选且视为可证明覆盖（不再触发 uncertain/defer）
        build(self.root, {'dev/scoped-map.yaml':
                          '- glob: "method/x/**"\n  tests:\n    - e_smoke.sh\n'})
        result = self.pick('method/x/rules.yaml')
        self.assertEqual(result['selected'], ['e_smoke.sh'])
        self.assertTrue(result['enumerable'])
        self.assertEqual(result['counts']['dir_map'], 1)
        self.assertEqual(result['text_match'], {})
        self.assertEqual(result['dir_map'], {'e_smoke.sh': ['method/x/rules.yaml']})

    def test_unmapped_data_uses_text_match_but_not_proven(self):
        result = self.pick('method/special_dir/foo.json')
        self.assertEqual(result['selected'], ['f_smoke.py'])
        self.assertFalse(result['enumerable'])
        self.assertTrue(any('foo.json' in r for r in result['reasons']))

    def test_meta_and_docs_are_ignored(self):
        # 仓库元信息 / dev / docs：无行为消费者，不需要覆盖证明（也不产生 uncertain）
        result = self.pick('.gitignore')
        self.assertEqual(result['selected'], [])
        self.assertTrue(result['enumerable'])
        self.assertEqual(result['reasons'], ['没有任何测试命中变更文件'])
        self.assertTrue(self.pick('docs/readme.md')['enumerable'])
        self.assertTrue(self.pick('dev/impl-log.md')['enumerable'])

    def test_unmatched_change_reports_reason(self):
        result = self.pick('unmatched/data.yaml')
        self.assertEqual(result['selected'], [])
        self.assertTrue(result['reasons'])
        self.assertFalse(result['enumerable'])

    def test_dynamic_loading_makes_selection_non_enumerable(self):
        build(self.root, {'skills/s1/scripts/orphan.py': 'X = 1\n'})
        self.assertFalse(self.pick('skills/s1/scripts/orphan.py')['enumerable'])
        build(self.root, {'tools/loader.py': 'import importlib\n'
                                             'def load(name):\n    return importlib.import_module(name)\n'})
        result = self.pick('skills/s1/scripts/orphan.py')
        self.assertFalse(result['enumerable'])
        self.assertIn('tools/loader.py', result['dynamic_sites'])
        self.assertTrue(any('orphan.py' in r for r in result['reasons']))
        self.assertTrue(self.pick('skills/s1/scripts/core.py')['enumerable'])

    def test_deleted_code_and_parse_error_require_ci_full(self):
        (self.root / 'skills/s1/scripts/core.py').unlink()
        deleted = self.pick('skills/s1/scripts/core.py')
        self.assertFalse(deleted['enumerable'])
        self.assertTrue(any('已删除代码' in reason for reason in deleted['reasons']))
        build(self.root, {'skills/s1/scripts/core.py': 'def broken(:\n'})
        parsed = self.pick('skills/s1/scripts/core.py')
        self.assertFalse(parsed['enumerable'])
        self.assertTrue(any('解析失败' in reason for reason in parsed['reasons']))

    def test_run_non_enumerable_defers_to_ci(self):
        # 可执行测试：运行时写 marker，验证 deferred 什么都没跑，本机没有全量兜底出口
        build(self.root, {'tools/tests/m1.py': 'open("m1.ran", "w").write("1")\n',
                          'tools/tests/m2.py': 'open("m2.ran", "w").write("1")\n'})
        code, report = self.run_cli('--run', '--changed', 'unmatched.md')
        self.assertEqual(code, 0)
        self.assertEqual(report['deferred'], 'closure-incomplete')
        self.assertEqual(report['execution_scope'], 'ci-full-required')
        self.assertEqual(report['ran'], [])
        self.assertFalse((self.root / 'tools/tests/m1.ran').exists())
        self.assertFalse((self.root / 'tools/tests/m2.ran').exists())

    def test_run_selected_executes_and_reports_broken(self):
        build(self.root, {'tools/tests/ok1.py': 'print("ok")\n',
                          'tools/tests/bad1.py': 'raise SystemExit(3)\n'})
        code, report = self.run_cli('--run', '--changed', 'tools/tests/ok1.py',
                                    '--changed', 'tools/tests/bad1.py')
        self.assertEqual(code, 1)
        self.assertEqual(report['execution_scope'], 'selected')
        self.assertEqual(report['broken'], ['bad1.py'])
        self.assertEqual(sorted(r['name'] for r in report['ran']), ['bad1.py', 'ok1.py'])

    def test_direct_tests_run_before_indirect_closure(self):
        order = 'from pathlib import Path\n'
        build(self.root, {
            'tools/tests/a_smoke.py': (order + 'Path("order.log").open("a").write("indirect\\n")\n'
                                       'if False:\n    import cli\n'),
            'tools/tests/z_direct.py': order + 'Path("order.log").open("a").write("direct\\n")\n',
        })
        code, report = self.run_cli('--run', '--jobs', '1', '--changed', 'skills/s1/scripts/core.py',
                                    '--changed', 'tools/tests/z_direct.py')
        self.assertEqual(code, 0, report)
        self.assertEqual(report['direct'], ['z_direct.py'])
        self.assertEqual((self.root / 'tools/tests/order.log').read_text(), 'direct\nindirect\n')

    def test_budget_stops_launching_and_preserves_partition(self):
        clock = mock.Mock(side_effect=[0, 20, 20])
        completed = subprocess.CompletedProcess(['x'], 0)
        with mock.patch.object(scoped_select.subprocess, 'run', return_value=completed) as run:
            ran, deferred, elapsed = scoped_select.run_tests_with_budget(
                self.root, 'tools/tests', ['a.py', 'b.py', 'c.py'], 1, 5, 10, clock=clock)
        self.assertEqual([r['name'] for r in ran], ['a.py'])
        self.assertEqual(deferred, ['b.py', 'c.py'])
        self.assertEqual(elapsed, 20)
        self.assertEqual(run.call_count, 1)

    def test_budget_partial_writes_machine_report(self):
        build(self.root, {'tools/tests/z_direct.py': 'print("direct")\n'})
        indirect_ran = [{'name': 'a_smoke.py', 'exit': 0}]
        with mock.patch.object(scoped_select, 'run_tests_with_budget',
                               return_value=(indirect_ran, ['b_smoke.py'], 12.0)):
            code, report = self.run_cli('--run', '--budget-seconds', '1200',
                                        '--report', 'artifacts/scoped.json',
                                        '--changed', 'skills/s1/scripts/core.py',
                                        '--changed', 'tools/tests/z_direct.py')
        self.assertEqual(code, 0, report)
        self.assertEqual(report['schema'], 'scoped-selection/v1')
        self.assertEqual(report['deferred'], 'budget-partial')
        self.assertEqual(report['execution_scope'], 'selected-partial')
        self.assertEqual(report['stop_reason'], 'time-budget')
        self.assertEqual(report['deferred_tests'], ['b_smoke.py'])
        self.assertEqual({r['name'] for r in report['ran']} | set(report['deferred_tests']),
                         set(report['selected']))
        saved = json.loads((self.root / 'artifacts/scoped.json').read_text())
        self.assertEqual(saved, report)

    def test_broken_run_cannot_become_budget_partial(self):
        build(self.root, {'tools/tests/z_direct.py': 'raise SystemExit(3)\n'})
        with mock.patch.object(scoped_select, 'run_tests_with_budget',
                               return_value=([], ['a_smoke.py', 'b_smoke.py'], 12.0)):
            code, report = self.run_cli('--run', '--budget-seconds', '1200',
                                        '--changed', 'skills/s1/scripts/core.py',
                                        '--changed', 'tools/tests/z_direct.py')
        self.assertEqual(code, 1)
        self.assertEqual(report['broken'], ['z_direct.py'])
        self.assertEqual(report['deferred_tests'], ['a_smoke.py', 'b_smoke.py'])
        self.assertNotIn('deferred', report)

    def test_git_diff_input(self):
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}

        def git(*args):
            subprocess.run(['git', *args], cwd=self.root, env=env, check=True,
                           capture_output=True)
        git('init', '-q')
        git('add', '-A')
        git('commit', '-q', '-m', 'base')
        (self.root / 'skills/s1/scripts/cli.py').write_text('from lazy import g\n# edit\n')
        git('commit', '-q', '-am', 'edit')
        code, result = self.run_cli('--base', 'HEAD~1')
        self.assertEqual(code, 0)
        self.assertEqual(result['changed'], ['skills/s1/scripts/cli.py'])
        self.assertEqual(result['selected'], ['a_smoke.py'])

        # 暂存区与工作树可以不一致，两边都要计入
        (self.root / 'tools/helper.py').write_text('import importlib\n# staged\n')
        git('add', 'tools/helper.py')
        (self.root / 'tools/helper.py').write_text(FILES['tools/helper.py'])
        (self.root / 'skills/s1/scripts/lazy.py').write_text('def g():\n    import core\n    return 2\n')
        (self.root / 'tools/tests/new name\nsmoke.py').write_text('pass\n')
        (self.root / 'skills/s1/scripts/pkg/inner.py').rename(
            self.root / 'skills/s1/scripts/pkg/renamed.py')
        changed = scoped_select.changed_files(self.root, 'HEAD~1')
        self.assertEqual(changed, sorted([
            'skills/s1/scripts/cli.py', 'skills/s1/scripts/lazy.py',
            'skills/s1/scripts/pkg/inner.py', 'skills/s1/scripts/pkg/renamed.py',
            'tools/helper.py', 'tools/tests/new name\nsmoke.py']))

    def test_dir_map_real_glob_no_prefix_leak(self):
        build(self.root, {
            'dev/scoped-map.yaml': (
                '- glob: "skills/*/SKILL.md"\n  tests:\n    - a_smoke.py\n'
                '- glob: "method/x"\n  tests:\n    - e_smoke.sh\n'
                '- glob: "config/**/*.json"\n  tests:\n    - d_smoke.py\n'
            ),
            'skills/prd/SKILL.md': '# prd\n',
            'skills/prd/nested/SKILL.md': '# nested\n',
            'method/x2/rules.yaml': 'k: 1\n',
            'config/a/b/c.json': '{}\n',
        })
        # Single-segment * matches one directory level only.
        hit = self.pick('skills/prd/SKILL.md')
        self.assertTrue(hit['enumerable'])
        self.assertEqual(hit['selected'], ['a_smoke.py'])
        deep = self.pick('skills/prd/nested/SKILL.md')
        self.assertFalse(deep['enumerable'])
        self.assertEqual(deep['dir_map'], {})
        # Exact path "method/x" must NOT prefix-match "method/x2/rules.yaml".
        leak = self.pick('method/x2/rules.yaml')
        self.assertFalse(leak['enumerable'])
        self.assertEqual(leak['dir_map'], {})
        # Middle ** glob matches arbitrarily nested json.
        nested_cfg = self.pick('config/a/b/c.json')
        self.assertTrue(nested_cfg['enumerable'])
        self.assertEqual(nested_cfg['selected'], ['d_smoke.py'])

    def test_dir_map_missing_or_helper_only_fails_closed_and_normalizes_prefix(self):
        # Missing test listed in dir-map must mark enumerable=False (never empty+enumerable).
        build(self.root, {'dev/scoped-map.yaml':
                          '- glob: "method/x/**"\n  tests:\n    - missing_test.py\n'})
        missing = self.pick('method/x/rules.yaml')
        self.assertFalse(missing['enumerable'])
        self.assertEqual(missing['selected'], [])
        self.assertTrue(any('missing_test.py' in r for r in missing['reasons']), missing['reasons'])
        code, run_report = self.run_cli('--run', '--changed', 'method/x/rules.yaml')
        self.assertEqual(code, 0)
        self.assertEqual(run_report['execution_scope'], 'ci-full-required')
        self.assertEqual(run_report['deferred'], 'closure-incomplete')

        # Helper test listed in dir-map must be filtered out; if only helpers remain -> enumerable=False.
        build(self.root, {
            'tools/test_categories.yaml': (
                'categories:\n'
                '  helper:\n'
                '    tests:\n'
                '      - b_smoke.py\n'
                '    gate: helper\n'
            ),
            'dev/scoped-map.yaml': (
                '- glob: "method/x/**"\n'
                '  tests:\n'
                '    - b_smoke.py\n'
            ),
        })
        helper_only = self.pick('method/x/rules.yaml')
        self.assertFalse(helper_only['enumerable'])
        self.assertEqual(helper_only['selected'], [])
        self.assertTrue(any('helper' in r for r in helper_only['reasons']), helper_only['reasons'])

        # Mixed helper + test_dir-prefixed real test: helper excluded, prefix stripped, --run succeeds.
        build(self.root, {
            'tools/tests/e_smoke.sh': '#!/usr/bin/env bash\nexit 0\n',
            'dev/scoped-map.yaml': (
                '- glob: "method/x/**"\n'
                '  tests:\n'
                '    - tools/tests/b_smoke.py\n'
                '    - tools/tests/e_smoke.sh\n'
            ),
        })
        code, report = self.run_cli('--run', '--changed', 'method/x/rules.yaml')
        self.assertEqual(code, 0, report)
        self.assertTrue(report['enumerable'])
        self.assertEqual(report['selected'], ['e_smoke.sh'])
        self.assertEqual(report['ran'], [{'name': 'e_smoke.sh', 'exit': 0}])

    def test_load_helper_tests_key_order_independent_including_block_scalar_fallback(self):
        # Block form with tests: before gate: helper
        build(self.root, {
            'tools/test_categories.yaml': (
                'categories:\n'
                '  helper:\n'
                '    tests:\n'
                '      - b_smoke.py\n'
                '    gate: helper\n'
                '  inline_rev: {tests: [d_smoke.py], gate: helper}\n'
            ),
        })
        self.assertEqual(
            scoped_select.load_helper_tests(self.root / 'tools/test_categories.yaml'),
            {'b_smoke.py', 'd_smoke.py'},
        )
        # Fallback parser when non-subset YAML (e.g. block scalar) is present
        build(self.root, {
            'tools/test_categories.yaml': (
                'description: |\n'
                '  multiline comment\n'
                'categories:\n'
                '  helper:\n'
                '    tests:\n'
                '      - c_smoke.py\n'
                '    gate: helper\n'
            ),
        })
        self.assertEqual(
            scoped_select.load_helper_tests(self.root / 'tools/test_categories.yaml'),
            {'c_smoke.py'},
        )

    def test_config_autoload_explicit_flag_and_smart_test_dir_discovery(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            build(repo, {
                'skills/shared/scripts/mod.py': 'X = 1\n',
                'skills/shared/scripts/tests/test_mod.py': 'import mod\nassert mod.X == 1\n',
                'skills/shared/scripts/tests/test_helper.py': 'import mod\n',
                'skills/shared/scripts/tests/test_data.py': 'print("ok")\n',
                'data/spec.yaml': 'v: 1\n',
                'custom/map.yaml': '- glob: "data/*.yaml"\n  tests:\n    - test_data.py\n',
                'custom/cats.yaml': 'categories:\n  h:\n    tests:\n      - test_helper.py\n    gate: helper\n',
                'dev/agents-config.md': (
                    '# Config\n\n```yaml\n'
                    'schema-version: 2\n'
                    'tracker: local\n'
                    'main-branch: main\n'
                    'repo-level: B\n'
                    'quality-gate:\n'
                    '  fast: "python3 -c pass"\n'
                    'host-budget:\n'
                    '  total: 4\n'
                    '  max-runs: 1\n'
                    '  queue-timeout: 60\n'
                    'verify-policy:\n'
                    '  ticket-max-files: 10\n'
                    '  ticket-max-loc: 400\n'
                    '  deny: [".env*"]\n'
                    '  test-change:\n'
                    '    - "skills/shared/scripts/tests/**"\n'
                    '  generated-refresh: []\n'
                    '  scope: strict\n'
                    '  base-freeze: true\n'
                    '  attribution: two-sided\n'
                    '  gate-scope:\n'
                    '    categories-file: custom/cats.yaml\n'
                    '    non-gating: []\n'
                    '    env-skip: true\n'
                    'feature-closeout:\n'
                    '  mode: local-human\n'
                    '  selection-map: custom/map.yaml\n'
                    '  verify-budget-seconds: 45\n'
                    'dispatch:\n'
                    '  schema-version: 1\n'
                    '  executor: subagent\n'
                    '  parallel-max: 2\n'
                    '  hosts:\n'
                    '    codex:\n'
                    '      supervisor-review:\n'
                    '        model: gpt-5\n'
                    '        effort: low\n'
                    '      development:\n'
                    '        default:\n'
                    '          model: gpt-5\n'
                    '          effort: medium\n'
                    '        escalated:\n'
                    '          model: gpt-5\n'
                    '          effort: high\n'
                    'enforcement:\n'
                    '  review-trust: operator-attested\n'
                    '```\n'
                ),
            })
            # Auto-loads dev/agents-config.md and discovers skills/shared/scripts/tests.
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = scoped_select.main(['--repo', str(repo), '--changed', 'skills/shared/scripts/mod.py',
                                           '--changed', 'data/spec.yaml'])
            self.assertEqual(code, 0)
            res = json.loads(out.getvalue())
            self.assertTrue(res['enumerable'])
            self.assertEqual(res['total'], 2)  # test_helper.py excluded via categories-file
            self.assertEqual(res['selected'], ['test_data.py', 'test_mod.py'])

            # Explicit --config applies verify-budget-seconds unless overridden by --budget-seconds.
            out2 = io.StringIO()
            with contextlib.redirect_stdout(out2):
                code2 = scoped_select.main(['--repo', str(repo), '--config', './dev/agents-config.md',
                                            '--run', '--changed', 'data/spec.yaml'])
            self.assertEqual(code2, 0)
            res2 = json.loads(out2.getvalue())
            self.assertEqual(res2['budget_seconds'], 45.0)
            self.assertEqual(res2['ran'], [{'name': 'test_data.py', 'exit': 0}])

            # Explicit --budget-seconds overrides config.
            out3 = io.StringIO()
            with contextlib.redirect_stdout(out3):
                code3 = scoped_select.main(['--repo', str(repo), '--config', './dev/agents-config.md',
                                            '--budget-seconds', '0', '--run', '--changed', 'data/spec.yaml'])
            self.assertEqual(code3, 0)
            self.assertEqual(json.loads(out3.getvalue())['budget_seconds'], 0.0)

            # Missing explicit --config fails closed with exit code 2.
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code4 = scoped_select.main(['--repo', str(repo), '--config', 'dev/missing.md',
                                            '--changed', 'data/spec.yaml'])
            self.assertEqual(code4, 2)
            self.assertIn('不存在', err.getvalue())

            # Without agents-config.md and without tools/tests, smart discovery finds tests/.
            with tempfile.TemporaryDirectory() as td2:
                r2 = Path(td2)
                build(r2, {'tests/test_plain.py': 'assert True\n'})
                self.assertEqual(scoped_select.discover_test_dir(r2), 'tests')

    def test_defers_ast_graph_when_no_py_changed_and_caches_text_reads(self):
        # Non-python changes must not construct Graph at all.
        with mock.patch.object(scoped_select, 'Graph', side_effect=AssertionError('Graph should not be built')):
            res_doc = self.pick('docs/readme.md')
            self.assertTrue(res_doc['enumerable'])
            build(self.root, {'dev/scoped-map.yaml': '- glob: "method/x/**"\n  tests:\n    - e_smoke.sh\n'})
            res_map = self.pick('method/x/rules.yaml')
            self.assertTrue(res_map['enumerable'])
            self.assertEqual(res_map['selected'], ['e_smoke.sh'])

        # Multiple unmapped non-py changes read each test file at most once via text_cache.
        read_calls = []
        orig_read_text = Path.read_text

        def counting_read_text(path_obj, *args, **kwargs):
            if path_obj.parent == (self.root / 'tools/tests').resolve():
                read_calls.append(path_obj.name)
            return orig_read_text(path_obj, *args, **kwargs)

        with mock.patch.object(Path, 'read_text', autospec=True, side_effect=counting_read_text):
            res_multi = self.pick('method/special_dir/foo.json', 'unmatched/a.yaml', 'unmatched/b.yaml')
        self.assertFalse(res_multi['enumerable'])
        self.assertEqual(res_multi['selected'], ['f_smoke.py'])
        self.assertEqual(len(read_calls), 7)  # 7 tests read once, not 3 * 7 = 21


if __name__ == '__main__':
    unittest.main()
