import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

MODULE = Path(__file__).resolve().parents[1] / 'orca_cli.py'

class OrcaCLITest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('orca_cli', MODULE)
        self.assertIsNotNone(spec)
        if not MODULE.exists():
            self.fail('Orca transport module must implement the public call contract')
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cli = self.root / 'fake orca'
        self.log = self.root / 'calls'
        self.cli.write_text('#!' + sys.executable + '\n' + '''import json,sys,time
from pathlib import Path
p=Path(__file__).parent
with (p/'calls').open('a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')
a=sys.argv[1:]
if 'timeout' in a:
 print(json.dumps({'ok':False,'requestId':'keep','next':{'action':'recover'}}),flush=True)
 time.sleep(5)
elif '--help' in a: print('worker-start --model --effort')
elif 'bad' in a: print('not json')
elif 'list' in a: print('[]')
elif 'false' in a: print(json.dumps({'ok':False,'requestId':'req','next':{'action':'recover'}}))
elif 'nonzero' in a:
 print(json.dumps({'ok':True})); sys.exit(3)
else: print(json.dumps({'ok':True,'result':{'args':a}}))
''')
        self.cli.chmod(0o755)
        self.transport = self.mod.OrcaCLI(str(self.cli))

    def test_call_is_argv_local_json_and_exactly_once(self):
        literal = '$(touch SHOULD_NOT_EXIST); value'
        r = self.transport.call(['orchestration','worker-show','--dispatch',literal], self.root)
        self.assertTrue(r['ok'])
        self.assertEqual(r['json']['result']['args'][-1], '--json')
        self.assertIn('local', r['json']['result']['args'])
        self.assertIn(literal, r['json']['result']['args'])
        self.assertEqual(len(self.log.read_text().splitlines()),1)
        self.assertFalse((self.root/'SHOULD_NOT_EXIST').exists())

    def test_failures_keep_receipt_and_never_retry(self):
        for case in ['bad','list','false','nonzero']:
            r = self.transport.call([case],self.root)
            self.assertFalse(r['ok'],case)
        self.assertEqual(len(self.log.read_text().splitlines()),4)
        r = self.transport.call(['false'],self.root)
        self.assertEqual(r['json']['requestId'],'req')
        self.assertEqual(r['json']['next']['action'],'recover')

    def test_timeout_preserves_partial_receipt(self):
        r = self.transport.call(['timeout'],self.root,timeout=.5)
        self.assertFalse(r['ok'])
        self.assertEqual(r['state'],'unknown')
        self.assertEqual(r['json']['requestId'],'keep')
        self.assertEqual(len(self.log.read_text().splitlines()),1)

    def test_rejects_implicit_executable_and_remote_override(self):
        with self.assertRaises(ValueError): self.mod.OrcaCLI('orca')
        for args in [['status','--environment','remote'],['status','--on','remote']]:
            with self.assertRaises(ValueError): self.transport.call(args,self.root)
        self.assertFalse(self.log.exists())

    def test_probe_and_public_entrypoint(self):
        r = self.transport.probe(self.root)
        self.assertTrue(r['ok'])
        self.assertEqual(set(r['evidence']),{'status','agents','worker_help'})
        self.assertIn('--effort',r['evidence']['worker_help']['stdout'])
        self.assertNotIn('models_available',r)
        p = subprocess.run([sys.executable,str(MODULE),'probe','--orca-command',str(self.cli),'--cwd',str(self.root)],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertTrue(json.loads(p.stdout)['ok'])

if __name__ == '__main__': unittest.main()
