#!/usr/bin/env python3
"""test_slots.py 的并发 / 回收 / 超时契约测试。

运行：python3 -m unittest discover -s skills/shared/scripts/tests -v
每个用例用 AGENT_DEV_SLOTS_DIR 指向独立临时目录，与真实机器级状态隔离。
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "test_slots.py"

CHILD = (
    "import os,sys,time;"
    "m=os.environ['MARKER'];"
    "open(m,'a').write('S %s '+os.environ.get('JOBS','?')+'\\n');"
    "time.sleep(float(sys.argv[1]));"
    "open(m,'a').write('E %s\\n')"
)


class SlotsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "slots"
        self.dir.mkdir()
        self.marker = Path(self.tmp.name) / "events.log"
        self.env = dict(os.environ, AGENT_DEV_SLOTS_DIR=str(self.dir))
        self.write_budget(total=8, max_runs=2, queue_timeout=60)

    def write_budget(self, total, max_runs, queue_timeout):
        (self.dir / "budget.json").write_text(
            json.dumps({"total": total, "max-runs": max_runs, "queue-timeout": queue_timeout}),
            encoding="utf-8")

    def cli(self, *args):
        return subprocess.run([sys.executable, "-IB", str(SCRIPT), *args], env=self.env,
                              capture_output=True, text=True, timeout=120)

    def spawn(self, label, want, sleep_s, extra=()):
        child = CHILD % (label, label)
        env = dict(self.env, MARKER=str(self.marker))
        return subprocess.Popen(
            [sys.executable, "-IB", str(SCRIPT), "run", "--want", str(want), "--label", label,
             *extra, "--", sys.executable, "-IB", "-c", child, str(sleep_s)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def wait_holder(self, label, timeout=15):
        """轮询锁目录直到 label 出现在持有者里（确保其已占槽后再继续）。"""
        if str(SCRIPT.parent) not in sys.path:
            sys.path.insert(0, str(SCRIPT.parent))
        import test_slots

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with test_slots.AllocLock(self.dir):
                holders, _ = test_slots._gc_and_list(self.dir)
            if any(h.get("label") == label for h in holders):
                return holders
            time.sleep(0.02)
        self.fail(f"{label} 未在 {timeout}s 内成为持有者")

    def sweep_events(self):
        """把 START/END 事件扫成时间线，返回每时刻的 (活跃套数, worker 总数) 峰值。"""
        active = {}
        max_runs, max_workers = 0, 0
        for line in self.marker.read_text().splitlines():
            tag, label, *rest = line.split()
            if tag == "S":
                active[label] = int(rest[0])
            else:
                active.pop(label, None)
            max_runs = max(max_runs, len(active))
            max_workers = max(max_workers, sum(active.values()))
        return max_runs, max_workers

    def test_concurrency_limits(self):
        """5 个 run --want 6（total=8, max-runs=2）：任意时刻套数 ≤ 2 且 worker 总和 ≤ 8，全部最终成功。"""
        procs = [self.spawn(f"t{i}", 6, 0.15) for i in range(5)]
        for p in procs:
            _, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err)
            self.assertIn("test-slots:", err)  # 执行摘要落 stderr
        max_runs, max_workers = self.sweep_events()
        self.assertLessEqual(max_runs, 2)
        self.assertLessEqual(max_workers, 8)
        self.assertEqual(max_runs, 2)  # 5 并发提交，理应真的打满过 2 套

    def test_partial_grant_floor_one(self):
        """A 拿走 6/8 后，B --want 6 只能拿 2（少拿但不少于 1）。"""
        a = self.spawn("big", 6, 0.4)
        self.wait_holder("big")
        b = self.spawn("small", 6, 0.05)
        _, berr = b.communicate(timeout=60)
        self.assertEqual(b.returncode, 0, berr)
        a.communicate(timeout=60)
        grants = {ln.split()[1]: int(ln.split()[2]) for ln in self.marker.read_text().splitlines()
                  if ln.startswith("S ")}
        self.assertEqual(grants["big"], 6)
        self.assertEqual(grants["small"], 2)

    def test_kill9_reclaims(self):
        """持有者被 kill -9 后，槽位被回收，后续 run 能立即拿到。"""
        a = self.spawn("victim", 8, 30)
        self.wait_holder("victim")
        a.send_signal(signal.SIGKILL)
        a.wait(timeout=10)
        a.stdout.close()
        a.stderr.close()
        r = self.cli("status", "--json")  # status 顺带回收
        self.assertEqual(json.loads(r.stdout)["holders"], [])
        b = self.spawn("next", 8, 0.05, extra=("--queue-timeout", "10"))
        _, berr = b.communicate(timeout=60)
        self.assertEqual(b.returncode, 0, berr)

    def test_queue_timeout(self):
        """total=4 max-runs=1 被占满时，--queue-timeout 0.4 的排队者以 75 退出并给出说明。"""
        self.write_budget(total=4, max_runs=1, queue_timeout=60)
        a = self.spawn("holder", 4, 0.55)
        self.wait_holder("holder")
        t0 = time.monotonic()
        b = self.spawn("late", 4, 0.05, extra=("--queue-timeout", "0.25"))
        _, berr = b.communicate(timeout=60)
        self.assertEqual(b.returncode, 75, berr)
        self.assertIn("queue-timeout", berr)  # 给出排队超时说明而非静默等待
        self.assertGreaterEqual(time.monotonic() - t0, 0.2)
        a.communicate(timeout=60)

    def test_budget_roundtrip_and_default_want(self):
        """budget 子命令写入后 status 反映；--want 缺省 = total // max-runs。"""
        r = self.cli("budget", "--total", "6", "--max-runs", "3", "--queue-timeout", "30")
        self.assertEqual(r.returncode, 0, r.stderr)
        st = json.loads(self.cli("status", "--json").stdout)
        self.assertEqual(st["budget"], {"total": 6, "max-runs": 3, "queue-timeout": 30})
        p = subprocess.Popen(
            [sys.executable, "-IB", str(SCRIPT), "run", "--label", "dw", "--",
             sys.executable, "-IB", "-c", CHILD % ("dw", "dw"), "0.05"],
            env=dict(self.env, MARKER=str(self.marker)),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        _, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, err)
        self.assertIn("granted=2", err)  # 6 // 3

    def test_gc_and_list_tolerates_concurrent_unlink(self):
        """并发持有者释放锁删除 run-*.lock 时，_gc_and_list 捕获 FileNotFoundError 不崩溃。"""
        sys.path.insert(0, str(SCRIPT.parent))
        import fcntl
        from unittest import mock
        import test_slots

        vanishing = self.dir / "run-vanishing.lock"
        vanishing.write_text("{}", encoding="utf-8")
        alive_path = self.dir / "run-alive.lock"
        alive_fd = os.open(alive_path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(alive_fd, fcntl.LOCK_EX)
            test_slots._write_meta(alive_fd, {"pid": os.getpid(), "label": "alive", "workers": 2, "started": time.time(), "cmd": "ok"})
            real_open = os.open

            def flaky_open(path, *args, **kwargs):
                if Path(path) == vanishing:
                    raise FileNotFoundError(path)
                return real_open(path, *args, **kwargs)

            with mock.patch("os.open", side_effect=flaky_open):
                with test_slots.AllocLock(self.dir):
                    holders, waiters = test_slots._gc_and_list(self.dir)
            self.assertEqual(len(holders), 1)
            self.assertEqual(holders[0]["label"], "alive")
            self.assertEqual(waiters, [])
        finally:
            os.close(alive_fd)
            for p in (vanishing, alive_path):
                if p.exists():
                    p.unlink()

    def test_cmd_budget_missing_file_no_self_deadlock_and_non_dict_fails_cleanly(self):
        """budget.json 缺失时 cmd_budget 不自死锁；非对象 JSON 报 InputError 而非 AttributeError。"""
        sys.path.insert(0, str(SCRIPT.parent))
        import argparse
        from unittest import mock
        import test_slots

        (self.dir / "budget.json").unlink()
        with mock.patch.dict(os.environ, {"AGENT_DEV_SLOTS_DIR": str(self.dir)}):
            rc = test_slots.cmd_budget(argparse.Namespace(total=6, max_runs=2, queue_timeout=30))
        self.assertEqual(rc, 0)
        loaded, _ = test_slots.load_budget(self.dir)
        self.assertEqual(loaded, {"total": 6, "max-runs": 2, "queue-timeout": 30})

        (self.dir / "budget.json").write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(test_slots.InputError, "JSON 对象"):
            test_slots.load_budget(self.dir)
        r = self.cli("budget", "--total", "4")
        self.assertEqual(r.returncode, 2)
        self.assertIn("JSON 对象", r.stderr)

    def test_acquire_creates_wait_lock_inside_alloc_lock(self):
        """wait-*.lock 的创建与加锁必须在 AllocLock 临界区内，防止并发 GC 误删。"""
        sys.path.insert(0, str(SCRIPT.parent))
        import fcntl
        from unittest import mock
        import test_slots

        self.write_budget(total=4, max_runs=1, queue_timeout=60)
        holder_path = self.dir / "run-busy.lock"
        holder_fd = os.open(holder_path, os.O_CREAT | os.O_RDWR, 0o644)
        wait_created_under_alloc_lock = []
        try:
            fcntl.flock(holder_fd, fcntl.LOCK_EX)
            test_slots._write_meta(holder_fd, {"pid": os.getpid(), "label": "busy", "workers": 4, "started": time.time(), "cmd": "busy"})
            real_open = os.open

            def spy_open(path, *args, **kwargs):
                flags = args[0] if args else kwargs.get("flags", 0)
                if Path(path).name.startswith("wait-") and (flags & os.O_CREAT):
                    probe_fd = real_open(self.dir / "alloc.lock", os.O_RDWR)
                    try:
                        try:
                            fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            fcntl.flock(probe_fd, fcntl.LOCK_UN)
                            wait_created_under_alloc_lock.append(False)
                        except OSError:
                            wait_created_under_alloc_lock.append(True)
                    finally:
                        os.close(probe_fd)
                return real_open(path, *args, **kwargs)

            with mock.patch("os.open", side_effect=spy_open):
                held, grant, _ = test_slots.acquire(
                    self.dir, {"total": 4, "max-runs": 1, "queue-timeout": 60},
                    want=4, label="waiter", cmd_str="true", timeout=0.05,
                )
            self.assertIsNone(held)
            self.assertEqual(grant, 0)
            self.assertEqual(wait_created_under_alloc_lock, [True])
        finally:
            os.close(holder_fd)
            if holder_path.exists():
                holder_path.unlink()

    def test_signal_exit_posix_initial_load_sample_popen_oserror_and_fifo(self):
        """负信号码转 128+sig；短运行采样 load-peak；Popen OSError 释放槽位；FIFO 排队不插队。"""
        sys.path.insert(0, str(SCRIPT.parent))
        import argparse
        import fcntl
        from unittest import mock
        import test_slots

        # 1. Child killed by SIGTERM -> POSIX exit code 128 + 15 = 143, and initial load sampled (>0 on POSIX or mocked).
        sig_res = self.cli(
            "run", "--want", "2", "--label", "sig", "--",
            sys.executable, "-IB", "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)",
        )
        self.assertEqual(sig_res.returncode, 128 + signal.SIGTERM, sig_res.stderr)
        self.assertIn(f"exit={128 + signal.SIGTERM}", sig_res.stderr)

        # 2. Popen PermissionError releases held lock instead of leaking slot.
        with mock.patch.dict(os.environ, {"AGENT_DEV_SLOTS_DIR": str(self.dir)}):
            with mock.patch("subprocess.Popen", side_effect=PermissionError("not executable")):
                rc = test_slots.cmd_run(argparse.Namespace(want=2, label="perm", queue_timeout=5, cmd=["/nonexec"]))
        self.assertEqual(rc, 126)
        self.assertEqual(json.loads(self.cli("status", "--json").stdout)["holders"], [])

        # 3. Initial load sample records non-zero load even for an instant command (<5s).
        with mock.patch.dict(os.environ, {"AGENT_DEV_SLOTS_DIR": str(self.dir)}):
            with mock.patch("os.getloadavg", return_value=(3.4, 2.0, 1.0)):
                stderr_buf = []
                with mock.patch("builtins.print", side_effect=lambda *a, **kw: stderr_buf.append(" ".join(map(str, a)))):
                    rc2 = test_slots.cmd_run(argparse.Namespace(
                        want=1, label="fast", queue_timeout=5,
                        cmd=[sys.executable, "-IB", "-c", "pass"],
                    ))
        self.assertEqual(rc2, 0)
        self.assertTrue(any("load-peak=3.4" in line for line in stderr_buf), stderr_buf)

        # 4. FIFO: an earlier live waiter prevents a later caller from jumping the queue.
        earlier_path = self.dir / "wait-000000000001.lock"
        earlier_fd = os.open(earlier_path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(earlier_fd, fcntl.LOCK_EX)
            test_slots._write_meta(earlier_fd, {"pid": os.getpid(), "label": "first", "want": 1, "since": time.time() - 10.0})
            held, grant, _ = test_slots.acquire(
                self.dir, {"total": 4, "max-runs": 1, "queue-timeout": 5},
                want=1, label="latecomer", cmd_str="true", timeout=0.08,
            )
            self.assertIsNone(held)
            self.assertEqual(grant, 0)
        finally:
            os.close(earlier_fd)
            if earlier_path.exists():
                earlier_path.unlink()


if __name__ == "__main__":
    unittest.main()
