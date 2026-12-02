import importlib.util
import pathlib
import unittest
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

class DispatchTest(unittest.TestCase):
    def test_public_dispatch_entry_exists(self):
        path = pathlib.Path(__file__).resolve().parents[1] / 'orca_dispatch.py'
        self.assertTrue(path.is_file(), 'public supervised dispatch entry required')
        spec = importlib.util.spec_from_file_location('orca_dispatch', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.main))

import json
import tempfile
from unittest.mock import patch
import orca_dispatch as od
from test_orca_routes import fixture
from orca_cli import OrcaCLI

class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        (self.root / 'impl' / 'issue-004').mkdir(parents=True)
        self.context = self.root / 'impl' / 'issue-004' / 'ticket-context.json'
        self.context.write_text('{}')
        self.spec = self.root / 'spec.txt'
        self.spec.write_text('read only task')
        self.log = self.root / 'calls'
        self.exe = self.root / 'orca'
        self.exe.write_text('''#!/usr/bin/env python3
import json,sys,pathlib
root=pathlib.Path(__file__).parent
with (root/'calls').open('a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')
print((root/'response').read_text())
''')
        self.exe.chmod(0o755)
        self.response({'ok':False,'error':{'code':'no_active_sender_terminal'}})
        context = dict(feature_dir='campaign', issue_id='issue-004', gate2_context_digest='a'*64)
        self.addCleanup(patch.stopall)
        patch.object(od.ticket_context, 'load_context', return_value=context).start()
        patch.object(od.subprocess, 'check_output', return_value='').start()
        patch.object(od, 'validate_workspace', return_value={'ok':True,'selector':'identity:fixture'}).start()
        config=fixture()
        catalog={'orca':{k:{**{a:b for a,b in v.items() if a!='effort'},'efforts':[v['effort']]} for k,v in config['dispatch']['hosts']['orca']['routes'].items()}}
        self.d = od.Dispatcher(config,self.context,self.root/'state.json',self.root,self.root,OrcaCLI(str(self.exe)),catalog)

    def response(self,value):
        (self.root/'response').write_text(json.dumps(value))

    def test_coordinator_failure_is_durable_and_not_retried(self):
        self.assertTrue(self.d.plan()['ok'])
        self.assertFalse(self.log.exists())
        first = self.d.start(self.spec)
        self.assertEqual(first['error'],'coordinator_unbound')
        second = self.d.start(self.spec)
        self.assertEqual(second['error'],'operation_already_recorded')
        self.assertEqual(len(self.log.read_text().splitlines()),1)

    def test_launch_observe_wait_and_fallback(self):
        route = self.d.routes[0]
        worker = {'dispatchId':'d1','runId':'run','taskId':'task','state':'ready','launch':{'effective':{'model':route['model'],'effort':route['effort']}},'observation':{'agentWait':None}}
        payload={'ok':True,'result':{'worker':worker},'_meta':{'runtimeId':'runtime'}}
        self.response(payload)
        started=self.d.start(self.spec,run='run',task='task')
        self.assertEqual(started['state'],'active')
        argv=json.loads(self.log.read_text().splitlines()[0])
        self.assertIn('--environment',argv)
        self.assertNotIn('--provider',argv)
        self.assertFalse(self.d.next()['ok'])
        worker['observation']={'agentWait':{'question':'needs input'}}
        self.response(payload)
        self.assertEqual(self.d.observe()['state'],'unknown')
        worker['observation']={'exited':True,'failureCode':'rate-limited','agentWait':None}
        self.response(payload)
        self.assertEqual(self.d.observe()['state'],'failed')
        self.assertEqual(self.d.next()['index'],1)
        worker['dispatchId']='d2'
        worker['observation']={'agentWait':None}
        worker['launch']['effective']={'model':self.d.routes[1]['model'],'effort':self.d.routes[1]['effort']}
        self.response(payload)
        self.assertEqual(self.d.start(self.spec,retry=True)['state'],'active')
        self.assertIn('--retry-of',json.loads(self.log.read_text().splitlines()[-1]))
        self.assertFalse(self.d.control('release')['ok'])

    def test_unknown_launch_cannot_reenter(self):
        self.response({'ok':True,'result':{}})
        self.assertEqual(self.d.start(self.spec,run='run',task='task')['state'],'unknown')
        self.assertEqual(self.d.start(self.spec,run='run',task='task')['error'],'operation_already_recorded')
        self.assertEqual(len(self.log.read_text().splitlines()),1)

    def test_missing_wait_and_effective_mismatch_are_unknown(self):
        self.response({'ok':True,'result':{'worker':{'dispatchId':'d','state':'ready','launch':{'effective':{'model':'wrong','effort':'high'}}}},'_meta':{'runtimeId':'r'}})
        self.assertEqual(self.d.start(self.spec,run='r',task='t')['state'],'unknown')
        self.assertFalse(self.d.next()['ok'])

    def test_dirty_and_missing_catalog_do_not_launch(self):
        self.d.catalog_checked=False
        self.assertEqual(self.d.start(self.spec)['error'],'capability_catalog_required')
        self.d.catalog_checked=True
        with patch.object(od.subprocess,'check_output',return_value=' M file'):
            self.assertEqual(self.d.start(self.spec)['error'],'dirty_workspace')
        self.assertFalse(self.log.exists())

    def test_unknown_fallback_is_consumed_and_foreign_observation_rejected(self):
        route=self.d.routes[0]
        worker={'dispatchId':'d1','runId':'run','taskId':'task','state':'ready','observation':{'exited':True,'failureCode':'rate-limited','agentWait':None}}
        payload={'ok':True,'result':{'worker':worker},'_meta':{'runtimeId':'runtime'}}
        self.response(payload)
        self.d.start(self.spec,run='run',task='task')
        worker['dispatchId']='foreign'
        self.response(payload)
        self.assertEqual(self.d.observe()['error'],'worker_identity_unverified')
        self.assertEqual(self.d.store.read()['active'],'d1')
        self.assertFalse(self.d.next()['ok'])
        worker['dispatchId']='d1'
        self.response(payload)
        self.assertEqual(self.d.observe()['state'],'failed')
        self.response({'ok':True,'result':{}})
        self.assertEqual(self.d.start(self.spec,retry=True)['state'],'unknown')
        calls=len(self.log.read_text().splitlines())
        self.assertEqual(self.d.start(self.spec,retry=True)['error'],'retry_already_recorded')
        self.assertEqual(len(self.log.read_text().splitlines()),calls)

    def test_changed_state_role_and_context_cannot_restart_unknown(self):
        self.d.start(self.spec)
        for change in ('path', 'role', 'context'):
            other = od.Dispatcher.__new__(od.Dispatcher)
            other.__dict__ = self.d.__dict__.copy()
            other.binding = dict(self.d.binding)
            if change == 'path':
                other.store = od.StateStore(self.root/'other.json', self.root)
                other.op = self.root/'other.operation.json'
            elif change == 'role':
                other.binding['role'] = 'review'
            else:
                other.binding['context_hash'] = 'b'*64
            with self.subTest(change=change):
                try:
                    result = other.start(self.spec)
                except ValueError:
                    continue
                self.assertFalse(result['ok'])
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_operation_binding_corruption_blocks_observe(self):
        self.d.start(self.spec)
        operation = json.loads(self.d.op.read_text())
        operation['binding']['issue'] = 'another'
        self.d.op.write_text(json.dumps(operation))
        with self.assertRaises(ValueError):
            self.d.observe()

    def test_two_state_paths_share_start_lock(self):
        import concurrent.futures
        other = od.Dispatcher.__new__(od.Dispatcher)
        other.__dict__ = self.d.__dict__.copy()
        other.store = od.StateStore(self.root/'second.json', self.root)
        other.op = self.root/'second.operation.json'
        def start(dispatcher):
            try:
                return dispatcher.start(self.spec)
            except ValueError:
                return {'ok': False}
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            list(pool.map(start, [self.d, other]))
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_legacy_location_and_missing_registered_target_fail_closed(self):
        old = self.root/'legacy.json'
        old.write_text(json.dumps({'schema':'agent-dev.orca-dispatch/v1',
                                  'binding':self.d.binding}))
        with self.assertRaises(ValueError):
            self.d.start(self.spec)
        self.assertFalse(self.log.exists())

    def test_failed_transport_exit_payload_cannot_authorize_side_effects(self):
        worker = {'dispatchId':'d1','runId':'run','taskId':'task','state':'ready',
                  'observation':{'exited':True,'failureCode':'rate-limited','agentWait':None}}
        payload = {'ok':True,'result':{'worker':worker},'_meta':{'runtimeId':'runtime'}}
        self.response(payload)
        self.d.start(self.spec, run='run', task='task')
        self.assertTrue(self.d.next()['ok'])
        base = self.d.cli.call(['orchestration','worker-show'], self.root)
        variants = [dict(base, json=None), dict(base, json=[]),
                    dict(base, json={**payload, 'result':{}}), dict(base, ok=False), dict(base, exit=1), dict(base, state='unknown'),
                    dict(base, exit=None, ok=False), dict(base, json={**payload,'ok':False}),
                    dict(base, json={**payload,'_meta':{'runtimeId':'foreign'}})]
        for bad in variants:
            with self.subTest(bad=bad):
                with patch.object(self.d.cli, 'call', return_value=bad):
                    self.assertEqual(self.d.observe()['state'], 'unknown')
                self.assertFalse(self.d.next()['ok'])
                calls = len(self.log.read_text().splitlines())
                self.assertFalse(self.d.control('release')['ok'])
                self.assertEqual(len(self.log.read_text().splitlines()), calls)
