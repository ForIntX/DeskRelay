"""Tests for 4-tier AI permission management, hashed tokens, caps and revocation."""

import sys
import tempfile
import unittest
from pathlib import Path

from deskrelay.core.store import Store
from deskrelay.services import permissions
from deskrelay.services.permissions import PermissionLevel


class PermissionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.other = self.root / "other"
        self.other.mkdir()
        self.proj = self.root / "proj"
        self.proj.mkdir()
        self.store = Store(self.root)
        self.addCleanup(self.store.db.close)

    def test_token_hashed_and_authenticated(self):
        grant, token = permissions.create_grant(
            self.store,
            agent_name="Codex",
            permission_level=PermissionLevel.READ_ONLY,
            project_paths=[str(self.proj)],
        )
        raw_hash = self.store.db.execute(
            "SELECT token_hash FROM agent_grants WHERE id=?", (grant.id,)
        ).fetchone()[0]
        self.assertNotEqual(raw_hash, token)
        self.assertNotIn(token, raw_hash)
        authed = permissions.authenticate(self.store, token)
        self.assertEqual(authed.id, grant.id)
        with self.assertRaises(PermissionError):
            permissions.authenticate(self.store, "wrong-token")

    def test_tier_enforcement_and_anti_self_elevation(self):
        ro, _ = permissions.create_grant(
            self.store,
            agent_name="Viewer",
            permission_level=PermissionLevel.READ_ONLY,
            project_paths=[str(self.proj)],
        )
        self.assertTrue(permissions.authorize(self.store, ro, "read_context", project_path=self.proj).allowed)
        self.assertFalse(permissions.authorize(self.store, ro, "save_context", project_path=self.proj).allowed)
        self.assertFalse(permissions.authorize(self.store, ro, "power_action", power_action="restart").allowed)

        ar, _ = permissions.create_grant(
            self.store,
            agent_name="Helper",
            permission_level=PermissionLevel.APPROVAL_REQUIRED,
            project_paths=[str(self.proj)],
        )
        dec = permissions.authorize(self.store, ar, "register_proposal", project_path=self.proj)
        self.assertTrue(dec.allowed)
        self.assertTrue(dec.requires_approval)
        self.assertFalse(permissions.authorize(self.store, ar, "execute_continuation", project_path=self.proj).allowed)

        fa, _ = permissions.create_grant(
            self.store,
            agent_name="Trusted",
            permission_level=PermissionLevel.FULL_ACCESS_WORKFLOW,
            project_paths=[str(self.proj)],
            allowed_executables=[sys.executable],
            allow_power_actions=["restart"],
            max_executions=2,
            max_restarts=1,
        )
        # Cannot access outside project
        self.assertFalse(permissions.authorize(self.store, fa, "execute_continuation", project_path=self.other).allowed)
        # Cannot run unlisted executable
        self.assertFalse(
            permissions.authorize(
                self.store, fa, "execute_continuation", project_path=self.proj, executable="/bin/sh"
            ).allowed
        )
        # Can request permitted restart, cannot request shutdown
        self.assertTrue(
            permissions.authorize(
                self.store, fa, "power_action", project_path=self.proj, power_action="restart", needs_restart=True
            ).allowed
        )
        self.assertFalse(
            permissions.authorize(
                self.store, fa, "power_action", project_path=self.proj, power_action="shutdown"
            ).allowed
        )
        # Anti-self-elevation: even FULL_ACCESS_WORKFLOW cannot modify grants
        for forbidden in ("manage_grants", "create_grant", "elevate_permission", "disable_emergency_stop"):
            self.assertFalse(permissions.authorize(self.store, fa, forbidden).allowed)

    def test_one_time_limits_and_revocation(self):
        g, tok = permissions.create_grant(
            self.store,
            agent_name="OneShot",
            permission_level=PermissionLevel.TRUSTED_WORKFLOW,
            project_paths=[str(self.proj)],
            one_time=True,
            max_restarts=1,
        )
        consumed = permissions.consume_execution(self.store, g.id, restart=True)
        self.assertTrue(consumed.is_revoked)
        with self.assertRaises(PermissionError):
            permissions.authenticate(self.store, tok)

        g2, tok2 = permissions.create_grant(
            self.store,
            agent_name="Revocable",
            permission_level=PermissionLevel.TRUSTED_WORKFLOW,
            project_paths=[str(self.proj)],
        )
        permissions.revoke_grant(self.store, g2.id)
        with self.assertRaises(PermissionError):
            permissions.authenticate(self.store, tok2)
        self.assertFalse(permissions.authorize(self.store, g2, "read_context", project_path=self.proj).allowed)

    def test_unauthenticated_capped_and_revoke_all(self):
        self.assertTrue(permissions.authorize(self.store, None, "read_context").allowed)
        prop_dec = permissions.authorize(self.store, None, "register_proposal")
        self.assertTrue(prop_dec.allowed)
        self.assertTrue(prop_dec.requires_approval)
        self.assertFalse(permissions.authorize(self.store, None, "execute_continuation").allowed)

        permissions.create_grant(
            self.store,
            agent_name="A",
            permission_level=PermissionLevel.READ_ONLY,
            project_paths=[str(self.proj)],
        )
        permissions.create_grant(
            self.store,
            agent_name="B",
            permission_level=PermissionLevel.APPROVAL_REQUIRED,
            project_paths=[str(self.proj)],
        )
        self.assertEqual(permissions.revoke_all_grants(self.store), 2)
