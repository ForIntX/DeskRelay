import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import psutil

from deskrelay.core.jobs import CompletionTimer, ExistingProcess, JobCommand
from deskrelay.platforms.windows_jobs import ProcessTree


class JobTests(unittest.TestCase):
    def test_short_lived_real_processes(self):
        with (
            subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as a,
            subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as b,
        ):
            try:
                jobs = [ExistingProcess(p.pid, psutil.Process(p.pid).create_time()) for p in (a, b)]
                timer = CompletionTimer(jobs, now=lambda: 10, delay=4)
                self.assertIsNone(timer.remaining())
                a.communicate(b"done\n", timeout=10)
                self.assertIsNone(timer.remaining())
                self.assertIsNotNone(timer.progress[0])
                b.communicate(b"done\n", timeout=10)
                self.assertEqual(timer.remaining(), 4)
                timer.postpone()
                self.assertEqual(timer.remaining(), 304)
                self.assertEqual(timer.deadline, 314)
            finally:
                a.stdin.close()
                b.stdin.close()

    @patch("deskrelay.platforms.windows_jobs.api")
    def test_handle_waits_for_descendants_and_latches(self, api):
        native = api.return_value
        native.open.side_effect = lambda flags, inherit, pid: pid
        native.children.return_value = {10: [11], 11: [12]}
        native.status.side_effect = [0, 0, 0, None, 0, 0, 0]
        job = ProcessTree(10)
        self.assertFalse(job.poll())
        self.assertFalse(job.poll())
        self.assertTrue(job.poll())
        self.assertTrue(job.poll())
        self.assertEqual(native.close.call_count, 3)

    @patch("deskrelay.platforms.windows_jobs.api")
    def test_reused_pid_failed_wait_and_exit_error(self, api):
        native = api.return_value
        with self.assertRaises(RuntimeError):
            ProcessTree(os.getpid(), 1)
        job = ProcessTree(10)
        native.status.side_effect = OSError(5, "denied")
        with self.assertRaises(OSError):
            job.poll()
        native.status.side_effect = None
        native.status.return_value = 2
        with self.assertRaises(RuntimeError):
            job.poll()
        self.assertFalse(job.done)
        job.close()

    @unittest.skipUnless(sys.platform == "win32", "Windows process tree")
    def test_real_launcher_exits_before_child(self):
        with tempfile.TemporaryDirectory() as directory:
            launcher = "import subprocess,sys; subprocess.Popen([sys.executable,'-c','import time; time.sleep(2)'])"
            job = JobCommand([sys.executable, "-c", launcher], directory)
            self.addCleanup(job.output.close)
            job.process.wait(timeout=10)
            self.assertIsNone(job.poll())
            until = time.monotonic() + 8
            while job.poll() is None and time.monotonic() < until:
                time.sleep(0.1)
            self.assertEqual(job.poll(), 0)
