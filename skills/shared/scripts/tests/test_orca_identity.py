import sys, unittest, tempfile, json
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import host_adapters as h

class OrcaIdentityTest(unittest.TestCase):
    def test_canonical_and_no_dsh_fallthrough(self):
        self.assertIn('orca', h.HOSTS)
        self.assertEqual(h.canonical_host('orca'), 'orca')
        with mock.patch.object(h, '_dsh_native_session', side_effect=AssertionError('DSH called')):
            with self.assertRaisesRegex(h.HostCapabilityError, 'unsupported'):
                h.read_native_review_session('orca', {'session':'s'})
        self.assertEqual(h.probe_host('orca')['capabilities']['independent_session'], 'unknown')

    def test_unverified_observation_never_proves_identity(self):
        import orca_identity as oi
        cli=mock.Mock()
        cli.call.return_value={'ok':True,'json':{'result':{'worker':{'dispatchId':'d','sessionId':'s','model':'claimed'}}}}
        result=oi.observe(cli, '.', 'd')
        self.assertEqual(result['session_activity'], 'unknown')
        self.assertFalse(result['verified'])
        self.assertEqual(len(result['receipts']),1)
        self.assertNotIn('session',result)
        cli.call.assert_called_once()

    def test_local_state_cannot_authorize_cleanup(self):
        with tempfile.TemporaryDirectory() as root:
            f=Path(root)/'dev/features/m/f/impl/issue-001'; f.mkdir(parents=True)
            (f/'custom-state.json').write_text(json.dumps({'schema':'agent-dev.orca-dispatch/v1','active':'d','session_activity':'inactive'}))
            with mock.patch.object(h,'_read_state',return_value={}):
                result=h.session_resource_state(root,{'kind':'issue','id':'issue-001','feature':'m/f'},[root])
            self.assertTrue(result['blockers'])
            self.assertEqual(result['sessions'][0]['host'],'orca')
            self.assertEqual(result['sessions'][0]['session_activity'],'unknown')

    def test_campaign_custom_state_binding_and_corruption(self):
        import orca_identity as oi
        with tempfile.TemporaryDirectory() as root:
            campaign=Path(root)/'dev/features/m/f'; campaign.mkdir(parents=True)
            subject={'kind':'issue','id':'issue-001','feature':'m/f'}
            custom=campaign/'custom.json'
            value={'schema':'agent-dev.orca-dispatch/v1','binding':{'issue':'issue-001'}}
            custom.write_text(json.dumps(value))
            self.assertTrue(oi.resource_state(root,subject)['blockers'])
            value['binding']['issue']='issue-002'
            custom.write_text(json.dumps(value))
            self.assertFalse(oi.resource_state(root,subject)['blockers'])
            custom.write_text('{broken')
            self.assertTrue(oi.resource_state(root,subject)['blockers'])

    def test_registry_missing_corrupt_and_escaped_targets_block(self):
        import orca_identity as oi
        with tempfile.TemporaryDirectory() as root:
            campaign=Path(root)/'dev/features/m/f'
            directory=campaign/'impl/issue-001'; directory.mkdir(parents=True)
            registry=directory/'orca-dispatch-location.json'
            value={'schema':'agent-dev.orca-location/v1','binding':{'issue':'issue-001'},
                   'state':str(campaign/'custom.json'),'operation':str(campaign/'custom.operation.json')}
            registry.write_text(json.dumps(value))
            subject={'kind':'issue','id':'issue-001','feature_dir':'dev/features/m/f'}
            self.assertTrue(oi.resource_state(root,subject)['blockers'])
            (campaign/'custom.json').write_text(json.dumps({'schema':'agent-dev.orca-dispatch/v1','binding':value['binding']}))
            value['operation']=str(Path(root)/'outside.json')
            registry.write_text(json.dumps(value))
            self.assertTrue(oi.resource_state(root,subject)['blockers'])
            registry.write_text('broken')
            self.assertTrue(oi.resource_state(root,subject)['blockers'])

if __name__=='__main__': unittest.main()
