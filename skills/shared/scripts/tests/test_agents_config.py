#!/usr/bin/env python3
"""Contract tests for strict v2 agents configuration and YAML subset parsing."""
from __future__ import annotations

import copy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agents_config as ac


SCRIPTS = Path(__file__).resolve().parent.parent
TEMPLATE = SCRIPTS.parent / "templates" / "agents-config.md"


def fixture():
    return {
        "schema-version": 2,
        "tracker": "local",
        "main-branch": "main",
        "repo-level": "C",
        "quality-gate": {"fast": "python3 -I tests/test_unit.py"},
        "host-budget": {"total": 4, "max-runs": 2, "queue-timeout": 60},
        "verify-policy": {
            "ticket-max-files": 10,
            "ticket-max-loc": 400,
            "deny": ["protocols/**", "**/*.key"],
            "test-change": ["tests/**"],
            "generated-refresh": [{"id": "architect-guide", "glob": "docs/ARCHITECTURE.md",
                                    "generator": "python3 render.py --write"}],
            "base-freeze": True,
            "attribution": "quarantine",
            "gate-scope": {"categories-file": None, "non-gating": ["perf", "display"],
                            "env-skip": True},
        },
        "feature-closeout": {"mode": "cooperative-ci", "ci": {
            "provider": "gitlab", "base-url": "https://gitlab.example.com",
            "repository": "group/project", "workflow": "full",
            "artifact": "verdict.json", "token-env": "GITLAB_TOKEN",
        }},
        "dispatch": {
            "schema-version": 1,
            "executor": "subagent",
            "parallel-max": 1,
            "hosts": {
                "zcode": {
                    "supervisor-review": {"model": "provider/supervisor", "effort": "high"},
                    "development": {
                        "default": {"model": "provider/dev", "effort": "medium"},
                        "escalated": {"model": "provider/dev", "effort": "high"},
                    },
                }
            },
        },
        "enforcement": {"review-trust": "host-verified", "require-clean-tree": True},
    }


class AgentsConfigTest(unittest.TestCase):
    def test_valid_config_defaults_are_explicit_and_input_not_mutated(self):
        raw = fixture()
        original = copy.deepcopy(raw)
        result = ac.validate_config(raw)
        self.assertEqual(raw, original)
        self.assertEqual(result["conformance"]["mode"], "always")
        self.assertEqual(result["conformance"]["sample-rate"], "1/3")
        self.assertEqual(result["feature-closeout"]["integration-branch"], "feat/<feature-slug>")
        self.assertEqual(result["verify-policy"]["scope"], "strict")
        self.assertEqual(result["artifact-budget"]["integration-dir-max-mb"], 20)
        self.assertTrue(result["integration-runtime"]["ready-timeout-seconds"] > 0)
        self.assertEqual(result["retention"]["keep-generations"], 2)

    def test_codex_supervisor_passes_whole_config_and_preserves_roles(self):
        import dispatch_config as dc
        raw = ac.read_first_yaml_block(TEMPLATE)
        route = {"model": "gpt-6.2-sol", "effort": "high"}
        raw["dispatch"]["hosts"]["codex"]["supervisor"] = route
        result = ac.validate_config(raw)
        dispatch = result["dispatch"]
        self.assertEqual(dc.resolve(dispatch, "codex", "supervisor")["model"], route["model"])
        self.assertEqual(dc.resolve(dispatch, "codex", "review")["model"],
                         dispatch["hosts"]["codex"]["supervisor-review"]["model"])
        rendered = dc.render(dispatch, "codex")
        self.assertIn('model = "gpt-6.2-sol"', rendered["config.toml"])
        self.assertNotIn('model = "gpt-6.2-sol"', rendered["agents/supervisor-review.toml"])
        for bad_route in ({"model": "gpt-6.2-sol"}, {"model": "inherit", "effort": "high"},
                          {"model": "gpt-6.2-sol", "effort": "invalid"}):
            with self.subTest(route=bad_route):
                bad = copy.deepcopy(raw)
                bad["dispatch"]["hosts"]["codex"]["supervisor"] = bad_route
                with self.assertRaises(ac.ConfigError):
                    ac.validate_config(bad)
        for host in ("claude-code", "dsh"):
            with self.subTest(host=host):
                bad = copy.deepcopy(raw)
                bad["dispatch"]["hosts"][host]["supervisor"] = route
                with self.assertRaises(ac.ConfigError):
                    ac.validate_config(bad)

    def test_supervisor_load_and_cli_use_updated_schema(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        text = text.replace("    codex:\n", "    codex:\n      supervisor: {model: gpt-6.2-sol, effort: high}\n", 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "agents-config.md"
            path.write_text(text, encoding="utf-8")
            loaded = ac.load(path)
            self.assertEqual(loaded["dispatch"]["hosts"]["codex"]["supervisor"]["model"], "gpt-6.2-sol")
            result = subprocess.run([sys.executable, "-I", str(SCRIPTS / "agents_config.py"),
                                     "validate", "--config", str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_current_template_is_valid_v2_without_json_migration(self):
        parsed = ac.read_first_yaml_block(TEMPLATE)
        self.assertEqual(parsed["schema-version"], 2)
        self.assertEqual(parsed["quality-gate"]["fast"], "pytest -q <相关测试文件>")
        self.assertEqual(parsed["conformance"]["checker"], "main-session")
        self.assertEqual(parsed["verify-policy"]["gate-scope"]["non-gating"], ["perf", "display"])
        self.assertNotIn("main-drift-ignore", parsed["feature-closeout"])
        self.assertEqual(len(parsed["dispatch"]["hosts"]), 3)
        validated = ac.validate_config(parsed)
        self.assertEqual(validated["tracker"], "gitlab")
        self.assertEqual(validated["feature-closeout"]["ci"]["provider"], "gitlab")
        self.assertEqual(validated["verify-policy"]["base-freeze"], True)

    def test_pr_closeout_mode_shares_the_local_integration_gates(self):
        config = fixture()
        config["feature-closeout"] = {
            "mode": "pr", "ci": None,
            "pr": {"provider": "gitea", "base-url": "https://git.example.com", "repository": "AI/repo"},
            "verify-instance": {"name": "dev", "deploy": "run", "lease": "lease"},
            "prod": {"instance": "dev", "sync": "sync", "dry-run": True, "status": "status",
                     "rollback": "rollback"},
        }
        validated = ac.validate_config(config)
        self.assertEqual(validated["feature-closeout"]["mode"], "pr")
        self.assertEqual(validated["feature-closeout"]["pr"]["repository"], "AI/repo")

    def test_pr_closeout_mode_fails_closed(self):
        def pr_config():
            config = fixture()
            config["feature-closeout"] = {"mode": "pr", "ci": None, "pr": {
                "provider": "gitea", "base-url": "https://git.example.com", "repository": "AI/repo"}}
            return config

        missing = pr_config()
        missing["feature-closeout"] = {"mode": "pr", "ci": None}
        with self.assertRaisesRegex(ac.ConfigError, "requires feature-closeout.pr"):
            ac.validate_config(missing)

        legacy = pr_config()
        legacy["feature-closeout"]["pr"]["token-env"] = "PANDU_GITEA_TOKEN"
        with self.assertRaisesRegex(ac.ConfigError, "token-env"):
            ac.validate_config(legacy)

        for patch in ({"base-url": "http://git.example.com"}, {"repository": "/AI/repo"},
                      {"repository": "AI repo"}):
            broken = pr_config()
            broken["feature-closeout"]["pr"].update(patch)
            with self.subTest(patch=patch), self.assertRaises(ac.ConfigError):
                ac.validate_config(broken)

        with_ci = pr_config()
        with_ci["feature-closeout"]["ci"] = fixture()["feature-closeout"]["ci"]
        with self.assertRaisesRegex(ac.ConfigError, "ci is only valid"):
            ac.validate_config(with_ci)

        other_mode = pr_config()
        other_mode["feature-closeout"]["mode"] = "local-human"
        with self.assertRaisesRegex(ac.ConfigError, "only valid with mode=pr"):
            ac.validate_config(other_mode)

        planes = pr_config()
        planes["execution-planes"] = {"local": {}, "remote": {}}
        with self.assertRaisesRegex(ac.ConfigError, "execution-planes"):
            ac.validate_config(planes)

    def test_markdown_load_does_not_rewrite_source(self):
        config = fixture()
        yaml_text = """schema-version: 2
tracker: local
main-branch: main
repo-level: C
quality-gate: {fast: 'python3 test.py'}
host-budget: {total: 2, max-runs: 1, queue-timeout: 30}
verify-policy:
  ticket-max-files: 10
  ticket-max-loc: 400
  deny: []
  test-change: [tests/**]
  generated-refresh: []
  base-freeze: true
  attribution: two-sided
  gate-scope: {categories-file: null, non-gating: [], env-skip: true}
feature-closeout: {mode: local-human}
dispatch:
  schema-version: 1
  executor: subagent
  parallel-max: 1
  hosts:
    codex:
      supervisor-review: {model: supervisor, effort: high}
      development:
        default: {model: dev, effort: medium}
        escalated: {model: dev, effort: high}
enforcement: {review-trust: operator-attested}
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agents-config.md"
            text = "# Config\n\n```yaml\n" + yaml_text + "```\n\nOther markdown stays.\n"
            path.write_text(text, encoding="utf-8")
            loaded = ac.load(path)
            self.assertEqual(loaded["main-branch"], config["main-branch"])
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_unknown_and_legacy_fields_fail(self):
        for mutate in (
                lambda c: c.update({"unknown": True}),
                lambda c: c.update({"redlines": ["tests/**"]}),
                lambda c: c.update({"mechanical-refresh": []}),
                lambda c: c["quality-gate"].update({"scoped": "pytest"}),
                lambda c: c["quality-gate"].update({"full": "pytest"}),
                lambda c: c["verify-policy"].update({"unexpected": 1}),
                lambda c: c["feature-closeout"].update({"main-drift-ignore": ["dev/**"]}),
                lambda c: c["dispatch"].update({"model": "old"}),
        ):
            with self.subTest(mutate=mutate):
                candidate = fixture()
                mutate(candidate)
                with self.assertRaises(ac.ConfigError):
                    ac.validate_config(candidate)

    def test_schema_version_and_bool_integer_confusion_fail(self):
        for version in (1, True, "2", None):
            candidate = fixture()
            candidate["schema-version"] = version
            with self.subTest(version=version), self.assertRaises(ac.ConfigError):
                ac.validate_config(candidate)
        for section, key in (("host-budget", "total"), ("host-budget", "max-runs"),
                             ("host-budget", "queue-timeout")):
            candidate = fixture()
            candidate[section][key] = True
            with self.subTest(section=section, key=key), self.assertRaises(ac.ConfigError):
                ac.validate_config(candidate)
        candidate = fixture()
        candidate["verify-policy"]["ticket-max-loc"] = False
        with self.assertRaises(ac.ConfigError):
            ac.validate_config(candidate)

    def test_invalid_rates_refs_and_globs_fail(self):
        for rate in ("0", "0/3", "2/3/4", "2", "-1/3", "1/0", "abc", True, 0, 1.2):
            candidate = fixture()
            candidate["conformance"] = {"mode": "sampled", "sample-rate": rate,
                                         "checker": "main-session"}
            with self.subTest(rate=rate), self.assertRaises(ac.ConfigError):
                ac.validate_config(candidate)
        for branch in ("../main", "main..x", "/main", "main/", "bad branch", "-bad", "x.lock"):
            candidate = fixture()
            candidate["main-branch"] = branch
            with self.subTest(branch=branch), self.assertRaises(ac.ConfigError):
                ac.validate_config(candidate)
        for pattern in ("", "../secrets/*", "/etc/*", "a//b", "a/{b,c}", "bad[glob"):
            candidate = fixture()
            candidate["verify-policy"]["deny"] = [pattern]
            with self.subTest(pattern=pattern), self.assertRaises(ac.ConfigError):
                ac.validate_config(candidate)

    def test_mode_combinations_fail_closed(self):
        candidate = fixture()
        candidate["feature-closeout"]["mode"] = "server-enforced"
        with self.assertRaisesRegex(ac.ConfigError, "server-enforced requires"):
            ac.validate_config(candidate)
        candidate["enforcement"].update({"require-protected-branch": True,
                                          "require-expected-sha": True})
        self.assertEqual(ac.validate_config(candidate)["feature-closeout"]["mode"], "server-enforced")

        candidate = fixture()
        candidate["enforcement"]["require-protected-branch"] = True
        with self.assertRaisesRegex(ac.ConfigError, "must not claim"):
            ac.validate_config(candidate)

        candidate = fixture()
        candidate["feature-closeout"]["ci"] = None
        with self.assertRaisesRegex(ac.ConfigError, "requires feature-closeout.ci"):
            ac.validate_config(candidate)
        candidate["feature-closeout"]["mode"] = "local-human"
        candidate["feature-closeout"]["ci"] = fixture()["feature-closeout"]["ci"]
        with self.assertRaisesRegex(ac.ConfigError, "only valid"):
            ac.validate_config(candidate)

        candidate = fixture()
        candidate.setdefault("integration-runtime", {})["dev-service"] = {
            "start": "run", "ready": "ready", "stop": "stop", "status": "status"}
        with self.assertRaisesRegex(ac.ConfigError, "dev-service is only valid"):
            ac.validate_config(candidate)
        candidate["feature-closeout"]["mode"] = "local-human"
        candidate["feature-closeout"]["ci"] = None
        self.assertEqual(ac.validate_config(candidate)["integration-runtime"]["dev-service"]["start"], "run")

        candidate = fixture()
        candidate["feature-closeout"] = {"mode": "ci-promote"}
        with self.assertRaises(ac.ConfigError):
            ac.validate_config(candidate)

        candidate = fixture()
        candidate["feature-closeout"] = {"mode": "cooperative-ci",
                                          "verify-instance": {"name": "dev", "deploy": "run", "lease": "lease"}}
        with self.assertRaisesRegex(ac.ConfigError, "only valid"):
            ac.validate_config(candidate)

        candidate = fixture()
        candidate["host-budget"]["max-runs"] = 5
        with self.assertRaisesRegex(ac.ConfigError, "cannot exceed"):
            ac.validate_config(candidate)

    def test_ocr_combinations_and_generator_uniqueness(self):
        candidate = fixture()
        candidate["ocr"] = {"mode": "ci", "provider": "glm", "model": "model",
                             "rule-file": ".opencodereview/rule.json"}
        with self.assertRaisesRegex(ac.ConfigError, "configured together"):
            ac.validate_config(candidate)
        candidate["gitlab-ci"] = "enabled"
        self.assertEqual(ac.validate_config(candidate)["ocr"]["mode"], "ci")

        candidate = fixture()
        candidate["ocr"] = {"mode": "local", "provider": "glm", "model": "<model>",
                             "rule-file": ".opencodereview/rule.json"}
        with self.assertRaisesRegex(ac.ConfigError, "concrete"):
            ac.validate_config(candidate)

        candidate = fixture()
        candidate["verify-policy"]["generated-refresh"] = [
            {"id": "one", "glob": "docs/**", "generator": "one"},
            {"id": "two", "glob": "docs/**", "generator": "two"},
        ]
        with self.assertRaisesRegex(ac.ConfigError, "exactly one generator"):
            ac.validate_config(candidate)
        candidate["verify-policy"]["generated-refresh"] = [
            {"id": "same", "glob": "docs/**", "generator": "one"},
            {"id": "same", "glob": "other/**", "generator": "two"},
        ]
        with self.assertRaisesRegex(ac.ConfigError, "IDs must be unique"):
            ac.validate_config(candidate)
        candidate["verify-policy"]["generated-refresh"] = [
            {"id": "one", "glob": "docs/**", "generator": "same"},
            {"id": "two", "glob": "other/**", "generator": "same"},
        ]
        with self.assertRaisesRegex(ac.ConfigError, "unique generator command"):
            ac.validate_config(candidate)

    def test_dsh_native_session_command_loads_through_strict_schema(self):
        candidate = fixture()
        candidate["dispatch"]["hosts"]["dsh"] = {
            "supervisor-review": {"model": "provider/supervisor", "effort": "high"},
            "development": {
                "default": {"model": "provider/dev", "effort": "medium"},
                "escalated": {"model": "provider/dev", "effort": "high"},
            },
            "native_session_command": "query-native-session --json",
        }
        validated = ac.validate_config(candidate)
        self.assertEqual(validated["dispatch"]["hosts"]["dsh"]["native_session_command"],
                         "query-native-session --json")

    def test_yaml_nested_list_mapping_comments_and_duplicate_rejection(self):
        parsed = ac.parse_yaml_subset("""# comment
items:
  - name: first
    value: 1
    labels: [a, 'b,c', \"d#e\"]
  - name: second
    nested:
      enabled: true
empty: {}
literal: abc#def  # actual comment
quoted: 'it''s # fine'  # comment outside quotes
""")
        self.assertEqual(parsed["items"][0]["labels"], ["a", "b,c", "d#e"])
        self.assertTrue(parsed["items"][1]["nested"]["enabled"])
        self.assertEqual(parsed["literal"], "abc#def")
        self.assertEqual(parsed["quoted"], "it's # fine")
        for bad in ("a: 1\na: 2", "a:\n\tb: 1", "a: [1,,2]", "a: |\n  text",
                    "- not-a-mapping-root", "a:\n  - x: 1\n   y: 2"):
            with self.subTest(bad=bad), self.assertRaises(ac.ConfigError):
                ac.parse_yaml_subset(bad)
    def test_validate_cli(self):
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPTS / "agents_config.py"), "validate", "--config", str(TEMPLATE)],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('"schema-version": 2', result.stdout)

    def test_test_governance_optional_defaults_and_validation(self):
        legacy = ac.validate_config(fixture())
        self.assertEqual(legacy["verify-policy"]["test-governance"]["mode"], "legacy")
        self.assertEqual(legacy["verify-policy"]["test-governance"]["transient-dir"], "tests/transient")

        semantic = fixture()
        semantic["verify-policy"]["test-governance"] = {
            "mode": "semantic-tiered",
            "allow-append-without-review": True,
            "allow-declared-retire": True,
            "require-red-on-append": True,
            "max-new-test-files-per-ticket": 1,
            "transient-dir": "tests/transient",
            "forbid-added-globs": ["tests/*.py"],
            "forbid-added-name-patterns": [r"(^|[_-])issue[-_]?[0-9]+"],
            "quarantine-file": "tests/test_quarantine.yaml",
        }
        validated = ac.validate_config(semantic)
        self.assertEqual(validated["verify-policy"]["test-governance"]["mode"], "semantic-tiered")
        self.assertEqual(validated["verify-policy"]["test-governance"]["quarantine-file"], "tests/test_quarantine.yaml")

        bad_regex = copy.deepcopy(semantic)
        bad_regex["verify-policy"]["test-governance"]["forbid-added-name-patterns"] = ["[unclosed"]
        with self.assertRaisesRegex(ac.ConfigError, "invalid regex"):
            ac.validate_config(bad_regex)

        bad_path = copy.deepcopy(semantic)
        bad_path["verify-policy"]["test-governance"]["transient-dir"] = "../escape"
        with self.assertRaisesRegex(ac.ConfigError, "repository-relative"):
            ac.validate_config(bad_path)

    def test_scope_production_exclude_not_shadowed_and_conflict_even_with_default(self):
        # scope.production-exclude alone must NOT be shadowed by default top-level production-exclude
        # and must stay idempotent under repeated validate_config calls.
        cfg = fixture()
        cfg["verify-policy"]["scope"] = {"mode": "strict", "production-exclude": ["custom/**"]}
        validated = ac.validate_config(cfg)
        self.assertNotIn("production-exclude", validated["verify-policy"])
        self.assertEqual(validated["verify-policy"]["scope"]["production-exclude"], ["custom/**"])
        self.assertEqual(ac.validate_config(validated)["verify-policy"]["scope"]["production-exclude"], ["custom/**"])

        # Setting BOTH top-level production-exclude (even equal to default!) and scope.production-exclude must fail.
        both = fixture()
        both["verify-policy"]["production-exclude"] = list(ac._VERIFY_DEFAULTS["production-exclude"])
        both["verify-policy"]["scope"] = {"mode": "strict", "production-exclude": ["custom/**"]}
        with self.assertRaisesRegex(ac.ConfigError, "cannot both be set"):
            ac.validate_config(both)

    def test_valid_glob_trailing_slash_charclass_and_repository_validation(self):
        # Trailing '/' directory glob allowed; inverted ']a[' and empty '[]'/'[!]' rejected.
        ok = fixture()
        ok["verify-policy"]["deny"] = ["secrets/", "a[0-9]*.key", "b[!0-9].env"]
        self.assertEqual(ac.validate_config(ok)["verify-policy"]["deny"][0], "secrets/")

        for bad_glob in ("]a[", "a[]", "a[!]", "secrets//", "/", "a]b[c"):
            candidate = fixture()
            candidate["verify-policy"]["deny"] = [bad_glob]
            with self.subTest(bad_glob=bad_glob), self.assertRaises(ac.ConfigError):
                ac.validate_config(candidate)

        # ci.repository and pr.repository must be owner/repo (or group/sub/repo), no '..' or missing '/'.
        for bad_repo in ("single-repo", "owner/../repo", "owner/repo/", "/owner/repo",
                         "owner//repo", "owner/./repo", "owner/repo?x=1", "owner/repo#frag"):
            with self.subTest(ci_repo=bad_repo):
                c_ci = fixture()
                c_ci["feature-closeout"]["ci"]["repository"] = bad_repo
                with self.assertRaisesRegex(ac.ConfigError, "owner/repository"):
                    ac.validate_config(c_ci)
            with self.subTest(pr_repo=bad_repo):
                c_pr = fixture()
                c_pr["feature-closeout"] = {
                    "mode": "pr", "ci": None,
                    "pr": {"provider": "gitea", "base-url": "https://git.example.com", "repository": bad_repo},
                }
                with self.assertRaisesRegex(ac.ConfigError, "owner/repository"):
                    ac.validate_config(c_pr)

        # Nested GitLab group/subgroup/project remains valid.
        ok_nested = fixture()
        ok_nested["feature-closeout"]["ci"]["repository"] = "org/sub-group/project"
        self.assertEqual(ac.validate_config(ok_nested)["feature-closeout"]["ci"]["repository"], "org/sub-group/project")


if __name__ == "__main__":
    unittest.main()
