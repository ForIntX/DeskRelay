"""Tests for the 16-state continuation lifecycle, atomic claim, crash recovery and safety guards."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deskrelay.core import memory
from deskrelay.core.autonomy import ExecutionMode, validate_spec
from deskrelay.core.store import Store
from deskrelay.services import restart
from deskrelay.services.lifecycle import ContinuationManager, RunState


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = Store(self.root)
        self.addCleanup(self.store.db.close)
        self.store.save(autonomy_enabled=True, autonomy_mode="automatic", test_mode=False)
        self.manager = ContinuationManager(self.store)
        self.marker = self.root / "ran.txt"
        self.script = self.root / "agent.py"
        self.script.write_text(
            f"from pathlib import Path\nPath({str(self.marker)!r}).write_text('done')\n",
            encoding="utf-8",
        )

    def _make_proposal(self, argv=None, *, requires_desktop=False, requires_network=False):
        cp = memory.save_v2(
            self.store,
            {
                "project_path": str(self.root),
                "agent_name": "Codex",
                "session_id": "sess-123",
                "objective": "Continue task",
                "next_action": "Write marker",
            },
        )
        spec = validate_spec(
            {
                "agent_name": "Codex",
                "session_id": "sess-123",
                "argv": argv or [sys.executable, str(self.script)],
                "project_dir": str(self.root),
                "requires_desktop": requires_desktop,
                "requires_network": requires_network,
            }
        )
        return cp["checkpoint_id"], memory.attach_proposal(self.store, cp["checkpoint_id"], spec)

    def test_one_time_execution_and_duplicate_prevention(self):
        _cp_id, prop_id = self._make_proposal()
        run = self.manager.create_run(prop_id, execution_mode=ExecutionMode.AUTOMATIC, auto_approve=True)
        self.assertEqual(run["state"], RunState.APPROVED.value)
        with patch.object(restart, "boot_id", return_value="boot-1"):
            armed = self.manager.arm_after_power(run["id"], "restart", test_mode=False)
        self.assertEqual(armed["state"], RunState.WAITING_FOR_BOOT.value)

        with (
            patch.object(restart, "boot_id", return_value="boot-2"),
            patch("psutil.boot_time", return_value=armed["requested_at"] + 30),
        ):
            res = self.manager.process_post_boot(
                interactive_session=True, desktop_available=True, test_mode=False
            )
            self.assertEqual(len(res), 1)
            updated, child = res[0]
            self.assertEqual(updated["state"], RunState.RUNNING.value)
            self.assertEqual(child.wait(timeout=10), 0)
            done = self.manager.poll_run(run["id"], child)
            self.assertEqual(done["state"], RunState.COMPLETED.value)
            # Second pass must never re-execute
            res2 = self.manager.process_post_boot(
                interactive_session=True, desktop_available=True, test_mode=False
            )
            self.assertEqual(res2, [])
        self.assertEqual(self.marker.read_text(), "done")

    def test_manual_mode_waits_for_approval(self):
        _cp_id, prop_id = self._make_proposal()
        run = self.manager.create_run(prop_id, execution_mode=ExecutionMode.MANUAL)
        self.assertEqual(run["state"], RunState.WAITING_FOR_APPROVAL.value)
        res = self.manager.process_post_boot(
            interactive_session=True, desktop_available=True, test_mode=False
        )
        self.assertEqual(res, [])
        self.assertFalse(self.marker.exists())

    def test_changed_checkpoint_invalidates_approval(self):
        cp_id, prop_id = self._make_proposal()
        run = self.manager.create_run(prop_id, execution_mode=ExecutionMode.AUTOMATIC, auto_approve=False)
        # Update checkpoint -> old proposal digest is now stale
        memory.save_v2(
            self.store,
            {
                "project_path": str(self.root),
                "agent_name": "Codex",
                "session_id": "sess-123",
                "objective": "Modified",
                "next_action": "Different next",
            },
            checkpoint_id=cp_id,
        )
        updated = self.manager.approve_run(run["id"])
        self.assertEqual(updated["state"], RunState.CANCELLED.value)
        self.assertIn("checkpoint_changed", updated["state_reason"])

    def test_test_mode_and_restart_loop_prevention(self):
        _cp_id, prop_id = self._make_proposal()
        run = self.manager.create_run(prop_id, execution_mode=ExecutionMode.AUTOMATIC, auto_approve=True)
        skipped = self.manager.arm_after_power(run["id"], "restart", test_mode=True)
        self.assertEqual(skipped["state"], RunState.CANCELLED.value)

        run2 = self.manager.create_run(
            prop_id, execution_mode=ExecutionMode.AUTOMATIC, auto_approve=True, max_restarts=0
        )
        blocked = self.manager.arm_after_power(run2["id"], "restart", test_mode=False)
        self.assertEqual(blocked["state"], RunState.FAILED.value)
        self.assertIn("restart_limit", blocked["state_reason"])

    def test_crash_recovery_marks_interrupted_without_replay(self):
        _cp_id, prop_id = self._make_proposal()
        run = self.manager.create_run(prop_id, execution_mode=ExecutionMode.AUTOMATIC, auto_approve=True)
        with self.store.db:
            self.store.db.execute(
                "UPDATE continuation_runs SET state='running', pid=9999999, pid_create_time=1.0 WHERE id=?",
                (run["id"],),
            )
        recovered = self.manager.recover_interrupted()
        self.assertEqual(recovered, [run["id"]])
        self.assertEqual(self.manager.get_run(run["id"])["state"], RunState.INTERRUPTED.value)

    def test_emergency_stop_cancels_all_and_disables(self):
        _cp_id, prop_id = self._make_proposal()
        run = self.manager.create_run(prop_id, execution_mode=ExecutionMode.AUTOMATIC, auto_approve=True)
        cancelled = self.manager.emergency_stop()
        self.assertGreaterEqual(cancelled, 1)
        self.assertEqual(self.manager.get_run(run["id"])["state"], RunState.CANCELLED.value)
        self.assertTrue(self.store.get("autonomy_emergency_stop"))
        self.assertFalse(self.store.get("autonomy_enabled"))

    def test_desktop_required_defers_to_user_session(self):
        _cp_id, prop_id = self._make_proposal(requires_desktop=True)
        run = self.manager.create_run(
            prop_id, execution_mode=ExecutionMode.FULLY_AUTONOMOUS, auto_approve=True
        )
        with patch.object(restart, "boot_id", return_value="b1"):
            armed = self.manager.arm_after_power(run["id"], "restart", test_mode=False)
        with (
            patch.object(restart, "boot_id", return_value="b2"),
            patch("psutil.boot_time", return_value=armed["requested_at"] + 10),
        ):
            res = self.manager.process_post_boot(
                interactive_session=False, desktop_available=False, test_mode=False
            )
            self.assertEqual(res[0][0]["state"], RunState.WAITING_FOR_USER_SESSION.value)
            self.assertIsNone(res[0][1])

    def test_failed_command_never_treated_as_success(self):
        _cp_id, prop_id = self._make_proposal(argv=[sys.executable, "-c", "raise SystemExit(3)"])
        run = self.manager.create_run(prop_id, execution_mode=ExecutionMode.AUTOMATIC, auto_approve=True)
        with patch.object(restart, "boot_id", return_value="b1"):
            armed = self.manager.arm_after_power(run["id"], "restart", test_mode=False)
        with (
            patch.object(restart, "boot_id", return_value="b2"),
            patch("psutil.boot_time", return_value=armed["requested_at"] + 10),
        ):
            updated, child = self.manager.process_post_boot(
                interactive_session=True, desktop_available=True, test_mode=False
            )[0]
            child.wait(timeout=10)
            done = self.manager.poll_run(updated["id"], child)
            self.assertEqual(done["state"], RunState.FAILED.value)
            self.assertEqual(done["exit_code"], 3)
