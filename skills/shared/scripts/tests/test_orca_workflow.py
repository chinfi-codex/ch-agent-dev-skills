"""Public argparse workflow with a simulated Orca process; no online claims."""
import contextlib
import io
import json
import pathlib
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import orca_dispatch as od
import test_orca_dispatch as fixtures


class PublicWorkflowTest(fixtures.WorkflowTest):
    def invoke(self, action, *extra):
        config = self.root / 'config.md'
        catalog = self.root / 'catalog.json'
        config.write_text('original host configuration')
        catalog.write_text('{}')
        args = ['orca_dispatch.py', action, '--config', str(config), '--catalog', str(catalog),
                '--context', str(self.context), '--state', str(self.root / 'state.json'),
                '--worktree', str(self.root), '--primary', str(self.root),
                '--orca-command', str(self.exe), *extra]
        output = io.StringIO()
        with patch.object(sys, 'argv', args), patch.object(od, 'Dispatcher', return_value=self.d), \
                patch.object(od.dispatch_config, 'read_first_yaml_block', return_value={}), \
                contextlib.redirect_stdout(output):
            code = od.main()
        self.assertEqual(config.read_text(), 'original host configuration')
        return code, json.loads(output.getvalue())

    def test_documented_public_workflow_preserves_delivery_authority(self):
        guide = pathlib.Path(__file__).resolve().parents[2] / 'references' / 'orca-orchestration.md'
        self.assertTrue(guide.is_file(), 'publish operator instructions for the public workflow')
        ticket = self.root / 'issue.md'
        ticket.write_text('status: in-progress\n')
        self.assertEqual(self.invoke('plan')[0], 0)
        self.assertFalse(self.log.exists())
        route = self.d.routes[0]
        worker = dict(dispatchId='d1', runId='run', taskId='task', state='ready',
                      launch={'effective': {'model': route['model'], 'effort': route['effort']}},
                      observation={'agentWait': None})
        payload = {'ok': True, 'result': {'worker': worker}, '_meta': {'runtimeId': 'runtime'}}
        self.response(payload)
        self.assertEqual(self.invoke('start', '--spec-file', str(self.spec), '--run', 'run', '--task', 'task')[1]['state'], 'active')
        self.assertEqual(self.invoke('next')[0], 2)
        worker['observation'] = {'exited': True, 'failureCode': 'rate-limited', 'agentWait': None}
        self.response(payload)
        self.assertEqual(self.invoke('observe')[1]['state'], 'failed')
        self.assertEqual(self.invoke('next')[1]['index'], 1)
        self.response({'ok': True, 'result': {}})
        self.assertEqual(self.invoke('start', '--retry', '--spec-file', str(self.spec))[1]['state'], 'unknown')
        count = len(self.log.read_text().splitlines())
        self.assertEqual(self.invoke('start', '--retry', '--spec-file', str(self.spec))[1]['error'], 'retry_already_recorded')
        self.assertEqual(count, len(self.log.read_text().splitlines()))
        self.assertEqual(ticket.read_text(), 'status: in-progress\n')
        commands = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertTrue(all('merge' not in argv and 'terminal' not in argv for argv in commands))

    def test_subprocess_plan_validates_real_files_without_construct_mock(self):
        import subprocess
        import ticket_context
        import test_ticket_context
        from test_orca_routes import fixture
        repo = test_ticket_context.TicketContextTest()
        repo.setUp()
        self.addCleanup(repo.tearDown)
        context = repo.feature / 'impl/issue-001/ticket-context.json'
        ticket_context.create_context(repo.issue, repo.root, context)
        config = self.root / 'real-config.md'
        catalog = self.root / 'real-catalog.json'
        value = fixture()
        def emit(mapping, indent=0):
            lines = []
            for key, item in mapping.items():
                prefix = ' ' * indent + str(key) + ':'
                if isinstance(item, dict):
                    lines.extend([prefix, emit(item, indent + 2)])
                else:
                    lines.append(prefix + ' ' + json.dumps(item))
            return '\n'.join(lines)
        config.write_text('```yaml\n' + emit(value) + '\n```\n')
        routes = value['dispatch']['hosts']['orca']['routes']
        catalog.write_text(json.dumps({'orca': {key: {**{k: v for k, v in route.items() if k != 'effort'},
                         'efforts': [route['effort']]} for key, route in routes.items()}}))
        before = config.read_bytes()
        state = repo.feature / 'impl/issue-001/orca-state.json'
        script = pathlib.Path(od.__file__).resolve()
        result = subprocess.run([sys.executable, str(script), 'plan', '--config', str(config),
                    '--catalog', str(catalog), '--context', str(context), '--state', str(state),
                    '--worktree', str(repo.root), '--primary', str(repo.root),
                    '--orca-command', str(self.exe)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        output = json.loads(result.stdout)
        self.assertEqual(output['state'], 'planned')
        self.assertEqual([r['route-id'] for r in output['routes']], ['dev', 'backup', 'last'])
        self.assertEqual(config.read_bytes(), before)
        self.assertFalse(state.exists())
        self.assertFalse(self.log.exists())
