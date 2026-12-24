"""Configurable local & optional external notifications plus redacted execution reports."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from enum import Enum
from typing import Any

from ..core.autonomy import redact_argv, redact_text
from ..core.credentials import CredentialStore, credential_store, get_secret_or_env
from ..diagnostics import log


class NotificationEvent(str, Enum):
    WORKFLOW_STARTED = "workflow_started"
    CONTINUATION_REGISTERED = "continuation_registered"
    RESTART_REQUESTED = "restart_requested"
    SHUTDOWN_REQUESTED = "shutdown_requested"
    SESSION_RESUMED = "session_resumed"
    AUTH_REQUIRED = "auth_required"
    TASK_COMPLETED = "task_completed"
    TASK_FAILED = "task_failed"
    WORKFLOW_COMPLETED = "workflow_completed"
    INTERVENTION_REQUIRED = "intervention_required"


DEFAULT_NOTIFICATION_PREFS: dict[str, Any] = {
    "local_enabled": True,
    "telegram_enabled": False,
    "telegram_chat_id": "",
    "discord_enabled": False,
    "webhook_enabled": False,
    "webhook_url": "",
    "events": {ev.value: True for ev in NotificationEvent},
}

SECRET_KEYS = {
    "telegram_bot_token": ("telegram_bot_token", "DESKRELAY_TELEGRAM_BOT_TOKEN"),
    "discord_webhook_url": ("discord_webhook_url", "DESKRELAY_DISCORD_WEBHOOK_URL"),
    "remote_webhook_token": ("remote_webhook_token", "DESKRELAY_WEBHOOK_TOKEN"),
}


def _http_post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> bool:
    if not url.lower().startswith("https://"):
        raise ValueError("External notification endpoints must use HTTPS")
    req_headers = {"Content-Type": "application/json", "User-Agent": "DeskRelay/2.0"}
    if headers:
        req_headers.update(headers)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return 200 <= resp.status < 300


def _local_notify_fallback(title: str, message: str) -> None:
    if sys.platform.startswith("linux") and shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", title, message],
                timeout=3,
                capture_output=True,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass


class NotificationService:
    """Dispatch redacted notifications to desktop and explicitly configured external providers."""

    def __init__(
        self,
        store,
        credentials: CredentialStore | None = None,
        local_callback: Callable[[str, str], None] | None = None,
    ):
        self.store = store
        self.credentials = credentials if credentials is not None else credential_store()
        self.local_callback = local_callback

    def prefs(self) -> dict[str, Any]:
        saved = self.store.get("notification_prefs", {})
        merged = {**DEFAULT_NOTIFICATION_PREFS, **(saved if isinstance(saved, dict) else {})}
        events = {ev.value: True for ev in NotificationEvent}
        if isinstance(merged.get("events"), dict):
            events.update({k: bool(v) for k, v in merged["events"].items()})
        merged["events"] = events
        return merged

    def save_prefs(self, updates: dict[str, Any]) -> dict[str, Any]:
        # Never persist secrets into SQLite notification_prefs.
        forbidden = {"telegram_bot_token", "discord_webhook_url", "remote_webhook_token", "token", "secret"}
        if set(updates) & forbidden:
            raise ValueError("Notification secrets must be stored in the OS credential store, not SQLite")
        current = self.prefs()
        current.update(updates)
        self.store.save(notification_prefs=current)
        return current

    def set_secret(self, name: str, value: str) -> None:
        if name not in SECRET_KEYS:
            raise ValueError(f"Unknown notification secret: {name}")
        key, _env = SECRET_KEYS[name]
        if not value.strip():
            self.credentials.delete_secret(key)
        else:
            self.credentials.set_secret(key, value.strip())

    def notify(
        self,
        event: NotificationEvent | str,
        title: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> dict[str, bool]:
        event_key = event.value if isinstance(event, NotificationEvent) else str(event)
        cfg = self.prefs()
        results: dict[str, bool] = {}
        if not cfg["events"].get(event_key, True):
            return results

        safe_title = redact_text(title)
        safe_msg = redact_text(message)

        if cfg.get("local_enabled", True):
            try:
                if self.local_callback is not None:
                    self.local_callback(safe_title, safe_msg)
                else:
                    _local_notify_fallback(safe_title, safe_msg)
                results["local"] = True
            except Exception:
                results["local"] = False

        if cfg.get("telegram_enabled") and cfg.get("telegram_chat_id"):
            token = get_secret_or_env(self.credentials, *SECRET_KEYS["telegram_bot_token"])
            if token:
                try:
                    url = f"https://api.telegram.org/bot{token}/sendMessage"
                    results["telegram"] = _http_post_json(
                        url,
                        {"chat_id": cfg["telegram_chat_id"], "text": f"{safe_title}\n{safe_msg}"},
                    )
                except (OSError, ValueError, urllib.error.URLError):
                    log.warning("telegram notification failed")
                    results["telegram"] = False

        if cfg.get("discord_enabled"):
            webhook_url = get_secret_or_env(self.credentials, *SECRET_KEYS["discord_webhook_url"])
            if webhook_url:
                try:
                    results["discord"] = _http_post_json(
                        webhook_url, {"content": f"**{safe_title}**\n{safe_msg}"}
                    )
                except (OSError, ValueError, urllib.error.URLError):
                    log.warning("discord notification failed")
                    results["discord"] = False

        if cfg.get("webhook_enabled") and cfg.get("webhook_url"):
            token = get_secret_or_env(self.credentials, *SECRET_KEYS["remote_webhook_token"])
            headers = {"Authorization": f"Bearer {token}"} if token else None
            try:
                results["webhook"] = _http_post_json(
                    str(cfg["webhook_url"]),
                    {
                        "event": event_key,
                        "title": safe_title,
                        "message": safe_msg,
                        "details": details or {},
                    },
                    headers=headers,
                )
            except (OSError, ValueError, urllib.error.URLError):
                log.warning("remote webhook notification failed")
                results["webhook"] = False

        return results


def build_execution_report(store, *, run_id: int | None = None, workflow_id: int | None = None) -> dict[str, Any]:
    """Build a structured, redacted final execution report for a run or workflow."""
    if workflow_id is not None:
        from .lifecycle import ContinuationManager
        from .workflows import WorkflowEngine

        wf = WorkflowEngine(store, ContinuationManager(store)).get_workflow(workflow_id)
        if not wf:
            raise ValueError("Workflow not found")
        completed = [s["title"] for s in wf["steps"] if s["state"] == "completed"]
        failed = [s["title"] for s in wf["steps"] if s["state"] == "failed"]
        remaining = [s["title"] for s in wf["steps"] if s["state"] in ("pending", "running", "waiting_for_approval")]
        commands = [
            redact_argv(s["payload"]["argv"])
            for s in wf["steps"]
            if s["type"] == "command" and s["payload"].get("argv")
        ]
        issues = [
            f"{s['key']}: {redact_text(s['error_summary'])}"
            for s in wf["steps"]
            if s["error_summary"]
        ]
        return {
            "type": "workflow",
            "id": wf["id"],
            "name": wf["name"],
            "final_state": wf["status"],
            "tasks_completed": completed,
            "tasks_failed": failed,
            "duration_sec": wf["report"].get("duration_sec", 0),
            "restart_count": wf["restarts_used"],
            "commands_executed": commands,
            "ai_agent": "",
            "test_results": "",
            "remaining_issues": issues or remaining,
        }

    if run_id is not None:
        from ..core import memory
        from .lifecycle import ContinuationManager

        run = ContinuationManager(store).get_run(run_id)
        if not run:
            raise ValueError("Continuation run not found")
        prop = memory.get_proposal(store, run["proposal_id"]) if run["proposal_id"] else {}
        cp = memory.get_checkpoint(store, prop["checkpoint_id"]) if prop.get("checkpoint_id") else None
        rev = cp.get("latest_revision") if cp else {}
        return {
            "type": "continuation_run",
            "id": run["id"],
            "name": prop.get("agent_name", "AI continuation"),
            "final_state": run["state"],
            "tasks_completed": rev.get("completed_tasks", []) if run["state"] == "completed" else [],
            "tasks_failed": [run["result_summary"]] if run["state"] == "failed" else [],
            "duration_sec": run["report"].get("duration_sec", 0),
            "restart_count": run["restart_count"],
            "commands_executed": [redact_argv(prop.get("argv", []))] if prop else [],
            "ai_agent": prop.get("agent_name", ""),
            "session_id": prop.get("session_id", ""),
            "test_results": redact_text(rev.get("test_results", "")),
            "remaining_issues": rev.get("remaining_tasks", []),
        }

    raise ValueError("Specify run_id or workflow_id")
