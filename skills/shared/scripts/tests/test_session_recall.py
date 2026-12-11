import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import session_recall as sr  # noqa: E402


def _run_cli(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = sr.main(list(argv))
    return rc, buf.getvalue()


class SessionRecallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "fake_home"
        self.home.mkdir()
        self.repo = self.root / "demo_repo"
        self.repo.mkdir()
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Test"], check=True)
        (self.repo / "README.md").write_text("# demo\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "init"], check=True)

        self.other_repo = self.root / "other_repo"
        self.other_repo.mkdir()

        self.old_env = os.environ.get("SESSION_RECALL_HOME")
        os.environ["SESSION_RECALL_HOME"] = str(self.home)

    def tearDown(self):
        if self.old_env is None:
            os.environ.pop("SESSION_RECALL_HOME", None)
        else:
            os.environ["SESSION_RECALL_HOME"] = self.old_env
        self.tmp.cleanup()

    def _write_jsonl(self, path: Path, rows, ensure_ascii: bool = False):
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(r, ensure_ascii=ensure_ascii) for r in rows]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_antigravity_codex_and_generic_hosts_list_search_detail(self):
        # 1) Antigravity transcript (matches exact real schema + transcript_full hydration)
        ag_dir = self.home / ".gemini" / "antigravity" / "brain" / "conv-ag-01" / ".system_generated" / "logs"
        self._write_jsonl(
            ag_dir / "transcript.jsonl",
            [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "created_at": "2026-12-08T09:00:00Z",
                    "content": "<USER_REQUEST>\n我们把 session_title 废弃，只用定时任务沉淀意图。\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nlocal time\n</ADDITIONAL_METADATA>",
                },
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-08T09:00:05Z",
                    "thinking": "secret internal reasoning should never appear in recall",
                    "tool_calls": [{"name": "read_file", "args": {"Path": str(self.repo / "README.md")}}],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "created_at": "2026-12-08T09:00:06Z",
                    "content": "tool output noise containing session_title 999 times",
                },
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-08T09:00:10Z",
                    "thinking": "more hidden thinking",
                    "content": "已确认废弃 session_title <truncated>",
                    "truncated_fields": ["content"],
                },
            ],
        )
        self._write_jsonl(
            ag_dir / "transcript_full.jsonl",
            [
                {
                    "step_index": 3,
                    "content": "已确认废弃 session_title，后续统一走定时任务蒸馏提案，不直接改正式文档。\n```python\n"
                    + "\n".join(f"x = {i}" for i in range(15))
                    + "\n```",
                }
            ],
        )

        # 2) Codex rollout inside a linked git worktree (proves worktree canonicalization)
        wt = self.root / "demo_wt_1"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-q", "-b", "feat/x", str(wt)], check=True)
        codex_file = self.home / ".codex" / "sessions" / "2026" / "12" / "09" / "rollout-codex-1.jsonl"
        self._write_jsonl(
            codex_file,
            [
                {"type": "session_meta", "timestamp": "2026-12-09T01:00:00Z", "payload": {"id": "codex-s1", "cwd": str(wt)}},
                {
                    "type": "response_item",
                    "timestamp": "2026-12-09T01:00:05Z",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "重构架构门禁，废弃旧模块要直接拦截"}],
                    },
                },
                {
                    "type": "event_msg",
                    "timestamp": "2026-12-09T01:00:05Z",
                    "payload": {"type": "user_message", "message": "重构架构门禁，废弃旧模块要直接拦截"},
                },
                {
                    "type": "response_item",
                    "timestamp": "2026-12-09T01:00:10Z",
                    "payload": {"type": "function_call", "name": "shell", "arguments": "ls"},
                },
                {
                    "type": "response_item",
                    "timestamp": "2026-12-09T01:00:15Z",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "好的，给 ARCH-CHECK.json 增加 lifecycle 字段。"}],
                    },
                },
            ],
        )
        # Also write an unrelated Codex session for another repo + legacy session-title.json (must be ignored)
        self._write_jsonl(
            self.home / ".codex" / "sessions" / "2026" / "12" / "09" / "rollout-other.jsonl",
            [
                {"type": "session_meta", "payload": {"id": "codex-other", "cwd": str(self.other_repo)}},
                {"type": "event_msg", "payload": {"type": "user_message", "message": "无关仓库会话"}},
            ],
        )
        (self.home / ".codex" / "session-title.json").write_text(
            json.dumps({"sessions": {"codex:codex-other": {"repo": str(self.repo)}}}),
            encoding="utf-8",
        )

        # 3) Kimi JSONL with ensure_ascii=True (\uXXXX Unicode escaping)
        self._write_jsonl(
            self.home / ".kimi-code" / "sessions" / "kimi-1.jsonl",
            [
                {"session_id": "kimi-01", "cwd": str(self.repo), "role": "user", "content": "中文架构方向测试"},
                {"session_id": "kimi-01", "cwd": str(self.repo), "role": "assistant", "content": "已记录中文架构方向"},
            ],
            ensure_ascii=True,
        )

        # 4) DSH single-JSON session
        dsh_file = self.home / ".dsh" / "sessions" / "dsh-01.json"
        dsh_file.parent.mkdir(parents=True, exist_ok=True)
        dsh_file.write_text(
            json.dumps(
                {
                    "session_id": "dsh-01",
                    "workspace": str(self.repo),
                    "messages": [
                        {"role": "user", "content": "DSH 确认不做向量数据库"},
                        {
                            "role": "assistant",
                            "content": [
                                {"type": "thinking", "text": "hidden thought"},
                                {"type": "tool_use", "name": "bash"},
                                {"type": "text", "text": "确认，保持纯文本真源与零外部依赖。"},
                            ],
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # 5) Grok not installed (directory absent)

        rc, out = _run_cli("list", "--repo", str(self.repo), "--since", "all", "--json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        refs = {s["ref"] for s in data["sessions"]}
        self.assertEqual(
            refs,
            {"antigravity:conv-ag-01", "codex:codex-s1", "kimi:kimi-01", "dsh:dsh-01"},
        )
        self.assertEqual(data["coverage"]["grok"]["status"], "not_installed")
        self.assertEqual(data["coverage"]["codex"]["matched"], 1)

        # Verify Codex deduplicated identical response_item + event_msg user turn
        codex_entry = next(s for s in data["sessions"] if s["host"] == "codex")
        self.assertEqual(codex_entry["turn_count"], 2)

        # Search Unicode-escaped Chinese in Kimi
        rc, out = _run_cli("search", "--repo", str(self.repo), "--query", "中文架构 方向", "--since", "all", "--json")
        self.assertEqual(rc, 0)
        sdata = json.loads(out)
        self.assertEqual([h["ref"] for h in sdata["hits"]], ["kimi:kimi-01"])

        # Search should NOT hit stripped Antigravity tool output or thinking
        rc, out = _run_cli("search", "--repo", str(self.repo), "--query", "999", "--since", "all", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["total_hits"], 0)
        rc, out = _run_cli("search", "--repo", str(self.repo), "--query", "secret internal", "--since", "all", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["total_hits"], 0)

        # Search with --role user
        rc, out = _run_cli("search", "--repo", str(self.repo), "--query", "向量数据库", "--role", "user", "--since", "all", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual([h["ref"] for h in json.loads(out)["hits"]], ["dsh:dsh-01"])

        # Detail on Antigravity hydrates transcript_full.jsonl and folds long code block
        rc, out = _run_cli("detail", "--ref", "antigravity:conv-ag-01#1-2", "--json")
        self.assertEqual(rc, 0)
        ddata = json.loads(out)
        self.assertEqual(len(ddata["turns"]), 2)
        self.assertNotIn("ADDITIONAL_METADATA", ddata["turns"][0]["text"])
        self.assertIn("定时任务蒸馏提案", ddata["turns"][1]["text"])
        self.assertIn("[code: 15 lines]", ddata["turns"][1]["text"])

        # Detail with --raw-code keeps code block intact
        rc, out = _run_cli("detail", "--ref", "antigravity:conv-ag-01", "--turns", "2", "--raw-code", "--json")
        self.assertEqual(rc, 0)
        ddata_raw = json.loads(out)
        self.assertIn("x = 14", ddata_raw["turns"][0]["text"])

        # Detail enforces --max-chars truncation
        rc, out = _run_cli("detail", "--ref", "antigravity:conv-ag-01", "--max-chars", "80", "--raw-code", "--json")
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["truncated"])

    def test_permission_denied_is_reported_explicitly(self):
        with mock.patch.object(Path, "exists", side_effect=PermissionError("denied")):
            rc, out = _run_cli("list", "--repo", str(self.repo), "--hosts", "codex,grok", "--json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["coverage"]["codex"]["status"], "permission_denied")
        self.assertEqual(data["coverage"]["grok"]["status"], "permission_denied")

    def test_probe_reports_host_states(self):
        (self.home / ".grok" / "sessions").mkdir(parents=True)
        self._write_jsonl(
            self.home / ".grok" / "sessions" / "g1.jsonl",
            [{"cwd": str(self.repo), "role": "user", "content": "hi"}],
        )
        rc, out = _run_cli("probe", "--hosts", "grok,kimi", "--json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["grok"]["status"], "ok")
        self.assertEqual(data["grok"]["candidate_files"], 1)
        self.assertEqual(data["kimi"]["status"], "not_installed")

    def test_duplicate_session_ref_is_deduplicated_keeping_richest_record(self):
        self._write_jsonl(
            self.home / ".codex" / "sessions" / "2026" / "12" / "08" / "rollout-a.jsonl",
            [
                {"type": "session_meta", "timestamp": "2026-12-08T01:00:00Z", "payload": {"id": "dup-1", "cwd": str(self.repo)}},
                {"type": "event_msg", "timestamp": "2026-12-08T01:00:05Z", "payload": {"type": "user_message", "message": "第一轮"}},
            ],
        )
        self._write_jsonl(
            self.home / ".codex" / "sessions" / "2026" / "12" / "09" / "rollout-b.jsonl",
            [
                {"type": "session_meta", "timestamp": "2026-12-09T01:00:00Z", "payload": {"id": "dup-1", "cwd": str(self.repo)}},
                {"type": "event_msg", "timestamp": "2026-12-09T01:00:05Z", "payload": {"type": "user_message", "message": "第一轮"}},
                {"type": "event_msg", "timestamp": "2026-12-09T01:00:10Z", "payload": {"type": "agent_message", "message": "第二轮回复"}},
            ],
        )
        rc, out = _run_cli("list", "--repo", str(self.repo), "--hosts", "codex", "--since", "all", "--json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["total_matched"], 1)
        self.assertEqual(data["coverage"]["codex"]["matched"], 1)
        self.assertEqual(data["sessions"][0]["turn_count"], 2)

        rc, out = _run_cli("detail", "--ref", "codex:dup-1", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["total_turns"], 2)

    def test_detail_exact_vs_ambiguous_prefix_input_validation_and_ag_direct_lookup(self):
        self._write_jsonl(
            self.home / ".codex" / "sessions" / "2026" / "12" / "09" / "rollout-s1.jsonl",
            [
                {"type": "session_meta", "timestamp": "2026-12-09T01:00:00Z", "payload": {"id": "s1", "cwd": str(self.repo)}},
                {"type": "event_msg", "timestamp": "2026-12-09T01:00:01Z", "payload": {"type": "user_message", "message": "turn one"}},
                {"type": "event_msg", "timestamp": "2026-12-09T01:00:02Z", "payload": {"type": "agent_message", "message": "turn two"}},
            ],
        )
        self._write_jsonl(
            self.home / ".codex" / "sessions" / "2026" / "12" / "09" / "rollout-s10.jsonl",
            [
                {"type": "session_meta", "timestamp": "2026-12-09T02:00:00Z", "payload": {"id": "s10", "cwd": str(self.repo)}},
                {"type": "event_msg", "timestamp": "2026-12-09T02:00:01Z", "payload": {"type": "user_message", "message": "session ten"}},
            ],
        )
        # Exact match s1 wins over prefix s10
        rc, out = _run_cli("detail", "--ref", "codex:s1", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["ref"], "codex:s1")

        # Stripping #range still works when --turns is also passed
        rc, out = _run_cli("detail", "--ref", "codex:s1#1-2", "--turns", "2", "--json")
        self.assertEqual(rc, 0)
        ddata = json.loads(out)
        self.assertEqual(ddata["ref"], "codex:s1")
        self.assertEqual([t["index"] for t in ddata["turns"]], [2])

        # Ambiguous prefix fails cleanly
        rc, out = _run_cli("detail", "--ref", "codex:s", "--json")
        self.assertNotEqual(rc, 0)

        # Empty session_id fails cleanly
        rc, out = _run_cli("detail", "--ref", "codex:", "--json")
        self.assertNotEqual(rc, 0)

        # Non-integer --turns raises RecallError cleanly (non-zero rc, no uncaught ValueError)
        rc, out = _run_cli("detail", "--ref", "codex:s1", "--turns", "abc", "--json")
        self.assertNotEqual(rc, 0)

        # Antigravity O(1) direct brain/<id>/ lookup does not parse other conversations
        for cid in ("ag-target", "ag-other"):
            ag_dir = self.home / ".gemini" / "antigravity" / "brain" / cid / ".system_generated" / "logs"
            self._write_jsonl(
                ag_dir / "transcript.jsonl",
                [
                    {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                     "created_at": "2026-12-09T03:00:00Z", "content": f"hello {cid}"},
                ],
            )
        with mock.patch.object(sr, "parse_antigravity_file", wraps=sr.parse_antigravity_file) as spy:
            rc, out = _run_cli("detail", "--ref", "antigravity:ag-target", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["ref"], "antigravity:ag-target")
        self.assertEqual(spy.call_count, 1)
        self.assertIn("ag-target", str(spy.call_args[0][0]))

    def test_path_boundary_antigravity_path_cap_and_assistant_user_request_tag(self):
        # 1) Path boundary: demo_repo-v2 must not match demo_repo
        sibling = self.root / "demo_repo-v2"
        sibling.mkdir()
        self._write_jsonl(
            self.home / ".codex" / "sessions" / "2026" / "12" / "09" / "rollout-sib.jsonl",
            [
                {"type": "session_meta", "timestamp": "2026-12-09T01:00:00Z", "payload": {"id": "codex-sib", "cwd": str(self.other_repo)}},
                {"type": "event_msg", "timestamp": "2026-12-09T01:00:01Z", "payload": {"type": "user_message", "message": f"check {sibling / 'main.py'}"}},
            ],
        )

        # 2) Antigravity with >32 early non-repo tool_calls still discovers repo path,
        # and <USER_REQUEST> inside assistant turn is preserved
        ag_dir = self.home / ".gemini" / "antigravity" / "brain" / "conv-many-paths" / ".system_generated" / "logs"
        rows = [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
             "created_at": "2026-12-09T01:00:00Z", "content": "<USER_REQUEST>\n检查路径采集上限\n</USER_REQUEST>"},
        ]
        for i in range(40):
            rows.append({
                "step_index": i + 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-09T01:00:01Z",
                "tool_calls": [{"name": "read_file", "args": {"Path": f"/tmp/unrelated_dir_{i}/file.py"}}],
            })
        rows.append({
            "step_index": 41, "source": "MODEL", "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-09T01:00:02Z",
            "tool_calls": [{"name": "read_file", "args": {"Path": str(self.repo / "README.md")}}],
            "content": "说明：系统提示里会出现 <USER_REQUEST>示例</USER_REQUEST>，后续正文不应被删掉。",
        })
        self._write_jsonl(ag_dir / "transcript.jsonl", rows)

        rc, out = _run_cli("list", "--repo", str(self.repo), "--hosts", "codex,antigravity", "--since", "all", "--json")
        self.assertEqual(rc, 0)
        refs = {s["ref"] for s in json.loads(out)["sessions"]}
        self.assertIn("antigravity:conv-many-paths", refs)
        self.assertNotIn("codex:codex-sib", refs)

        rc, out = _run_cli("detail", "--ref", "antigravity:conv-many-paths", "--json")
        self.assertEqual(rc, 0)
        turns = json.loads(out)["turns"]
        self.assertIn("后续正文不应被删掉", turns[1]["text"])

    def test_generic_multi_session_split_oversized_skip_and_subdir_permission_warning(self):
        # 1) Multi-session history.jsonl splits by session_id with zero cross-repo leakage
        self._write_jsonl(
            self.home / ".kimi-code" / "sessions" / "history.jsonl",
            [
                {"session_id": "k-mine", "cwd": str(self.repo), "role": "user", "content": "我的仓库问题"},
                {"session_id": "k-other", "cwd": str(self.other_repo), "role": "user", "content": "其他仓库机密"},
                {"session_id": "k-mine", "cwd": str(self.repo), "role": "assistant", "content": "我的仓库回复"},
            ],
        )
        # 2) Oversized .json file skipped cleanly
        big_json = self.home / ".dsh" / "sessions" / "huge.json"
        big_json.parent.mkdir(parents=True, exist_ok=True)
        big_json.write_text(json.dumps({"session_id": "huge", "cwd": str(self.repo), "messages": [{"role": "user", "content": "x" * 500}]}), encoding="utf-8")

        with mock.patch.object(sr, "MAX_GENERIC_JSON_BYTES", 128):
            rc, out = _run_cli("list", "--repo", str(self.repo), "--hosts", "kimi,dsh", "--since", "all", "--json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual([s["ref"] for s in data["sessions"]], ["kimi:k-mine"])
        self.assertEqual(data["sessions"][0]["turn_count"], 2)

        rc, out = _run_cli("detail", "--ref", "kimi:k-mine", "--json")
        self.assertEqual(rc, 0)
        detail_text = "\n".join(t["text"] for t in json.loads(out)["turns"])
        self.assertNotIn("其他仓库机密", detail_text)

        # 3) Subdirectory PermissionError during os.walk is surfaced in coverage:
        #    (a) no readable files -> status == permission_denied
        #    (b) readable file alongside unreadable subdir -> permission_warnings >= 1
        (self.home / ".grok" / "sessions" / "locked").mkdir(parents=True)
        real_walk = os.walk

        def fake_walk(top, *args, onerror=None, **kwargs):
            if onerror is not None:
                err = PermissionError(13, "Permission denied", str(Path(top) / "locked"))
                onerror(err)
            return real_walk(top, *args, onerror=onerror, **kwargs)

        with mock.patch.object(sr.os, "walk", side_effect=fake_walk):
            rc, out = _run_cli("list", "--repo", str(self.repo), "--hosts", "grok", "--since", "all", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["coverage"]["grok"]["status"], "permission_denied")

        self._write_jsonl(
            self.home / ".grok" / "sessions" / "ok.jsonl",
            [{"session_id": "g-ok", "cwd": str(self.repo), "role": "user", "content": "ok"}],
        )
        with mock.patch.object(sr.os, "walk", side_effect=fake_walk):
            rc, out = _run_cli("list", "--repo", str(self.repo), "--hosts", "grok", "--since", "all", "--json")
        self.assertEqual(rc, 0)
        cov = json.loads(out)["coverage"]["grok"]
        self.assertEqual(cov["status"], "scanned")
        self.assertGreaterEqual(cov.get("permission_warnings", 0), 1)


if __name__ == "__main__":
    unittest.main()
