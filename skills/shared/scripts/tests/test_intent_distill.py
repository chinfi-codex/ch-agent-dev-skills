import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import intent_distill as idist  # noqa: E402


def _run(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = idist.main(list(argv))
    return rc, buf.getvalue()


class IntentDistillTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "fake_home"
        self.home.mkdir()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], check=True)
        self.old_env = os.environ.get("SESSION_RECALL_HOME")
        os.environ["SESSION_RECALL_HOME"] = str(self.home)

    def tearDown(self):
        if self.old_env is None:
            os.environ.pop("SESSION_RECALL_HOME", None)
        else:
            os.environ["SESSION_RECALL_HOME"] = self.old_env
        self.tmp.cleanup()

    def _write_codex(self, name: str, sid: str, text: str):
        path = self.home / ".codex" / "sessions" / "2026" / "12" / "09" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {"type": "session_meta", "payload": {"id": sid, "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": text}},
        ]
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        return path

    def test_collect_ranks_high_signal_and_watermark_deduplicates(self):
        self._write_codex("r1.jsonl", "s-low", "帮我看一下 README 里的拼写错误")
        self._write_codex("r2.jsonl", "s-high", "确认废弃 session_title，架构原则上不做外部平台接入")

        # Create an over-budget PROJECT-INTENT.md to verify budget warning
        doc = self.repo / "docs" / "PROJECT-INTENT.md"
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text("\n".join(f"line {i}" for i in range(210)) + "\n", encoding="utf-8")

        rc, out = _run("collect", "--repo", str(self.repo), "--since", "all", "--json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["needs_distill"])
        self.assertEqual(data["total_delta"], 2)
        self.assertEqual(data["high_signal_count"], 1)
        self.assertTrue(data["intent_doc"]["over_budget"])
        # High-signal session ranked first
        self.assertEqual(data["candidates"][0]["ref"], "codex:s-high")
        self.assertIn("lifecycle", data["candidates"][0]["signal_categories"])
        self.assertIn("non_goal", data["candidates"][0]["signal_categories"])

        # Commit watermark for both sessions
        refs = [f"{c['ref']}={c['updated_ts']}" for c in data["candidates"]]
        rc, out = _run(
            "commit-state",
            "--repo",
            str(self.repo),
            "--ref",
            refs[0],
            "--ref",
            refs[1],
            "--proposal",
            ".local/intent-proposals/proposal-2026-12-09.md",
            "--json",
        )
        self.assertEqual(rc, 0)
        committed = json.loads(out)
        self.assertTrue(committed["ok"])
        self.assertEqual(committed["state"]["last_proposal"], ".local/intent-proposals/proposal-2026-12-09.md")

        # Second collect sees 0 delta
        rc, out = _run("collect", "--repo", str(self.repo), "--json")
        self.assertEqual(rc, 0)
        data2 = json.loads(out)
        self.assertFalse(data2["needs_distill"])
        self.assertEqual(data2["total_delta"], 0)

        # Appending a new turn updates mtime -> session resurfaces in delta
        s2_path = self._write_codex("r2.jsonl", "s-high", "再补充一条原则：以后禁止直接写 ARCHITECTURE.md 规划内容")
        os.utime(s2_path, (s2_path.stat().st_atime + 120, s2_path.stat().st_mtime + 120))
        rc, out = _run("collect", "--repo", str(self.repo), "--json")
        self.assertEqual(rc, 0)
        data3 = json.loads(out)
        self.assertTrue(data3["needs_distill"])
        self.assertEqual([c["ref"] for c in data3["candidates"]], ["codex:s-high"])

    def test_watermark_preserves_unreturned_sessions_beyond_limit(self):
        import time

        base_t = time.time() - 600
        for i in range(12):
            p = self._write_codex(f"r{i:02d}.jsonl", f"s{i:02d}", f"架构原则 decision {i}")
            os.utime(p, (base_t + i, base_t + i))

        rc, out = _run("collect", "--repo", str(self.repo), "--since", "all", "--limit", "10", "--json")
        self.assertEqual(rc, 0)
        c1 = json.loads(out)
        self.assertEqual(c1["total_delta"], 12)
        self.assertEqual(len(c1["candidates"]), 10)
        self.assertTrue(c1["has_more"])
        self.assertLess(c1["watermark_ts"], c1["collected_at_ts"])

        argv = ["commit-state", "--repo", str(self.repo), "--watermark-ts", str(c1["watermark_ts"]), "--json"]
        for cand in c1["candidates"]:
            argv += ["--ref", "%s=%s" % (cand["ref"], cand["updated_ts"])]
        rc, out = _run(*argv)
        self.assertEqual(rc, 0)
        self.assertTrue((self.repo / ".local" / "intent-distill-state.json.lock").exists())

        # Second collect MUST still return the 2 previously unreturned sessions
        rc, out = _run("collect", "--repo", str(self.repo), "--limit", "10", "--json")
        self.assertEqual(rc, 0)
        c2 = json.loads(out)
        self.assertEqual(c2["total_delta"], 2)
        self.assertFalse(c2["has_more"])
        self.assertEqual({cand["ref"] for cand in c2["candidates"]}, {"codex:s00", "codex:s01"})

        argv2 = ["commit-state", "--repo", str(self.repo), "--watermark-ts", str(c2["watermark_ts"]), "--json"]
        for cand in c2["candidates"]:
            argv2 += ["--ref", "%s=%s" % (cand["ref"], cand["updated_ts"])]
        rc, _ = _run(*argv2)
        self.assertEqual(rc, 0)

        rc, out = _run("collect", "--repo", str(self.repo), "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["total_delta"], 0)

    def test_watermark_does_not_drop_sessions_created_during_slow_distillation(self):
        from datetime import datetime, timezone
        from unittest import mock

        t0 = 1_760_000_000.0
        p1 = self._write_codex("early.jsonl", "s-early", "架构原则：初始约束")
        os.utime(p1, (t0 - 10, t0 - 10))

        # Collect runs at T0
        with mock.patch.object(idist, "_now_utc", return_value=datetime.fromtimestamp(t0, tz=timezone.utc)):
            rc, out = _run("collect", "--repo", str(self.repo), "--since", "all", "--json")
        self.assertEqual(rc, 0)
        c1 = json.loads(out)
        self.assertEqual([c["ref"] for c in c1["candidates"]], ["codex:s-early"])
        self.assertEqual(c1["watermark_ts"], round(t0, 3))

        # A new session lands at T0 + 30 while LLM distillation takes 300s (> 60s)
        p2 = self._write_codex("during.jsonl", "s-during", "架构原则：蒸馏期间新增")
        os.utime(p2, (t0 + 30, t0 + 30))

        # Commit runs 300s later (T0 + 300) using collect's watermark_ts
        with mock.patch.object(idist, "_now_utc", return_value=datetime.fromtimestamp(t0 + 300, tz=timezone.utc)):
            rc, _ = _run(
                "commit-state", "--repo", str(self.repo),
                "--watermark-ts", str(c1["watermark_ts"]),
                "--ref", "%s=%s" % (c1["candidates"][0]["ref"], c1["candidates"][0]["updated_ts"]),
                "--json",
            )
        self.assertEqual(rc, 0)

        # Next collect MUST still find s-during
        with mock.patch.object(idist, "_now_utc", return_value=datetime.fromtimestamp(t0 + 360, tz=timezone.utc)):
            rc, out = _run("collect", "--repo", str(self.repo), "--json")
        self.assertEqual(rc, 0)
        c2 = json.loads(out)
        self.assertEqual([c["ref"] for c in c2["candidates"]], ["codex:s-during"])

        # Even if --watermark-ts is omitted when passing --ref ref=<ts>, last_run_ts does not jump to T0 + 600
        p3 = self._write_codex("during2.jsonl", "s-during2", "架构原则：省略 watermark 参数兜底")
        os.utime(p3, (t0 + 400, t0 + 400))
        with mock.patch.object(idist, "_now_utc", return_value=datetime.fromtimestamp(t0 + 700, tz=timezone.utc)):
            rc, _ = _run(
                "commit-state", "--repo", str(self.repo),
                "--ref", "%s=%s" % (c2["candidates"][0]["ref"], c2["candidates"][0]["updated_ts"]),
                "--json",
            )
        self.assertEqual(rc, 0)
        with mock.patch.object(idist, "_now_utc", return_value=datetime.fromtimestamp(t0 + 720, tz=timezone.utc)):
            rc, out = _run("collect", "--repo", str(self.repo), "--json")
        self.assertEqual(rc, 0)
        self.assertEqual([c["ref"] for c in json.loads(out)["candidates"]], ["codex:s-during2"])


if __name__ == "__main__":
    unittest.main()
