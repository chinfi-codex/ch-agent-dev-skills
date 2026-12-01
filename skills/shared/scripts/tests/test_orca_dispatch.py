import importlib.util
import pathlib
import unittest

class DispatchTest(unittest.TestCase):
    def test_public_dispatch_entry_exists(self):
        path = pathlib.Path(__file__).resolve().parents[1] / 'orca_dispatch.py'
        self.assertTrue(path.is_file(), 'public supervised dispatch entry required')
        spec = importlib.util.spec_from_file_location('orca_dispatch', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.main))
