#!/usr/bin/env python3
"""Manifest-linked generation GC, budgets, and protected salvage collection."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timezone

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
import artifact_gc as gc


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ArtifactGCTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True, capture_output=True)
        (self.root / "dev").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def manifest(self, generation, status, supersedes=None, artifact=True, subject="mod/slug#issue-001"):
        directory = self.root / "dev" / "features" / "mod" / "slug" / "impl" / "issue-001" / "raw" / generation
        directory.mkdir(parents=True, exist_ok=True)
        artifacts = []
        files = {
            "capture.txt": ("screenshot", generation + "\n"),
            "verification-implementer.json": ("verification", '{"generation": "%s"}\n' % generation),
            "evidence-issue-001.md": ("evidence", "evidence %s\n" % generation),
            "raw/run.log": ("raw", "log %s\n" % generation),
        }
        if artifact:
            for name, (kind, content) in files.items():
                path = directory / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                artifacts.append({"path": name, "kind": kind,
                                  "sha256": sha(path), "size": path.stat().st_size})
        document = {"schema": gc.SCHEMA, "subject": subject, "generation": generation,
                    "candidate_tree": hashlib.sha1(("tree-" + generation).encode()).hexdigest(),
                    "status": status, "artifacts": artifacts}
        if supersedes:
            document["supersedes"] = supersedes
        path = directory / gc.MANIFEST_NAME
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def test_only_older_than_current_and_last_success_is_collected(self):
        self.manifest("g1", "superseded")
        self.manifest("g2", "superseded", "g1")
        self.manifest("g3", "current", "g2")
        preview = gc.authorize_gc(gc.preview(self.root))
        import json_schema
        for record in gc.discover_generations(self.root):
            self.assertEqual(json_schema.load_validate(SCRIPT_DIR.parent / "references/artifact-generation.schema.json", record["manifest"]), [])
        self.assertEqual({item["generation"] for item in preview["candidates"]}, {"g1"})
        result = gc.apply_gc(preview)
        self.assertTrue(result["ok"], result)
        self.assertFalse((self.root / "dev/features/mod/slug/impl/issue-001/raw/g1/capture.txt").exists())
        self.assertTrue((self.root / "dev/features/mod/slug/impl/issue-001/raw/g2/capture.txt").is_file())
        self.assertTrue((self.root / "dev/features/mod/slug/impl/issue-001/raw/g3/capture.txt").is_file())
        tombstone = gc.load_manifest(self.root / "dev/features/mod/slug/impl/issue-001/raw/g1" / gc.MANIFEST_NAME)
        self.assertEqual(tombstone["artifacts"], [])

    def test_continuous_full_run_generations_gc_without_impl_root_manifest(self):
        impl = self.root / "dev/features/mod/slug/impl/issue-001"
        self.manifest("g1", "superseded")
        self.manifest("g2", "superseded", "g1")
        self.manifest("g3", "current", "g2")
        for retired, previous, current in (("g1", "g3", "g4"), ("g2", "g4", "g5")):
            plan = gc.authorize_gc(gc.preview(impl))
            self.assertTrue(all(item["generation"] == retired for item in plan["candidates"]), plan)
            result = gc.apply_gc(plan)
            self.assertTrue(result["ok"], result)
            for name in ("capture.txt", "verification-implementer.json", "evidence-issue-001.md", "raw/run.log"):
                self.assertFalse((impl / "raw" / retired / name).exists())
            previous_manifest = impl / "raw" / previous / gc.MANIFEST_NAME
            document = json.loads(previous_manifest.read_text())
            document["status"] = "superseded"
            previous_manifest.write_text(json.dumps(document))
            self.manifest(current, "current", previous)
            records = gc.discover_generations(impl)
            self.assertEqual([r["manifest"]["generation"] for r in records
                              if r["manifest"]["status"] == "current"], [current])
            self.assertFalse((impl / gc.MANIFEST_NAME).exists())
        # Every retired manifest remains as an empty tombstone, so later chains
        # remain provable without keeping self-contained evidence/log payloads.
        for generation in ("g1", "g2"):
            self.assertEqual(gc.load_manifest(impl / "raw" / generation / gc.MANIFEST_NAME)["artifacts"], [])

    def test_no_manifest_or_broken_chain_never_uses_mtime(self):
        old = self.root / "old.log"
        old.write_text("old")
        os.utime(old, (1, 1))
        self.assertEqual(gc.preview(self.root)["candidates"], [])
        self.manifest("g1", "superseded")
        self.manifest("g2", "current", "missing-generation")
        plan = gc.preview(self.root)
        self.assertEqual(plan["candidates"], [])
        self.assertTrue(plan["warnings"])

    def test_reference_switch_and_running_active_artifacts_are_protected(self):
        self.manifest("g1", "superseded")
        self.manifest("g2", "superseded", "g1")
        current = self.manifest("g3", "current", "g2")
        plan = gc.preview(self.root, references={"mod/slug#issue-001": "g2"})
        self.assertEqual(plan["candidates"], [])
        running = self.manifest("g4", "running", None)
        # A running generation has no collectible status even if it is old.
        self.assertIn(str(running.resolve()), gc.preview(self.root)["protected"])

    def test_apply_requires_confirmation_and_rehashes(self):
        self.manifest("g1", "superseded")
        self.manifest("g2", "superseded", "g1")
        self.manifest("g3", "current", "g2")
        raw = gc.preview(self.root)
        with self.assertRaises(gc.ArtifactGCError):
            gc.apply_gc(raw)
        authorized = gc.authorize_gc(raw)
        target = Path(authorized["candidates"][0]["abs"])
        target.write_text("changed")
        with self.assertRaises(gc.ArtifactGCError):
            gc.apply_gc(authorized)
        self.assertTrue(target.is_file())

    def test_salvage_staging_active_and_unique_recovery_are_protected(self):
        salvage = self.root / "dev" / ".salvage"
        staging = salvage / ".staging" / "op"
        staging.mkdir(parents=True)
        unique = salvage / "issue-001-op"
        unique.mkdir()
        (unique / "_manifest.json").write_text(json.dumps({
            "operation_id": "op", "created_at": "2020-01-01T00:00:00Z",
            "branch": "feat/deleted", "branch_patch": {"file": "branch.patch"}}))
        expired = salvage / "issue-002-old"
        expired.mkdir()
        (expired / "x.txt").write_text("x")
        (expired / "_manifest.json").write_text(json.dumps({
            "operation_id": "old", "created_at": "2020-01-01T00:00:00Z"}))
        preview = gc.authorize_gc(gc.preview_salvage(self.root, retention_days=30))
        self.assertEqual([Path(item["path"]).name for item in preview["candidates"]], ["issue-002-old"])
        result = gc.apply_gc(preview)
        self.assertTrue(result["ok"], result)
        self.assertFalse(expired.exists())
        self.assertTrue(staging.exists())
        self.assertTrue(unique.exists())

    def test_salvage_protects_uncommitted_patch_on_existing_branch_and_rewritten_branch_patch(self):
        def git(*args):
            return subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True, text=True)

        git("config", "user.email", "test@example.com")
        git("config", "user.name", "test")
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        git("add", "base.txt")
        git("commit", "-q", "-m", "base")

        # Branch with commit H1 (will be rewritten/rebased)
        git("checkout", "-q", "-b", "feat/rewritten")
        (self.root / "v1.txt").write_text("v1\n", encoding="utf-8")
        git("add", "v1.txt")
        git("commit", "-q", "-m", "v1")
        old_head = git("rev-parse", "HEAD").stdout.strip()
        git("checkout", "-q", "main")
        # Rewrite feat/rewritten to a diverged commit that does NOT descend from old_head
        git("checkout", "-q", "-B", "feat/rewritten", "main")
        (self.root / "v2.txt").write_text("v2\n", encoding="utf-8")
        git("add", "v2.txt")
        git("commit", "-q", "-m", "v2")

        # Branch whose original commit IS still an ancestor of refs/heads/feat/intact
        git("checkout", "-q", "-b", "feat/intact", "main")
        (self.root / "ok.txt").write_text("ok\n", encoding="utf-8")
        git("add", "ok.txt")
        git("commit", "-q", "-m", "ok")
        intact_head = git("rev-parse", "HEAD").stdout.strip()
        git("checkout", "-q", "main")

        salvage = self.root / "dev" / ".salvage"
        # 1) uncommitted_patch on an existing branch MUST stay protected
        uncommitted = salvage / "issue-001-uncommitted"
        uncommitted.mkdir(parents=True)
        (uncommitted / "uncommitted.patch").write_text("diff --git a/a b/a\n+edit\n", encoding="utf-8")
        (uncommitted / "_manifest.json").write_text(json.dumps({
            "operation_id": "op-uncommitted", "created_at": "2020-01-01T00:00:00Z",
            "branch": "feat/intact", "uncommitted_patch": True,
        }), encoding="utf-8")

        # 2) branch_patch whose head is NO LONGER an ancestor of rewritten branch MUST stay protected
        rewritten = salvage / "issue-002-rewritten"
        rewritten.mkdir(parents=True)
        (rewritten / "branch.patch").write_text("diff --git a/v1.txt b/v1.txt\n+v1\n", encoding="utf-8")
        (rewritten / "_manifest.json").write_text(json.dumps({
            "operation_id": "op-rewritten", "created_at": "2020-01-01T00:00:00Z",
            "branch": "feat/rewritten", "branch_patch": {"head": old_head, "file": "branch.patch"},
        }), encoding="utf-8")

        # 3) branch_patch whose head IS still an ancestor of intact branch can be collected once expired
        intact = salvage / "issue-003-intact"
        intact.mkdir(parents=True)
        (intact / "branch.patch").write_text("diff --git a/ok.txt b/ok.txt\n+ok\n", encoding="utf-8")
        (intact / "_manifest.json").write_text(json.dumps({
            "operation_id": "op-intact", "created_at": "2020-01-01T00:00:00Z",
            "branch": "feat/intact", "branch_patch": {"head": intact_head, "file": "branch.patch"},
        }), encoding="utf-8")

        preview = gc.preview_salvage(self.root, retention_days=30)
        candidate_names = [Path(item["path"]).name for item in preview["candidates"]]
        protected_names = [Path(item).name for item in preview["protected"]]
        self.assertEqual(candidate_names, ["issue-003-intact"])
        self.assertIn("issue-001-uncommitted", protected_names)
        self.assertIn("issue-002-rewritten", protected_names)

    def test_list_references_preserve_all_referenced_generations_with_boundary_matching(self):
        self.manifest("g1", "superseded")
        self.manifest("g2", "superseded", "g1")
        self.manifest("g3", "superseded", "g2")
        self.manifest("g4", "current", "g3")

        # 1) Ref pinned to g2 alongside a log mentioning g4(current) MUST NOT overwrite g2
        ref_g2 = self.root / "ref_pinned_g2.md"
        ref_g2.write_text("Active pin: raw/g2/capture.txt\n", encoding="utf-8")
        ref_g4 = self.root / "ref_log_g4.md"
        ref_g4.write_text("Latest generation: g4\n", encoding="utf-8")
        plan = gc.authorize_gc(gc.preview_generations(self.root, references=[ref_g2, ref_g4]))
        self.assertEqual({item["generation"] for item in plan["candidates"]}, {"g1"})
        res = gc.apply_gc(plan)
        self.assertTrue(res["ok"], res)
        self.assertTrue((self.root / "dev/features/mod/slug/impl/issue-001/raw/g2/capture.txt").is_file())
        self.assertFalse((self.root / "dev/features/mod/slug/impl/issue-001/raw/g1/capture.txt").exists())

        # 2) Boundary matching: mentioning g10 must NOT falsely protect g1
        self.manifest("g1", "superseded")
        ref_g10 = self.root / "ref_g10.md"
        ref_g10.write_text("Notes on g10 and g4 only\n", encoding="utf-8")
        plan2 = gc.preview_generations(self.root, references=[ref_g10])
        self.assertEqual({item["generation"] for item in plan2["candidates"]}, {"g1", "g2"})

        # 3) If current is not referenced at all, protect every generation with warning
        plan3 = gc.preview_generations(self.root, references=[ref_g2])
        self.assertEqual(plan3["candidates"], [])
        self.assertTrue(plan3["warnings"])

    def test_apply_gc_rejects_path_traversal_operation_id(self):
        escape_base = Path(self.tmp.name) / "escape-op"
        for bad_id in ("../escape-op", str(escape_base), "a/b"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(gc.ArtifactGCError) as ctx:
                    gc.apply_gc(self.root, operation_id=bad_id, confirm="a" * 64)
                self.assertEqual(ctx.exception.code, "invalid-operation")
        self.assertFalse((Path(self.tmp.name) / "escape-op.json.apply.lock").exists())

    def test_salvage_missing_dir_and_cli_salvage_preview_apply(self):
        # 1) Missing dev/.salvage: authorize_gc + apply_gc agree on journal dir and succeed
        plan = gc.authorize_gc(gc.preview_salvage(self.root, retention_days=30))
        self.assertEqual(plan["repo"], str(self.root.resolve()))
        self.assertNotIn(".salvage", plan["journal"])
        self.assertFalse((self.root / "dev" / ".salvage").exists())
        res = gc.apply_gc(plan)
        self.assertTrue(res["ok"], res)

        # 2) CLI salvage-preview returns operation_id/confirm usable directly by CLI apply
        expired = self.root / "dev" / ".salvage" / "issue-009-old"
        expired.mkdir(parents=True)
        (expired / "a.txt").write_text("stale\n", encoding="utf-8")
        (expired / "_manifest.json").write_text(json.dumps({
            "operation_id": "op-old", "created_at": "2020-01-01T00:00:00Z",
        }), encoding="utf-8")
        script = str(SCRIPT_DIR / "artifact_gc.py")
        prev_proc = subprocess.run(
            [sys.executable, "-IB", script, "salvage-preview", "--repo", str(self.root), "--retention-days", "30"],
            capture_output=True, text=True, check=True,
        )
        prev_data = json.loads(prev_proc.stdout)
        self.assertTrue(prev_data.get("operation_id"))
        self.assertTrue(prev_data.get("confirm"))
        self.assertEqual([Path(c["path"]).name for c in prev_data["candidates"]], ["issue-009-old"])

        apply_proc = subprocess.run(
            [sys.executable, "-IB", script, "apply", "--root", str(self.root),
             "--operation-id", prev_data["operation_id"], "--confirm", prev_data["confirm"]],
            capture_output=True, text=True, check=True,
        )
        apply_data = json.loads(apply_proc.stdout)
        self.assertTrue(apply_data["ok"], apply_data)
        self.assertFalse(expired.exists())

    def authorized_generation(self):
        self.manifest("g1", "superseded")
        self.manifest("g2", "superseded", "g1")
        self.manifest("g3", "current", "g2")
        return gc.authorize_gc(gc.preview(self.root))

    def test_running_gc_recovers_after_unlink_without_new_preview(self):
        plan = self.authorized_generation()
        target = Path(plan["candidates"][0]["abs"])
        original = Path.unlink
        def crash(path, *args, **kwargs):
            original(path, *args, **kwargs)
            if Path(path) == target:
                raise OSError("crash after unlink")
        with mock.patch.object(Path, "unlink", autospec=True, side_effect=crash):
            with self.assertRaises(OSError):
                gc.apply_gc(plan)
        with mock.patch.object(gc, "preview_generations", side_effect=AssertionError("must not preview")):
            result = gc.apply_gc(plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["operation_id"], plan["operation_id"])
        self.assertFalse(target.exists())

    def test_running_gc_recovers_after_manifest_update(self):
        plan = self.authorized_generation()
        manifest_path = Path(plan["candidates"][0]["manifest_path"])
        original = gc.atomic_json_write
        def crash(path, value, *args, **kwargs):
            original(path, value, *args, **kwargs)
            if Path(path) == manifest_path:
                raise OSError("crash after manifest write")
        with mock.patch.object(gc, "atomic_json_write", side_effect=crash):
            with self.assertRaises(OSError):
                gc.apply_gc(plan)
        with mock.patch.object(gc, "preview_generations", side_effect=AssertionError("must not preview")):
            result = gc.apply_gc(plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(gc.load_manifest(manifest_path)["artifacts"], [])

    def test_running_salvage_gc_recovers_after_directory_delete(self):
        salvage = self.root / "dev" / ".salvage" / "old"
        salvage.mkdir(parents=True)
        (salvage / "x").write_text("x")
        (salvage / "_manifest.json").write_text(json.dumps({
            "operation_id": "old", "created_at": "2020-01-01T00:00:00Z"}))
        plan = gc.authorize_gc(gc.preview_salvage(self.root, retention_days=30))
        original = gc.shutil.rmtree
        def crash(path, *args, **kwargs):
            original(path, *args, **kwargs)
            raise OSError("crash after rmtree")
        with mock.patch.object(gc.shutil, "rmtree", side_effect=crash):
            with self.assertRaises(OSError):
                gc.apply_gc(plan)
        with mock.patch.object(gc, "preview_salvage", side_effect=AssertionError("must not preview")):
            result = gc.apply_gc(plan)
        self.assertTrue(result["ok"], result)
        self.assertFalse(salvage.exists())

    def test_budget_stats_are_reusable(self):
        impl = self.root / "impl"; impl.mkdir()
        (impl / "a.txt").write_bytes(b"1234")
        result = gc.measure_budget([impl], {"impl-dir-max-mb": 1})
        self.assertEqual(result["bytes"], 4)
        self.assertTrue(result["ok"])
        result = gc.measure_budget([impl], {"impl-dir-max-mb": 0})
        self.assertFalse(result["ok"])

    def test_generation_schema_is_valid_json(self):
        for name in ("artifact-generation.schema.json", "cleanup-operation.schema.json", "integration-runtime.schema.json"):
            value = json.loads((SCRIPT_DIR.parent / "references" / name).read_text())
            self.assertEqual(value["type"], "object")

    def test_discover_skips_heavy_dirs_streaming_budget_and_tombstone_mode_0644(self):
        # 1) discover_generations skips node_modules and .worktrees
        for skipped in ("node_modules/pkg", ".worktrees/wt1"):
            d = self.root / skipped
            d.mkdir(parents=True)
            (d / gc.MANIFEST_NAME).write_text("{corrupt-json-must-not-be-read", encoding="utf-8")
        self.manifest("g1", "superseded")
        self.manifest("g2", "superseded", "g1")
        self.manifest("g3", "current", "g2")
        records = gc.discover_generations(self.root)
        self.assertEqual({r["manifest"]["generation"] for r in records}, {"g1", "g2", "g3"})

        # 2) measure_budget streams line counts (binary-safe) and caches across multiple *-lines limits
        bdir = self.root / "budget_dir"
        bdir.mkdir()
        (bdir / "text.txt").write_bytes(b"line1\nline2\nline3")  # 3 lines (no trailing LF)
        (bdir / "bin.dat").write_bytes(b"\x89PNG\r\n\xff\xfe\n")  # 2 lines
        with mock.patch.object(gc, "_count_lines_stream", wraps=gc._count_lines_stream) as spy_lines:
            res = gc.measure_budget([bdir], {"soft-lines": 4, "hard-lines": 5})
        self.assertEqual(spy_lines.call_count, 2)  # 2 files counted ONCE across 2 limits
        self.assertTrue(res["over_budget"]["soft-lines"])
        self.assertFalse(res["over_budget"]["hard-lines"])

        # 3) apply_gc preserves 0o644 on tombstone manifest and avoids redundant 3rd hash pass
        plan = gc.authorize_gc(gc.preview(self.root))
        tombstone_path = Path(plan["candidates"][0]["manifest_path"])
        with mock.patch.object(gc, "_sha256", wraps=gc._sha256) as spy_sha:
            applied = gc.apply_gc(plan)
        self.assertTrue(applied["ok"], applied)
        # 4 candidate files hashed ONCE (during _current_gc_plan under lock), reused during unlink
        self.assertEqual(spy_sha.call_count, len(plan["candidates"]))
        self.assertEqual(tombstone_path.stat().st_mode & 0o777, 0o644)


if __name__ == "__main__":
    unittest.main()
