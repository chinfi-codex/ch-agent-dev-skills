import sys, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import dispatch_config as dc
from process_check import read_first_yaml_block
ROOT=Path(__file__).resolve().parents[4]
class RoutingExampleTest(unittest.TestCase):
    def test_real_example_contract(self):
        path=ROOT/'skills/shared/references/orca-model-routing.example.md'
        self.assertTrue(path.is_file(), 'complete Orca routing example required')
        config=read_first_yaml_block(path)
        dispatch=dc.validate(config)
        for role, expected in [('supervisor',['gemini-4-neon-high','gpt-6.2-astra']),('review',['gemini-4-neon-high','gpt-6.2-astra']),('development',['gpt-6.2-sol','grok-4.7','deepseek-official/deepseek-flash'])]:
            routes=dc.resolve(dispatch,'orca',role)['routes']
            self.assertEqual([r['model'] for r in routes],expected)
            self.assertEqual([r['effort'] for r in routes],['high']*len(expected) if role!='development' else ['high','high','max'])
        text=path.read_text()
        self.assertIn('unavailable',text)
        self.assertIn('不自动激活',text)
        old=read_first_yaml_block(ROOT/'skills/shared/templates/agents-config.md')
        self.assertEqual(old['dispatch']['schema-version'],1)
        self.assertEqual(set(dc.validate(old)['hosts']),{'codex','claude-code','zcode','dsh'})
