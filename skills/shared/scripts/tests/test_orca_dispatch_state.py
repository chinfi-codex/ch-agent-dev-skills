import importlib.util
import json
import multiprocessing
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def writer(path, root, attempt, queue):
    import orca_dispatch_state as state
    try:
        state.StateStore(path, root).record(attempt)
        queue.put('ok')
    except ValueError:
        queue.put('blocked')


class StateTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('orca_dispatch_state'), 'persistent dispatch state API must exist')
        import orca_dispatch_state as state
        self.state = state
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'impl' / 'issue-002' / 'orca-state.json'
        self.store = state.StateStore(self.path, self.root)
        self.binding = dict(campaign='campaign', issue='issue-002', context_hash='a'*64,
                            role='development', routes=[{'route-id': 'primary'}])
        self.store.init(self.binding)

    def attempt(self, dispatch='d1', **extra):
        return dict(runtime='runtime', run='run', task='task', dispatch=dispatch,
                    route_id='primary', state='active', exited=False, receipt={'ok': True}, **extra)

    def message(self, ident='m1', dispatch='d1', **extra):
        return dict(runtime='runtime', run='run', task='task', dispatch=dispatch,
                    id=ident, type='worker_done', outcome='succeeded', **extra)

    def test_binding_integrity_and_paths(self):
        self.assertEqual(self.store.init(self.binding), self.store.read())
        for field in ['campaign', 'issue', 'context_hash', 'role', 'routes']:
            bad = dict(self.binding, **{field: 'different'})
            with self.assertRaises(ValueError): self.store.init(bad)
        with self.assertRaises(ValueError): self.state.StateStore(self.root / '..' / 'escape.json', self.root)
        outside = self.root.parent / (self.root.name + '-outside')
        outside.mkdir(); self.addCleanup(outside.rmdir)
        (self.root / 'link').symlink_to(outside)
        with self.assertRaises(ValueError): self.state.StateStore(self.root / 'link' / 'state.json', self.root)
        doc = self.store.read(); doc['schema'] = 'invalid'; self.path.write_text(json.dumps(doc))
        with self.assertRaises(ValueError): self.store.read()

    def test_messages_are_idempotent_stale_and_do_not_prove_exit(self):
        self.store.record(self.attempt())
        first = self.store.apply_message(self.message())
        self.assertEqual(first, self.store.apply_message(self.message()))
        self.assertEqual(first['attempts']['d1']['outcome'], 'succeeded')
        with self.assertRaises(ValueError): self.store.apply_message(dict(self.message(), outcome='failed'))
        with self.assertRaises(ValueError): self.store.record(self.attempt('d2'))
        self.store.record(dict(self.attempt(), state='settled', exited=True, receipt={'observation': {'exited': True}}))
        self.store.record(self.attempt('d2'))
        current = self.store.apply_message(self.message('old-late'))
        self.assertEqual(current['active'], 'd2')
        self.assertEqual(current['attempts']['d2']['state'], 'active')
        self.assertNotIn('status', current)
        with self.assertRaises(ValueError): self.store.apply_message(dict(self.message('foreign'), runtime='other'))

    def test_unknown_is_not_restartable_and_receipts_are_verified(self):
        self.store.record(dict(self.attempt(), state='unknown'))
        with self.assertRaises(ValueError): self.store.record(self.attempt('new'))
        with self.assertRaises(ValueError): self.store.record(dict(self.attempt(), state='done'))
        doc = self.store.read()
        receipt = self.root / doc['attempts']['d1']['receipts'][0]['path']
        receipt.write_text('tampered')
        with self.assertRaises(ValueError): self.store.read()

    def test_two_processes_cannot_create_two_live_attempts(self):
        ctx = multiprocessing.get_context('fork'); queue = ctx.Queue()
        ps = [ctx.Process(target=writer, args=(str(self.path), str(self.root), self.attempt(d), queue)) for d in ('d1','d2')]
        for p in ps: p.start()
        for p in ps: p.join(10); self.assertEqual(p.exitcode, 0)
        self.assertEqual(sorted(queue.get(timeout=2) for _ in ps), ['blocked','ok'])
        self.assertEqual(len(self.store.read()['attempts']), 1)
