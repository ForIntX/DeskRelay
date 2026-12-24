"""Tests for the Step-DAG workflow engine, cycles, parallel steps, conditions and multi-restart recovery."""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from deskrelay.core.store import Store
from deskrelay.services.chain import Chain
from deskrelay.services.lifecycle import ContinuationManager
from deskrelay.services.workflows import WorkflowEngine, validate_workflow_definition


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = Store(self.root)
        self.addCleanup(self.store.db.close)
        self.mgr = ContinuationManager(self.store)
        self.engine = WorkflowEngine(self.store, self.mgr)

    def _run_until_done(self, wf_id, desktop=None, test_mode=False):
        for _ in range(40):
            wf = self.engine.tick(wf_id, desktop=desktop, test_mode=test_mode)
            if wf["status"] in ("completed", "failed", "cancelled", "waiting_for_boot"):
                return wf
            time.sleep(0.05)
        return self.engine.get_workflow(wf_id)

    def test_cycle_and_restart_cap_rejected(self):
        with self.assertRaises(ValueError):
            validate_workflow_definition(
                {
                    "project_path": str(self.root),
                    "steps": [
                        {"key": "a", "type": "command", "depends_on": ["b"], "payload": {"argv": [sys.executable, "-V"], "cwd": str(self.root)}},
                        {"key": "b", "type": "command", "depends_on": ["a"], "payload": {"argv": [sys.executable, "-V"], "cwd": str(self.root)}},
                    ],
                }
            )
        with self.assertRaises(ValueError):
            validate_workflow_definition(
                {
                    "project_path": str(self.root),
                    "steps": [
                        {"key": "r1", "type": "power_action", "payload": {"action": "restart"}},
                        {"key": "r2", "type": "power_action", "depends_on": ["r1"], "payload": {"action": "restart"}},
                    ],
                },
                max_restarts=1,
            )

    def test_parallel_and_conditional_workflow(self):
        f1 = self.root / "p1.txt"
        f2 = self.root / "p2.txt"
        defn = {
            "steps": [
                {
                    "key": "p1",
                    "type": "command",
                    "payload": {"argv": [sys.executable, "-c", f"open({str(f1)!r},'w').write('1')"], "cwd": str(self.root)},
                },
                {
                    "key": "p2",
                    "type": "command",
                    "payload": {"argv": [sys.executable, "-c", f"open({str(f2)!r},'w').write('2')"], "cwd": str(self.root)},
                },
                {
                    "key": "join",
                    "type": "command",
                    "depends_on": ["p1", "p2"],
                    "payload": {"argv": [sys.executable, "-c", "pass"], "cwd": str(self.root)},
                },
                {
                    "key": "on_fail",
                    "type": "command",
                    "depends_on": ["join"],
                    "condition": {"type": "on_failure"},
                    "payload": {"argv": [sys.executable, "-c", "raise SystemExit(9)"], "cwd": str(self.root)},
                },
            ]
        }
        wf_id = self.engine.create_workflow("ParallelTest", self.root, defn)
        self.engine.start_workflow(wf_id)
        done = self._run_until_done(wf_id)
        self.assertEqual(done["status"], "completed")
        self.assertTrue(f1.exists() and f2.exists())
        states = {s["key"]: s["state"] for s in done["steps"]}
        self.assertEqual(states["on_fail"], "skipped")

    def test_multi_restart_and_pause_resume(self):
        desktop = Mock()
        defn = {
            "steps": [
                {
                    "key": "build",
                    "type": "command",
                    "payload": {"argv": [sys.executable, "-c", "pass"], "cwd": str(self.root)},
                },
                {
                    "key": "reboot",
                    "type": "power_action",
                    "depends_on": ["build"],
                    "payload": {"action": "restart"},
                },
                {
                    "key": "verify",
                    "type": "command",
                    "depends_on": ["reboot"],
                    "payload": {"argv": [sys.executable, "-c", "pass"], "cwd": str(self.root)},
                },
            ]
        }
        wf_id = self.engine.create_workflow("RestartFlow", self.root, defn, max_restarts=1)
        self.engine.start_workflow(wf_id)
        self.engine.pause_workflow(wf_id)
        self.assertEqual(self.engine.get_workflow(wf_id)["status"], "paused")
        self.engine.resume_workflow(wf_id)

        waiting = self._run_until_done(wf_id, desktop=desktop, test_mode=False)
        self.assertEqual(waiting["status"], "waiting_for_boot")
        desktop.power.assert_called_once_with("restart")

        resumed = self._run_until_done(wf_id, desktop=desktop, test_mode=False)
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["restarts_used"], 1)

    def test_chain_to_workflow_adapter(self):
        t1 = {"argv": [sys.executable, "-V"], "cwd": str(self.root)}
        t2 = {"argv": [sys.executable, "-c", "pass"], "cwd": str(self.root)}
        chain = Chain((t1, t2), success="shutdown", notify_failure=True, delay=30, split=1)
        defn = chain.to_workflow_definition()
        validated = validate_workflow_definition({**defn, "project_path": str(self.root)}, max_restarts=2)
        self.assertEqual(len(validated["steps"]), 4)
