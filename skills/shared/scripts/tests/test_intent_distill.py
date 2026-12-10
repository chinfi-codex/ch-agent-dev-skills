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


if __name__ == "__main__":
    unittest.main()
