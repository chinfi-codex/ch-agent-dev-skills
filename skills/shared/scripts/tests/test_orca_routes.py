"""Public contract tests for Orca configuration; model IDs are fixtures only."""
import copy
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dispatch_config as dc
import agents_config as ac
from test_dispatch_config import fixture as legacy
from test_agents_config import fixture as full_config


def fixture():
    config = legacy()
    config['dispatch']['schema-version'] = 2
    config['dispatch']['hosts']['orca'] = {
        'executor': 'orchestration',
        'routes': {
            key: {'agent-cli': cli, 'provider': provider, 'model': model, 'effort': effort}
            for key, cli, provider, model, effort in [
                ('super', 'gemini', 'google', 'fixture-neon', 'high'),
                ('review-backup', 'codex', 'openai', 'fixture-astra', 'high'),
                ('dev', 'codex', 'openai', 'fixture-sol', 'high'),
                ('backup', 'grok', 'xai', 'fixture-grok', 'high'),
                ('last', 'opencode', 'deepseek', 'fixture-flash', 'max')]
        },
        'roles': {
            role: {'primary': primary, 'fallback': fallbacks}
            for role, primary, fallbacks in [
                ('supervisor', 'super', ['review-backup']),
                ('supervisor-review', 'super', ['review-backup']),
                ('development', 'dev', ['backup', 'last']),
                ('development-escalated', 'dev', ['last'])]
        }}
    return config


class OrcaRoutesTest(unittest.TestCase):
    def test_primary_and_ordered_fallback(self):
        result = dc.resolve(dc.validate(fixture()), 'orca', 'development')
        self.assertEqual(result['route-id'], 'dev')
        self.assertEqual([r['route-id'] for r in result['routes']], ['dev', 'backup', 'last'])
        self.assertEqual(result['executor'], 'orchestration')
        self.assertEqual(result['model'], 'fixture-sol')
        self.assertNotIn('verified', result)
        self.assertEqual(dc.resolve(dc.validate(fixture()), 'orca', 'development', 'escalated')['config-role'], 'development-escalated')
        self.assertEqual(dc.resolve(dc.validate(fixture()), 'orca', 'review')['config-role'], 'supervisor-review')
        self.assertEqual(dc.resolve(dc.validate(fixture()), 'orca', 'supervisor')['config-role'], 'supervisor')

    def test_rejects_invalid_routes_and_chains(self):
        mutations = [
            lambda h: h.update(extra=True),
            lambda h: h.update(executor='subagent'),
            lambda h: h['routes']['dev'].update(extra=True),
            lambda h: h['routes']['dev'].update(model='<model>'),
            lambda h: h['routes']['dev'].update(model='bad model'),
            lambda h: h['routes']['dev'].update(provider=''),
            lambda h: h['routes']['dev'].update(effort='random'),
            lambda h: h['roles'].pop('supervisor'),
            lambda h: h['roles']['development'].update(primary='missing'),
            lambda h: h['roles']['development'].update(fallback=['dev']),
            lambda h: h['roles']['development'].update(fallback=['backup', 'backup']),
            lambda h: h['roles']['development'].update(fallback='backup'),
            lambda h: h['roles']['development'].update(extra=True),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                config = fixture()
                mutate(config['dispatch']['hosts']['orca'])
                with self.assertRaises(dc.ConfigError):
                    dc.validate(config)

    def test_catalog_exact_match_and_failure(self):
        config = fixture()
        catalog = {'orca': {key: {**route, 'efforts': [route['effort']]} for key, route in config['dispatch']['hosts']['orca']['routes'].items()}}
        for route in catalog['orca'].values():
            route.pop('effort')
        dc.validate(config, catalog, host='orca')
        for field, value in [('model', 'other'), ('provider', 'other'), ('agent-cli', 'other'), ('efforts', ['low'])]:
            bad = copy.deepcopy(catalog)
            bad['orca']['dev'][field] = value
            with self.assertRaises(dc.ConfigError):
                dc.validate(config, bad, host='orca')
        with self.assertRaises(dc.ConfigError):
            dc.validate(config, {}, host='orca')

    def test_explicit_malformed_catalogs_are_rejected(self):
        for value in (None, [], 'invalid', 4):
            with self.subTest(value=value):
                try:
                    dc.validate(fixture(), {'orca': value}, host='orca')
                except dc.ConfigError:
                    continue
                self.fail('explicit invalid capability catalog must fail closed')
        for value in ([], 'invalid', 4):
            with self.subTest(catalogs=value):
                try:
                    dc.validate(fixture(), value, host='orca')
                except dc.ConfigError:
                    continue
                except Exception as exc:
                    self.fail(f'malformed catalog must raise ConfigError: {exc}')
                self.fail('malformed catalog must fail closed')

    def test_public_agents_config_and_render_refusal(self):
        config = full_config()
        config['dispatch'] = fixture()['dispatch']
        try:
            validated = ac.validate_config(config)
        except ac.ConfigError as exc:
            self.fail(f'public configuration must accept Orca routes: {exc}')
        self.assertEqual(validated['dispatch'], config['dispatch'])
        with self.assertRaisesRegex(dc.ConfigError, 'Orca'):
            dc.render(dc.validate(config), 'orca')

    def test_legacy_selection_does_not_validate_unavailable_orca(self):
        config = fixture()
        config['dispatch']['hosts']['orca'] = {'invalid': True}
        result = dc.validate(config, host='codex')
        self.assertEqual(dc.resolve(result, 'codex', 'development'), dc.resolve(dc.validate(legacy()), 'codex', 'development'))
        config['dispatch']['schema-version'] = 1
        with self.assertRaises(dc.ConfigError):
            dc.validate(config)
