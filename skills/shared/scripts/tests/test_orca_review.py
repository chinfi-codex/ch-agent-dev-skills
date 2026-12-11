import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import orca_review
import host_adapters
from test_orca_routes import fixture


class OrcaReviewTest(unittest.TestCase):
    def setUp(self):
        self.identity = {'host': 'orca', 'agent': 'supervisor-review', 'role': 'review',
                         'session': 'session-a', 'dispatch_id': 'ctx_test',
                         'model': 'claude-opus-5-5', 'effort': 'high'}
        self.binding = {'head': 'head', 'tree': 'tree', 'context_digest': 'digest',
                        'report_sha256': 'report', 'feature': 'feature', 'round': 1, 'main_head': 'base'}
        self.snapshot = {'dispatch': {'id': 'ctx_test', 'hostScope': {'kind': 'local', 'hostId': 'local'},
                         'processIncarnation': 'structured:session-a', 'assigneeHandle': 'handle',
                         'status': 'completed', 'taskId': 'task-a', 'runId': 'run-a'},
                         'worker': {'worktreeId': 'repo::/tmp/probe', 'dispatchId': 'ctx_test', 'state': 'succeeded',
                         'effects': [{'kind': 'terminal', 'role': 'agent', 'sessionId': 'session-a', 'id': 'handle'}],
                         'startOptions': {'launch': {
                          'requested': {'agent': 'antigravity', 'model': 'claude-opus-5-5-high', 'effort': 'high'},
                          'effective': {'agent': 'antigravity', 'model': 'claude-opus-5-5', 'effort': 'high'}}}}}
        self.task = {'id': 'task-a', 'run_id': 'run-a', 'status': 'completed',
                     'spec': 'AGENT_DEV_REVIEW_SCOPE:' + json.dumps(dict(self.binding, role='review', worktree='/tmp/probe')),
                     'result': json.dumps({'provenance': 'worker_report', 'outcome': 'succeeded',
                         'reportedBy': 'handle', 'completedBy': 'handle',
                         'body': 'AGENT_DEV_REVIEW_RESULT:' + json.dumps(self.binding)})}
        self.mock = patch.object(orca_review, 'query', side_effect=lambda *a: self.snapshot if 'worker-show' in a else {'tasks': [self.task]})
        self.mock.start(); self.addCleanup(self.mock.stop)

    def test_native_write_readback_and_verify(self):
        implementer = {'session': 'other', 'agent': 'development'}
        config = fixture()
        binding = host_adapters._review_binding(self.binding)
        proof = host_adapters.write_review_binding('orca', self.identity, implementer, binding, config)
        proof['native_hash'] = host_adapters._native_digest(proof['native_session'], binding)
        result = host_adapters.verify_review_session('orca', self.identity, implementer, proof, config)
        self.assertTrue(result['verified'])
        self.assertEqual(result['proof_source'], 'orca-local-structured-dispatch')

    def test_reject_wrong_session_remote_failed_and_model(self):
        original = copy.deepcopy(self.snapshot)
        for change in ('session', 'remote', 'failed', 'model'):
            self.snapshot = copy.deepcopy(original)
            if change == 'session': self.snapshot['dispatch']['processIncarnation'] = 'structured:other'
            if change == 'remote': self.snapshot['dispatch']['hostScope']['hostId'] = 'remote'
            if change == 'failed': self.snapshot['worker']['state'] = 'failed'
            if change == 'model': self.snapshot['worker']['startOptions']['launch']['effective']['model'] = 'other'
            with self.subTest(change=change), self.assertRaises(ValueError):
                orca_review.read(self.identity, fixture())

    def test_reject_forged_result_and_scope(self):
        self.task['spec'] = 'AGENT_DEV_REVIEW_SCOPE:' + json.dumps(dict(self.binding, role='review', tree='wrong'))
        with self.assertRaises(ValueError): orca_review.read(self.identity, fixture())

    def test_no_operator_fallback_on_runtime_failure(self):
        config = fixture(); config['enforcement'] = {'review-trust': 'operator-attested', 'require-host-capabilities': False}
        with patch.object(orca_review, 'query', side_effect=ValueError('offline')):
            with self.assertRaises(host_adapters.HostCapabilityError):
                host_adapters.verify_review_session('orca', self.identity, {'session': 'other'}, {'review': self.binding}, config)

    def test_fallback_routes_checked_by_public_receipt_entry(self):
        import review_receipt
        config = fixture()
        policy = config['dispatch']['hosts']['orca']['roles']['supervisor-review']
        policy['fallback'] = [dict(policy['primary'])]
        policy['primary'] = dict(policy['primary'], model='other', **{'effective-model': 'other'})
        self.assertEqual(review_receipt._validate_identity(self.identity, 'review', config['dispatch'], 'reviewer'), [])
        bad = dict(self.identity, effort='low')
        self.assertTrue(review_receipt._validate_identity(bad, 'review', fixture()['dispatch'], 'reviewer'))

    def test_report_tampering_rejected(self):
        with self.assertRaises(ValueError):
            orca_review.write_binding(self.identity, {'session': 'other'}, dict(self.binding, report_sha256='tampered'), fixture())

    def test_scope_marker_cannot_be_repeated(self):
        self.task['spec'] += '\n' + self.task['spec']
        with self.assertRaises(ValueError): orca_review.read(self.identity, fixture())

    def test_coordinator_result_cannot_replace_worker_report(self):
        result = json.loads(self.task['result']); result['provenance'] = 'coordinator'
        self.task['result'] = json.dumps(result)
        with self.assertRaises(ValueError): orca_review.read(self.identity, fixture())

    def test_config_schema_public_validation(self):
        import agents_config
        from test_agents_config import fixture as full_fixture
        config = full_fixture()
        config['dispatch']['hosts']['orca'] = fixture()['dispatch']['hosts']['orca']
        self.assertIn('orca', agents_config.validate_config(config)['dispatch']['hosts'])
        config['dispatch']['hosts']['orca']['roles'] = {}
        with self.assertRaises(ValueError): agents_config.validate_config(config)

    def test_verification_preserves_dispatch_identity(self):
        import argparse
        import verify_issue
        identity = dict(self.identity, role='development', agent='development')
        parsed = verify_issue._identity(argparse.Namespace(identity_json=identity), 'implementer')
        self.assertEqual(parsed['dispatch_id'], 'ctx_test')
        identity.pop('dispatch_id')
        with self.assertRaises(verify_issue.VerificationError):
            verify_issue._identity(argparse.Namespace(identity_json=identity), 'implementer')

    def test_resource_guard_does_not_treat_done_as_exit(self):
        with patch.object(orca_review, 'query', return_value={'agents': [{'worktreeId': 'r::/tmp/probe', 'state': 'done', 'orcaSessionId': 's'}]}):
            self.assertTrue(orca_review.resource_blockers(['/tmp/probe']))
        with patch.object(orca_review, 'query', side_effect=ValueError('offline')):
            self.assertTrue(orca_review.resource_blockers(['/tmp/probe']))

    def test_resource_blockers_empty_worktrees_skips_orca_cli(self):
        with patch.object(orca_review, 'query', side_effect=AssertionError('must not query Orca CLI')) as mocked:
            self.assertEqual(orca_review.resource_blockers([]), [])
            mocked.assert_not_called()

    def test_subprocess_errors_wrapped_by_orca_read_and_host_adapters(self):
        import subprocess
        config = fixture()
        for exc in (subprocess.CalledProcessError(1, ['orca'], stderr='daemon down'),
                    subprocess.TimeoutExpired(['orca'], 30)):
            with self.subTest(exc=type(exc).__name__):
                with patch.object(orca_review, 'query', side_effect=exc):
                    with self.assertRaises(ValueError):
                        orca_review.read(self.identity, config)
                    with self.assertRaises(host_adapters.HostCapabilityError):
                        host_adapters.verify_review_session(
                            'orca', self.identity, {'session': 'other', 'agent': 'development'},
                            {'review': self.binding}, config)
                    with self.assertRaises(host_adapters.HostCapabilityError):
                        host_adapters.write_review_binding(
                            'orca', self.identity, {'session': 'other', 'agent': 'development'},
                            self.binding, config)

    def test_incremental_scope_and_result_binding_must_match(self):
        inc_base = 'a' * 40
        inc_binding = dict(self.binding, round=2, review_scope='incremental', incremental_base=inc_base)
        self.task['spec'] = 'AGENT_DEV_REVIEW_SCOPE:' + json.dumps(dict(inc_binding, role='review', worktree='/tmp/probe'))
        self.task['result'] = json.dumps({'provenance': 'worker_report', 'outcome': 'succeeded',
                                          'reportedBy': 'handle', 'completedBy': 'handle',
                                          'body': 'AGENT_DEV_REVIEW_RESULT:' + json.dumps(inc_binding)})
        record = orca_review.read(self.identity, fixture())
        self.assertEqual(record['review']['review_scope'], 'incremental')
        self.assertEqual(record['review']['incremental_base'], inc_base)

        bad_binding = dict(inc_binding, incremental_base='b' * 40)
        self.task['result'] = json.dumps({'provenance': 'worker_report', 'outcome': 'succeeded',
                                          'reportedBy': 'handle', 'completedBy': 'handle',
                                          'body': 'AGENT_DEV_REVIEW_RESULT:' + json.dumps(bad_binding)})
        with self.assertRaisesRegex(ValueError, 'incremental_base'):
            orca_review.read(self.identity, fixture())
