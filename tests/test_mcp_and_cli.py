"""Tests for the zero-dependency stdio MCP server and CLI fallback."""

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from deskrelay.core.store import Store
from deskrelay.services import autonomy_cli, mcp_server, permissions
from deskrelay.services.permissions import PermissionLevel


class McpAndCliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = Store(self.root)
        self.addCleanup(self.store.db.close)

    def _rpc(self, server, method, params=None, req_id=1):
        return server.handle_message(
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
        )

    def test_mcp_initialize_and_tool_list(self):
        server = mcp_server.DeskRelayMCP(self.store)
        init = self._rpc(server, "initialize")
        self.assertEqual(init["result"]["serverInfo"]["name"], "DeskRelay")
        tools = self._rpc(server, "tools/list")["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertIn("read_project_context", names)
        self.assertIn("register_continuation_proposal", names)
        self.assertNotIn("run_shell", names)
        self.assertNotIn("create_grant", names)

    def test_mcp_full_agent_flow_and_permissions(self):
        _grant, token = permissions.create_grant(
            self.store,
            agent_name="Codex",
            permission_level=PermissionLevel.FULL_ACCESS_WORKFLOW,
            project_paths=[str(self.root)],
            allowed_executables=[sys.executable],
            allow_power_actions=["restart"],
        )
        server = mcp_server.DeskRelayMCP(self.store, agent_token=token)

        # Save context
        r_save = self._rpc(
            server,
            "tools/call",
            {
                "name": "save_project_context",
                "arguments": {
                    "project_path": str(self.root),
                    "agent_name": "Codex",
                    "session_id": "mcp-session-1",
                    "objective": "MCP test",
                    "next_action": "Register proposal",
                },
            },
        )
        self.assertFalse(r_save["result"]["isError"])
        cp_id = json.loads(r_save["result"]["content"][0]["text"])["checkpoint_id"]

        # Update progress
        r_upd = self._rpc(
            server,
            "tools/call",
            {
                "name": "update_task_progress",
                "arguments": {
                    "checkpoint_id": cp_id,
                    "completed_tasks": ["step 1"],
                    "remaining_tasks": ["step 2"],
                },
            },
        )
        self.assertFalse(r_upd["result"]["isError"])

        # Register proposal
        r_prop = self._rpc(
            server,
            "tools/call",
            {
                "name": "register_continuation_proposal",
                "arguments": {
                    "checkpoint_id": cp_id,
                    "agent_name": "Codex",
                    "session_id": "mcp-session-1",
                    "argv": [sys.executable, "-V"],
                    "project_dir": str(self.root),
                },
            },
        )
        self.assertFalse(r_prop["result"]["isError"])
        prop_id = json.loads(r_prop["result"]["content"][0]["text"])["proposal_id"]

        # Request action (manual mode by default -> requires_approval=True)
        r_req = self._rpc(
            server,
            "tools/call",
            {
                "name": "request_authorized_action",
                "arguments": {"proposal_id": prop_id, "power_action": "restart"},
            },
        )
        self.assertFalse(r_req["result"]["isError"])
        run_data = json.loads(r_req["result"]["content"][0]["text"])
        self.assertTrue(run_data["requires_approval"])

        # Report result & cancel
        r_rep = self._rpc(
            server,
            "tools/call",
            {
                "name": "report_execution_result",
                "arguments": {"run_id": run_data["run_id"], "summary": "Simulated OK"},
            },
        )
        self.assertFalse(r_rep["result"]["isError"])

        r_cancel = self._rpc(
            server,
            "tools/call",
            {
                "name": "cancel_pending_tasks",
                "arguments": {"run_id": run_data["run_id"]},
            },
        )
        self.assertFalse(r_cancel["result"]["isError"])

        # Read diagnostics
        r_diag = self._rpc(server, "tools/call", {"name": "read_diagnostics"})
        self.assertFalse(r_diag["result"]["isError"])
        self.assertIn("db_integrity", r_diag["result"]["content"][0]["text"])

    def test_mcp_read_only_denied_write(self):
        _g, tok = permissions.create_grant(
            self.store,
            agent_name="RO",
            permission_level=PermissionLevel.READ_ONLY,
            project_paths=[str(self.root)],
        )
        server = mcp_server.DeskRelayMCP(self.store, agent_token=tok)
        res = self._rpc(
            server,
            "tools/call",
            {
                "name": "save_project_context",
                "arguments": {
                    "project_path": str(self.root),
                    "objective": "blocked",
                    "next_action": "blocked",
                },
            },
        )
        self.assertTrue(res["result"]["isError"])

    def test_mcp_stdio_framing_and_cli_fallback(self):
        msg = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode("utf-8")
        inp = io.BytesIO(f"Content-Length: {len(msg)}\r\n\r\n".encode("ascii") + msg)
        out = io.BytesIO()
        self.assertEqual(mcp_server.serve_stdio(self.root, stdin=inp, stdout=out), 0)
        self.assertIn(b'"id": 7', out.getvalue())

        export_file = self.root / "status.json"
        self.assertEqual(
            autonomy_cli.cli(self.store, ["status", "--output", str(export_file)]), 0
        )
        status = json.loads(export_file.read_text(encoding="utf-8"))
        self.assertIn("db_integrity", status)
