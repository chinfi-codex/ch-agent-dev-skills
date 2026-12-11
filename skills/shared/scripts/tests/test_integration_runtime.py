#!/usr/bin/env python3
"""Configured verify-instance lease and dev-service lifecycle tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
import integration_runtime as runtime


class IntegrationRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.feature = self.repo / "dev/features/mod/slug"
        self.worktree = self.repo / ".worktrees/integration-slug"
        self.worktree.mkdir(parents=True)
        self.feature.mkdir(parents=True)
        (self.repo / "dev/agents-config.md").write_text("""```yaml
schema-version: 2
tracker: local
main-branch: main
repo-level: C
quality-gate: {fast: 'true'}
host-budget: {total: 2, max-runs: 1, queue-timeout: 30}
verify-policy:
  ticket-max-files: 10
  ticket-max-loc: 400
  deny: []
  test-change: []
  generated-refresh: []
  base-freeze: true
  attribution: two-sided
  gate-scope: {categories-file: null, non-gating: [], env-skip: true}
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
feature-closeout:
  mode: local-human
  verify-instance:
    name: test
    deploy: "true"
    lease: .agent-dev/verify-lease.json
integration-runtime:
  runtime-dir: .agent-dev/runtime
  ready-timeout-seconds: 2
  stop-timeout-seconds: 2
  lease-timeout-seconds: 3600
  dev-service:
    start: "exec python3 -c 'import time; time.sleep(30)'"
    ready: "true"
    stop: "kill \\"$AGENT_DEV_SERVICE_PID\\""
    status: "kill -0 \\"$AGENT_DEV_SERVICE_PID\\""
```
""", encoding="utf-8")
        self.candidate = "a" * 40

    def tearDown(self):
        try:
            state = runtime.resource_state(self.repo, feature_dir=self.feature)
            for service in state["services"]:
                if service.get("state") != "stopped" and service.get("pid"):
                    try:
                        os.kill(int(service["pid"]), 15)
                    except OSError:
                        pass
        except Exception:
            pass
        self.tmp.cleanup()

    def binding(self, **kwargs):
        return dict(repo=self.repo, feature_dir=self.feature, round=None,
                    candidate=self.candidate, worktree=self.worktree,
                    log_generation="generation-1", **kwargs)

    def test_lease_acquire_heartbeat_release_idempotent_and_bound(self):
        lease = runtime.acquire_lease(**self.binding())
        import json_schema
        self.assertEqual(json_schema.load_validate(SCRIPT_DIR.parent / "references/integration-runtime.schema.json", lease), [])
        self.assertEqual(lease["candidate"], self.candidate)
        self.assertEqual(lease["worktree"], str(self.worktree.resolve()))
        heartbeat = runtime.heartbeat_lease(self.repo, lease["lease_id"], self.candidate)
        self.assertEqual(heartbeat["revision"], 2)
        with self.assertRaises(runtime.RuntimeFailure):
            runtime.heartbeat_lease(self.repo, lease["lease_id"], "b" * 40)
        released = runtime.release_lease(self.repo, lease["lease_id"], self.candidate)
        self.assertFalse(released["idempotent"])
        again = runtime.release_lease(self.repo, lease["lease_id"], self.candidate)
        self.assertTrue(again["idempotent"])
        with self.assertRaises(runtime.RuntimeFailure):
            runtime.release_lease(self.repo, "wrong", self.candidate)

    def test_only_one_live_lease(self):
        lease = runtime.acquire_lease(**self.binding())
        with self.assertRaises(runtime.RuntimeFailure):
            runtime.acquire_lease(**self.binding())
        runtime.release_lease(self.repo, lease["lease_id"], self.candidate)
        replacement = runtime.acquire_lease(**self.binding())
        self.assertNotEqual(lease["lease_id"], replacement["lease_id"])

    def test_no_dev_service_config_fails_unknown_not_npm_guess(self):
        config = {"integration-runtime": {"runtime-dir": ".agent-dev/runtime"}}
        with self.assertRaisesRegex(runtime.RuntimeFailure, "unknown"):
            runtime.start_service(**self.binding(), config=config)

    def test_service_start_ready_status_stop_idempotent(self):
        service = runtime.start_service(**self.binding())
        self.assertEqual(service["state"], "ready")
        status = runtime.status_service(self.repo, service["service_id"], self.candidate)
        self.assertTrue(status["running"])
        with self.assertRaises(runtime.RuntimeFailure):
            runtime.stop_service(self.repo, service["service_id"], "b" * 40)
        stopped = runtime.stop_service(self.repo, service["service_id"], self.candidate)
        self.assertFalse(stopped["running"])
        again = runtime.stop_service(self.repo, service["service_id"], self.candidate)
        self.assertTrue(again["idempotent"])
        self.assertEqual(runtime.status_service(self.repo, service["service_id"], self.candidate)["running"], False)

    def test_quiesce_stops_service_before_releasing_lease(self):
        service = runtime.start_service(**self.binding())
        lease = runtime.acquire_lease(**self.binding())
        result = runtime.quiesce_feature(self.repo, self.feature, self.candidate)
        self.assertEqual(result["blockers"], [])
        self.assertEqual(result["stopped"], [service["service_id"]])
        self.assertEqual(result["released"], [lease["lease_id"]])
        state = runtime.resource_state(self.repo, feature_dir=self.feature)
        self.assertEqual(state["blockers"], [])

    def test_cross_machine_cas_or_stop_is_unprovable_and_preserved(self):
        lease = runtime.acquire_lease(**self.binding())
        path = self.repo / ".agent-dev/verify-lease.json"
        value = json.loads(path.read_text())
        value["machine_id"] = "another-machine"
        path.write_text(json.dumps(value))
        with self.assertRaisesRegex(runtime.RuntimeFailure, "跨机器"):
            runtime.release_lease(self.repo, lease["lease_id"], self.candidate)
        self.assertIsNone(json.loads(path.read_text())["released_at"])

    def test_stop_command_runs_once_across_crash_and_runtime_reconcile(self):
        service = runtime.start_service(**self.binding())
        stop_command = runtime._service_commands(self.repo)["stop"]
        calls = []
        original = runtime._run
        def crash(command, record, *args, **kwargs):
            result = original(command, record, *args, **kwargs)
            if command == stop_command:
                calls.append(1)
                raise runtime.RuntimeFailure("crash after stop command")
            return result
        with mock.patch.object(runtime, "_run", side_effect=crash):
            with self.assertRaises(runtime.RuntimeFailure):
                runtime.stop_service(self.repo, service["service_id"], self.candidate)
        path = runtime._service_path(self.repo, service["service_id"])
        self.assertEqual(json.loads(path.read_text())["state"], "stopping")
        result = runtime.reconcile(self.repo, service["service_id"], self.candidate, apply=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(len(calls), 1)
        self.assertEqual(json.loads(path.read_text())["state"], "stopped")

    def test_concurrent_stop_is_serialized_and_executes_once(self):
        service = runtime.start_service(**self.binding())
        stop_command = runtime._service_commands(self.repo)["stop"]
        calls = []
        original = runtime._run
        lock = threading.Lock()
        def counted(command, record, *args, **kwargs):
            if command == stop_command:
                with lock:
                    calls.append(1)
            return original(command, record, *args, **kwargs)
        results = []
        with mock.patch.object(runtime, "_run", side_effect=counted):
            workers = [threading.Thread(target=lambda: results.append(
                runtime.stop_service(self.repo, service["service_id"], self.candidate))) for _ in range(2)]
            for worker in workers: worker.start()
            for worker in workers: worker.join(10)
        self.assertEqual(len(results), 2)
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(item["state"] == "stopped" for item in results))

    def test_records_bind_candidate_worktree_and_log_generation(self):
        service = runtime.start_service(**self.binding())
        path = runtime._service_path(self.repo, service["service_id"])
        record = json.loads(path.read_text())
        import json_schema
        self.assertEqual(json_schema.load_validate(SCRIPT_DIR.parent / "references/integration-runtime.schema.json", record), [])
        self.assertEqual(record["candidate"], self.candidate)
        self.assertEqual(record["log_generation"], "generation-1")
        self.assertEqual(record["worktree"], str(self.worktree.resolve()))
        runtime.stop_service(self.repo, service["service_id"], self.candidate)

    def test_resource_state_distinguishes_unconfigured_vs_corrupted_lease(self):
        no_instance_cfg = runtime._load_config(self.repo)
        no_instance_cfg["feature-closeout"]["verify-instance"] = None
        state = runtime.resource_state(self.repo, feature_dir=self.feature, config=no_instance_cfg)
        self.assertEqual(state["status"], "available")
        self.assertEqual(state["blockers"], [])

        lease_path = self.repo / ".agent-dev/verify-lease.json"
        lease_path.parent.mkdir(parents=True, exist_ok=True)
        lease_path.write_text("{corrupt-json", encoding="utf-8")
        with self.assertRaisesRegex(runtime.RuntimeFailure, "损坏"):
            runtime.resource_state(self.repo, feature_dir=self.feature)

        lease_path.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(runtime.RuntimeFailure, "必须是对象"):
            runtime.resource_state(self.repo, feature_dir=self.feature)

    def test_stop_service_invalid_config_does_not_wedge_stopping_state(self):
        service = runtime.start_service(**self.binding())
        path = runtime._service_path(self.repo, service["service_id"])
        bad_cfg = runtime._load_config(self.repo)
        bad_cfg["integration-runtime"]["dev-service"]["stop"] = ""
        with self.assertRaisesRegex(runtime.RuntimeFailure, "缺少配置：stop"):
            runtime.stop_service(self.repo, service["service_id"], self.candidate, config=bad_cfg)
        persisted = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["state"], "ready")
        self.assertNotIn("stop_started_at", persisted)

        # Once config is valid again, stop_service executes stop cleanly and transitions to stopped.
        stopped = runtime.stop_service(self.repo, service["service_id"], self.candidate)
        self.assertEqual(stopped["state"], "stopped")
        self.assertFalse(stopped["running"])
        self.assertFalse(stopped["idempotent"])

    def test_binding_round_validation_lease_dedup_ready_clamp_and_error_path_lock(self):
        # 1. Non-string truthy round values (e.g. int/bool) are rejected by _binding.
        with self.assertRaisesRegex(runtime.RuntimeFailure, "round"):
            runtime._binding(self.repo, self.feature, 123, self.candidate, self.worktree, "gen-1")
        with self.assertRaisesRegex(runtime.RuntimeFailure, "round"):
            runtime._binding(self.repo, self.feature, True, self.candidate, self.worktree, "gen-1")
        self.assertEqual(runtime._binding(self.repo, self.feature, "r1", self.candidate, self.worktree, "gen-1")["round"], "r1")

        # 2. Lease located inside runtime-dir/leases/ is not double-counted in resource_state/reconcile.
        cfg = runtime._load_config(self.repo)
        cfg["feature-closeout"]["verify-instance"]["lease"] = ".agent-dev/runtime/leases/verify-lease.json"
        lease = runtime.acquire_lease(**self.binding(), config=cfg)
        state = runtime.resource_state(self.repo, feature_dir=self.feature, config=cfg)
        self.assertEqual(len(state["leases"]), 1)
        self.assertEqual(len(state["blockers"]), 1)
        runtime.release_lease(self.repo, lease["lease_id"], self.candidate, config=cfg)

        # 3. start_service error path holds lock and does not overwrite concurrent "stopped" state,
        #    and ready timeout is clamped to remaining deadline.
        observed_timeouts = []
        original_run = runtime._run
        def fake_ready_fail(cmd, rec, timeout=30):
            observed_timeouts.append(timeout)
            # Simulate concurrent stop_service writing state="stopped" before start_service's except runs.
            svc_path = runtime._service_path(self.repo, rec["service_id"])
            with runtime._service_lock(svc_path):
                cur = runtime._read(svc_path, rec)
                cur["state"] = "stopped"
                cur["revision"] = int(cur.get("revision") or 1) + 1
                runtime.atomic_json_write(svc_path, cur)
            raise runtime.RuntimeFailure("ready failed")
        cfg_short = runtime._load_config(self.repo)
        cfg_short["integration-runtime"]["ready-timeout-seconds"] = 1
        with mock.patch.object(runtime, "_run", side_effect=fake_ready_fail):
            with self.assertRaisesRegex(runtime.RuntimeFailure, "ready failed"):
                runtime.start_service(**self.binding(), config=cfg_short)
        self.assertTrue(observed_timeouts and observed_timeouts[0] <= 1.0, observed_timeouts)
        services = runtime.resource_state(self.repo, feature_dir=self.feature, config=cfg_short)["services"]
        self.assertEqual(len(services), 1)
        self.assertEqual(services[0]["state"], "stopped")


if __name__ == "__main__":
    unittest.main()
