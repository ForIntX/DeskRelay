"""Tests for execution modes, agent-independent specs, redaction, SQLite v2 and AI memory."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deskrelay.core import memory
from deskrelay.core.autonomy import (
    ExecutionMode,
    format_arguments_readable,
    format_command_parts,
    parse_mode,
    redact_argv,
    redact_text,
    validate_session_id,
    validate_spec,
)
from deskrelay.core.store import SCHEMA_VERSION, Store


class AutonomyCoreAndMemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = Store(self.root)
        self.addCleanup(self.store.db.close)

    def test_execution_modes(self):
        self.assertEqual(parse_mode("manual"), ExecutionMode.MANUAL)
        self.assertEqual(parse_mode("AUTOMATIC"), ExecutionMode.AUTOMATIC)
        self.assertEqual(parse_mode("fully_autonomous"), ExecutionMode.FULLY_AUTONOMOUS)
        with self.assertRaises(ValueError):
            parse_mode("unsafe")

    def test_session_identity_rejects_guessing(self):
        for bad in ("", "latest", "recent", "most_recent", "auto", "session-*", "a"):
            with self.assertRaises(ValueError, msg=bad):
                validate_session_id(bad)
        self.assertEqual(validate_session_id("codex-thread-42"), "codex-thread-42")

    def test_secret_redaction_and_readable_formatting(self):
        with patch.dict(os.environ, {"DESKRELAY_AGENT_TOKEN": "super-secret-token-xyz"}):
            self.assertNotIn(
                "super-secret-token-xyz",
                redact_text("using super-secret-token-xyz and sk-1234567890abcdef1234"),
            )
            self.assertNotIn(
                "1234567890abcdef",
                redact_text("https://api.telegram.org/bot123456:ABCDefgHIJKlmnop/sendMessage"),
            )
        argv = [sys.executable, "--token", "secret123", "--api-key=abc999", "resume", "sess-1"]
        safe = redact_argv(argv)
        self.assertNotIn("secret123", safe)
        self.assertNotIn("abc999", " ".join(safe))
        readable = format_arguments_readable(argv)
        self.assertFalse(readable.startswith("["))
        self.assertIn("[REDACTED]", readable)
        self.assertIn("resume", readable)

    def test_multi_agent_specs_and_separate_proposals(self):
        cp_codex = memory.save_v2(
            self.store,
            {
                "project_path": str(self.root),
                "project_name": "DeskRelay",
                "agent_name": "Codex",
                "session_id": "codex-01",
                "objective": "Implement autonomy",
                "completed_tasks": ["phase 1"],
                "remaining_tasks": ["phase 2"],
                "execution_state": "in_progress",
                "decisions": "Use SQLite WAL",
                "known_problems": "None",
                "failed_attempts": "Tried raw shell",
                "test_results": "10 passed",
                "modified_files": ["src/deskrelay/core/autonomy.py"],
                "dependencies": ["python>=3.10"],
                "next_action": "Run phase 2",
            },
        )
        cp_claude = memory.save_v2(
            self.store,
            {
                "project_path": str(self.root),
                "agent_name": "Claude Code",
                "session_id": "claude-99",
                "objective": "Review docs",
                "next_action": "Finish README",
            },
        )
        spec_codex = validate_spec(
            {
                "agent_name": "Codex",
                "session_id": "codex-01",
                "argv": [sys.executable, "-c", "print('ok')"],
                "project_dir": str(self.root),
                "continuation_prompt": "Continue phase 2",
                "required_env": ["PATH"],
            }
        )
        p1 = memory.attach_proposal(self.store, cp_codex["checkpoint_id"], spec_codex)
        prop = memory.get_proposal(self.store, p1)
        parts = format_command_parts(prop)
        self.assertEqual(parts["agent_name"], "Codex")
        self.assertEqual(parts["session_id"], "codex-01")
        self.assertNotIn("claude-99", json.dumps(parts))
        self.assertNotEqual(cp_codex["checkpoint_id"], cp_claude["checkpoint_id"])

    def test_checkpoint_text_cannot_inject_commands_and_import_strips(self):
        with self.assertRaises(ValueError):
            memory.save_v2(
                self.store,
                {
                    "project_path": str(self.root),
                    "objective": "bad",
                    "next_action": "bad",
                    "resume_argv": [sys.executable, "-V"],
                },
            )
        saved = memory.save_v2(
            self.store,
            {
                "project_path": str(self.root),
                "agent_name": "Gemini CLI",
                "session_id": "gem-7",
                "objective": "rev 1",
                "next_action": "step 1",
            },
        )
        spec = validate_spec(
            {
                "agent_name": "Gemini CLI",
                "session_id": "gem-7",
                "argv": [sys.executable, "-V"],
                "project_dir": str(self.root),
            }
        )
        prop_id = memory.attach_proposal(self.store, saved["checkpoint_id"], spec)
        export_path = self.root / "export.json"
        memory.export_checkpoint(self.store, saved["checkpoint_id"], export_path)
        exported = json.loads(export_path.read_text(encoding="utf-8"))
        self.assertEqual(exported["proposals_reference_only"][0]["status"], "unapproved_reference_only")

        imported = memory.import_checkpoint(self.store, export_path)
        self.assertEqual(imported["checkpoint_id"], saved["checkpoint_id"])
        self.assertEqual(len(memory.list_proposals(self.store, checkpoint_id=saved["checkpoint_id"])), 1)
        memory.revoke_proposal(self.store, prop_id)
        self.assertEqual(memory.get_proposal(self.store, prop_id)["status"], "revoked")

    def test_revision_restore_preserves_history(self):
        r1 = memory.save_v2(
            self.store,
            {
                "project_path": str(self.root),
                "agent_name": "Custom",
                "session_id": "c-1",
                "objective": "first objective",
                "next_action": "first next",
            },
        )
        r2 = memory.save_v2(
            self.store,
            {
                "project_path": str(self.root),
                "agent_name": "Custom",
                "session_id": "c-1",
                "objective": "second objective",
                "next_action": "second next",
            },
            checkpoint_id=r1["checkpoint_id"],
        )
        r3 = memory.restore_revision(self.store, r1["checkpoint_id"], r1["revision_id"])
        self.assertEqual(r3["revision_no"], 3)
        cp = memory.get_checkpoint(self.store, r1["checkpoint_id"])
        self.assertEqual(cp["latest_revision"]["objective"], "first objective")
        self.assertEqual(len(memory.list_revisions(self.store, r1["checkpoint_id"])), 3)
        self.assertNotEqual(r2["digest"], r3["digest"])

    def test_v1_handoff_backfill_and_integrity(self):
        legacy_dir = self.root / "legacy"
        legacy_dir.mkdir()
        conn = sqlite3.connect(legacy_dir / "deskrelay.sqlite3")
        conn.executescript("""
            CREATE TABLE state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE events(time TEXT, name TEXT, result TEXT);
            CREATE TABLE handoffs(id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, saved TEXT NOT NULL, payload TEXT NOT NULL);
        """)
        payload = json.dumps(
            {
                "project": str(self.root),
                "name": "OldProj",
                "agent": "Codex",
                "reference": "old-42",
                "done": "Built",
                "current": "Halfway",
                "next": "Continue",
                "issues": "",
                "resume_argv": [sys.executable, "-V"],
            }
        )
        conn.execute(
            "INSERT INTO handoffs(project, saved, payload) VALUES (?,?,?)",
            (str(self.root), "2026-01-01 12:00", payload),
        )
        conn.commit()
        conn.close()

        migrated = Store(legacy_dir)
        self.addCleanup(migrated.db.close)
        self.assertEqual(migrated.get("schema_version"), SCHEMA_VERSION)
        ok, detail = migrated.check_integrity()
        self.assertTrue(ok, detail)
        cps = memory.list_checkpoints(migrated)
        self.assertEqual(len(cps), 1)
        self.assertEqual(cps[0]["agent_name"], "Codex")
        self.assertEqual(len(memory.list_proposals(migrated)), 1)
