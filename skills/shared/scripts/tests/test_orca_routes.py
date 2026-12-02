import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dispatch_config as dc
import orca_routes as routes


def fixture():
    route = {'agent-cli': 'antigravity', 'model': 'claude-opus-5-5-high', 'effort': 'high',
             'effective-model': 'claude-opus-5-5', 'effective-effort': 'high'}
    return {'dispatch': {'schema-version': 1, 'executor': 'subagent', 'parallel-max': 1,
            'hosts': {'orca': {'roles': {r: {'primary': dict(route), 'fallback': []} for r in routes.ROLES}}}}}


class OrcaRoutesTest(unittest.TestCase):
    def test_public_dispatch_entry(self):
        resolved = dc.resolve(dc.validate(fixture()), 'orca', 'review')
        self.assertEqual(resolved['model'], 'claude-opus-5-5')
        with self.assertRaises(dc.ConfigError):
            dc.render(dc.validate(fixture()), 'orca')

    def test_reject_duplicate_fallback(self):
        host = fixture()['dispatch']['hosts']['orca']
        host['roles']['development']['fallback'] = [host['roles']['development']['primary']]
        with self.assertRaises(ValueError):
            routes.validate(host)
