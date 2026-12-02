import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from orca_cli import OrcaCLI


class WorkspaceTest(unittest.TestCase):
    def test_module_contract(self):
        self.assertIsNotNone(importlib.util.find_spec('orca_workspace'), 'workspace validation must exist')

    def setUp(self):
        if self._testMethodName == 'test_module_contract':
            return
        if importlib.util.find_spec('orca_workspace') is None:
            self.skipTest('module contract supplies red assertion')
        import orca_workspace
        self.module = orca_workspace
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.git('init', '-b', 'ticket')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Test')
        self.git('commit', '--allow-empty', '-m', 'base')
        self.head = self.git('rev-parse', 'HEAD')
        self.tree = self.git('rev-parse', 'HEAD^{tree}')
        self.git('branch', 'target')
        self.primary = self.root / 'primary'
        (self.primary / 'dev').mkdir(parents=True)
        (self.repo / 'dev').symlink_to(self.primary / 'dev')
        self.context = {'source_head': self.head, 'source_tree': self.tree,
                        'target_branch': 'target', 'target_commit': self.head, 'base': self.head}
        self.worktree = {'path': str(self.repo), 'branch': 'refs/heads/ticket',
                         'head': self.head, 'hostId': 'local', 'repoId': 'repo-test',
                         'identity': {'key': 'wt2:local:test'},
                         'address': {'environment': 'local', 'worktree': 'identity:wt2:local:test'}}
        self.executable = self.root / 'fake-orca'
        self.executable.write_text('#!' + sys.executable + '\nimport json,pathlib,sys\n'
            'assert sys.argv[1:4] == ["worktree","show","--worktree"]\n'
            'print(pathlib.Path(__file__).with_suffix(".json").read_text())\n')
        self.executable.chmod(0o755)

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True, stderr=subprocess.DEVNULL).strip()

    def check(self, receipt=None):
        self.executable.with_suffix('.json').write_text(json.dumps(receipt or {'ok': True, 'result': {'worktree': self.worktree}}))
        with patch.object(self.module.ticket_context, 'load_context', return_value=self.context):
            return self.module.validate_workspace(self.root / 'context.json', self.repo, self.primary, OrcaCLI(self.executable))

    def test_registered_exact_worktree(self):
        value = self.check()
        self.assertTrue(value['ok'])
        self.assertEqual(value['selector'], 'identity:wt2:local:test')

    def test_rejects_git_context_and_symlink_drift(self):
        self.context['source_head'] = '0' * 40
        self.assertEqual(self.check()['state'], 'context_mismatch')
        self.context['source_head'] = self.head
        self.context['target_commit'] = '0' * 40
        self.assertEqual(self.check()['state'], 'context_mismatch')
        self.context['target_commit'] = self.head
        self.context['base'] = '0' * 40
        self.assertEqual(self.check()['state'], 'context_mismatch')
        self.context['base'] = self.head
        self.context['source_branch'] = 'different'
        self.assertEqual(self.check()['state'], 'context_mismatch')
        self.context.pop('source_branch')
        (self.repo / 'dev').unlink()
        (self.repo / 'dev').mkdir()
        self.assertEqual(self.check()['state'], 'context_mismatch')

    def test_rejects_unknown_mismatched_or_remote_receipts(self):
        for key, value in [('path', '/different'), ('branch', 'refs/heads/other'),
                           ('head', '0'*40), ('hostId', 'remote'), ('identity', {}),
                           ('address', {}), ('repoId', '')]:
            with self.subTest(key=key):
                original = self.worktree[key]
                self.worktree[key] = value
                self.assertFalse(self.check()['ok'])
                self.worktree[key] = original
        self.worktree['git'] = {'head': '0'*40}
        self.assertFalse(self.check()['ok'])

    def test_unregistered_and_unknown_are_distinct(self):
        self.assertEqual(self.check({'ok': False, 'error': {'code': 'selector_not_found'}})['state'], 'workspace_unregistered')
        self.assertEqual(self.check({'ok': True, 'result': {}})['state'], 'unverified')


if __name__ == '__main__':
    unittest.main()
