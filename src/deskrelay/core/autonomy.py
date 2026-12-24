"""Core domain types for autonomous execution modes, agent specs, redaction, and formatting."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class ExecutionMode(str, Enum):
    """User-selected execution policy for AI session continuations."""

    MANUAL = "manual"
    AUTOMATIC = "automatic"
    FULLY_AUTONOMOUS = "fully_autonomous"


MODE_LABELS = {
    ExecutionMode.MANUAL: "Manuel mod",
    ExecutionMode.AUTOMATIC: "Otomatik mod",
    ExecutionMode.FULLY_AUTONOMOUS: "Tam otonom mod",
}

MODE_DESCRIPTIONS = {
    ExecutionMode.MANUAL: (
        "Her AI devam isteği çalıştırılmadan önce açık onayını ister. "
        "Komut, çalışma klasörü ve oturum bilgisi gösterilir."
    ),
    ExecutionMode.AUTOMATIC: (
        "Önceden onaylanmış devam komutu oturum açtıktan sonra bir kez otomatik çalışır. "
        "Aynı komut yinelenmez."
    ),
    ExecutionMode.FULLY_AUTONOMOUS: (
        "Açıkça kaydedilmiş arka plan çalıştırıcısı varsa, etkileşimsiz AI görevleri "
        "sistem açılışından sonra oturum açmadan da çalışabilir. Masaüstü gerektiren "
        "araçlar kullanıcı oturumuna ertelenir."
    ),
}

DEFAULT_AUTONOMY_SETTINGS: dict[str, Any] = {
    "autonomy_enabled": False,
    "autonomy_mode": ExecutionMode.MANUAL.value,
    "autonomy_max_restarts": 2,
    "autonomy_max_retries": 2,
    "autonomy_default_timeout": 3600,
    "autonomy_emergency_stop": False,
}

# Reject blank, wildcard, or generic "latest" selectors so DeskRelay never guesses a session.
_FORBIDDEN_SESSION_IDS = {
    "",
    "latest",
    "last",
    "recent",
    "most_recent",
    "most-recent",
    "auto",
    "any",
    "*",
    "?",
    "none",
    "null",
    "default",
    "current",
}

_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")

_SECRET_PATTERNS = (
    # Bearer / Basic authorization headers
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]{12,}"), r"\1[REDACTED]"),
    # Common provider API key prefixes
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "[REDACTED]"),
    # Discord / Slack webhooks
    (
        re.compile(r"https?://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\S+"),
        "[REDACTED_WEBHOOK]",
    ),
    (re.compile(r"https?://hooks\.slack\.com/services/\S+"), "[REDACTED_WEBHOOK]"),
    # Telegram bot token in URLs
    (re.compile(r"https?://api\.telegram\.org/bot[^/\s]+"), "https://api.telegram.org/bot[REDACTED]"),
    # Inline key=value secret flags
    (
        re.compile(
            r"(?i)(--?(?:token|api[-_]?key|secret|password|passwd|pass|auth[-_]?token|bot[-_]?token|webhook)\s*[=:]\s*)([^\s\"']+)"
        ),
        r"\1[REDACTED]",
    ),
)

_SECRET_FLAGS = {
    "--token",
    "--api-key",
    "--api_key",
    "--apikey",
    "--secret",
    "--password",
    "--passwd",
    "--pass",
    "--auth-token",
    "--bot-token",
    "--webhook",
    "--bearer",
    "-p",
}

_RUNTIME_SECRET_ENVS = ("DESKRELAY_RUN_KEY", "DESKRELAY_AGENT_TOKEN")


def parse_mode(value: Any) -> ExecutionMode:
    if isinstance(value, ExecutionMode):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        for mode in ExecutionMode:
            if mode.value == normalized:
                return mode
    raise ValueError(f"Unsupported execution mode: {value!r}")


def redact_text(text: str) -> str:
    """Remove known secret patterns and active DeskRelay runtime tokens from text."""
    if not text:
        return ""
    result = str(text)
    for env_name in _RUNTIME_SECRET_ENVS:
        secret = os.environ.get(env_name)
        if secret and len(secret) >= 6:
            result = result.replace(secret, "[REDACTED]")
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def redact_argv(argv: list[str] | tuple[str, ...]) -> list[str]:
    """Redact secret values from command arguments while preserving command structure."""
    redacted: list[str] = []
    hide_next = False
    for arg in argv:
        text = str(arg)
        if hide_next:
            redacted.append("[REDACTED]")
            hide_next = False
            continue
        low = text.lower()
        if low in _SECRET_FLAGS:
            redacted.append(text)
            hide_next = True
            continue
        if "=" in text:
            flag, _, value = text.partition("=")
            if flag.lower() in _SECRET_FLAGS and value:
                redacted.append(f"{flag}=[REDACTED]")
                continue
        redacted.append(redact_text(text))
    return redacted


def _contains_active_secret(values: list[str]) -> bool:
    secrets_to_check = [os.environ.get(k) for k in _RUNTIME_SECRET_ENVS]
    secrets_to_check = [s for s in secrets_to_check if s and len(s) >= 6]
    if not secrets_to_check:
        return False
    for item in values:
        for secret in secrets_to_check:
            if secret in item:
                return True
    return False


def _validate_printable(value: str, field_name: str, max_len: int, *, allow_empty: bool = False):
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be text")
    if "\0" in value:
        raise ValueError(f"{field_name} contains null byte")
    if len(value) > max_len:
        raise ValueError(f"{field_name} exceeds maximum length ({max_len})")
    stripped = value.strip()
    if not allow_empty and not stripped:
        raise ValueError(f"{field_name} is required")
    if stripped and not allow_empty and not all(ch.isprintable() for ch in stripped):
        raise ValueError(f"{field_name} must contain only printable characters")


def validate_session_id(session_id: str) -> str:
    _validate_printable(session_id, "session_id", 180)
    cleaned = session_id.strip()
    if cleaned.lower() in _FORBIDDEN_SESSION_IDS or any(c in cleaned for c in "*?"):
        raise ValueError(
            "session_id must explicitly identify a specific session; wildcards and 'latest' are forbidden"
        )
    if len(cleaned) < 2:
        raise ValueError("session_id is too short to uniquely identify a session")
    return cleaned


@dataclass(frozen=True)
class AgentContinuationSpec:
    """Explicit continuation command contract registered by the AI agent that did the work."""

    agent_name: str
    session_id: str
    executable: str
    argv: tuple[str, ...]
    project_dir: str
    working_dir: str
    continuation_prompt: str = ""
    required_env: tuple[str, ...] = field(default_factory=tuple)
    required_files: tuple[str, ...] = field(default_factory=tuple)
    requires_desktop: bool = False
    requires_network: bool = False
    auth_check_argv: tuple[str, ...] | None = None
    expected_completion: str = ""
    progress_summary: str = ""
    remaining_tasks: tuple[str, ...] = field(default_factory=tuple)
    timeout_sec: int = 3600

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_name": self.agent_name,
            "session_id": self.session_id,
            "executable": self.executable,
            "argv": list(self.argv),
            "project_dir": self.project_dir,
            "working_dir": self.working_dir,
            "continuation_prompt": self.continuation_prompt,
            "required_env": list(self.required_env),
            "required_files": list(self.required_files),
            "requires_desktop": self.requires_desktop,
            "requires_network": self.requires_network,
            "auth_check_argv": list(self.auth_check_argv) if self.auth_check_argv else None,
            "expected_completion": self.expected_completion,
            "progress_summary": self.progress_summary,
            "remaining_tasks": list(self.remaining_tasks),
            "timeout_sec": self.timeout_sec,
        }

    def digest(self) -> str:
        payload = json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


def validate_spec(data: dict[str, Any] | AgentContinuationSpec) -> AgentContinuationSpec:
    """Validate and resolve an agent-supplied continuation specification."""
    from ..services.restart import command as resolve_command

    if isinstance(data, AgentContinuationSpec):
        raw = data.to_dict()
    elif isinstance(data, dict):
        raw = data
    else:
        raise ValueError("Continuation spec must be a dictionary")

    agent_name = str(raw.get("agent_name") or raw.get("agent") or "").strip()
    _validate_printable(agent_name, "agent_name", 120)

    session_id = validate_session_id(str(raw.get("session_id") or raw.get("reference") or ""))

    project_raw = str(raw.get("project_dir") or raw.get("project") or "").strip()
    if not project_raw:
        raise ValueError("project_dir is required")
    project_dir = Path(project_raw).expanduser().resolve(strict=True)
    if not project_dir.is_dir():
        raise ValueError("project_dir must be an existing directory")

    working_raw = str(raw.get("working_dir") or raw.get("cwd") or project_dir).strip()
    working_dir = Path(working_raw).expanduser().resolve(strict=True)
    if not working_dir.is_dir():
        raise ValueError("working_dir must be an existing directory")

    raw_argv = raw.get("argv")
    if raw_argv is None:
        exe = raw.get("executable")
        args = raw.get("args", [])
        if not isinstance(exe, str) or not isinstance(args, list):
            raise ValueError("Provide either argv or executable + args")
        raw_argv = [exe, *args]
    if not isinstance(raw_argv, (list, tuple)) or not raw_argv:
        raise ValueError("argv must be a non-empty list of strings")

    resolved = resolve_command(list(raw_argv), working_dir)
    argv = tuple(resolved["argv"])
    executable = argv[0]

    prompt = str(raw.get("continuation_prompt") or raw.get("prompt") or "")
    _validate_printable(prompt, "continuation_prompt", 16384, allow_empty=True)

    required_env_raw = raw.get("required_env") or []
    if not isinstance(required_env_raw, (list, tuple)):
        raise ValueError("required_env must be a list of environment variable names")
    required_env: list[str] = []
    for name in required_env_raw:
        if not isinstance(name, str) or "=" in name or not _ENV_NAME_RE.fullmatch(name.strip()):
            raise ValueError(f"Invalid required_env variable name: {name!r}")
        if name.strip() not in required_env:
            required_env.append(name.strip())

    required_files_raw = raw.get("required_files") or []
    if not isinstance(required_files_raw, (list, tuple)) or not all(
        isinstance(p, str) and p.strip() and "\0" not in p for p in required_files_raw
    ):
        raise ValueError("required_files must be a list of file paths")
    required_files = tuple(p.strip() for p in required_files_raw)

    auth_check_raw = raw.get("auth_check_argv")
    auth_check_argv: tuple[str, ...] | None = None
    if auth_check_raw is not None:
        if not isinstance(auth_check_raw, (list, tuple)) or not auth_check_raw:
            raise ValueError("auth_check_argv must be a non-empty list or null")
        resolved_auth = resolve_command(list(auth_check_raw), working_dir)
        auth_check_argv = tuple(resolved_auth["argv"])

    expected_completion = str(raw.get("expected_completion") or "").strip()
    _validate_printable(expected_completion, "expected_completion", 4096, allow_empty=True)

    progress_summary = str(raw.get("progress_summary") or "").strip()
    _validate_printable(progress_summary, "progress_summary", 8192, allow_empty=True)

    remaining_raw = raw.get("remaining_tasks") or []
    if not isinstance(remaining_raw, (list, tuple)) or not all(
        isinstance(t, str) and "\0" not in t for t in remaining_raw
    ):
        raise ValueError("remaining_tasks must be a list of strings")
    remaining_tasks = tuple(t.strip() for t in remaining_raw if t.strip())

    timeout_sec = int(raw.get("timeout_sec", 3600))
    if not 10 <= timeout_sec <= 7 * 24 * 3600:
        raise ValueError("timeout_sec must be between 10 and 604800 seconds")

    requires_desktop = bool(raw.get("requires_desktop", False))
    requires_network = bool(raw.get("requires_network", False))

    check_values = [*argv, prompt, expected_completion, progress_summary]
    if auth_check_argv:
        check_values.extend(auth_check_argv)
    if _contains_active_secret(check_values):
        raise ValueError("Active DeskRelay token must not be embedded in continuation spec")

    return AgentContinuationSpec(
        agent_name=agent_name,
        session_id=session_id,
        executable=executable,
        argv=argv,
        project_dir=str(project_dir),
        working_dir=str(working_dir),
        continuation_prompt=prompt,
        required_env=tuple(required_env),
        required_files=required_files,
        requires_desktop=requires_desktop,
        requires_network=requires_network,
        auth_check_argv=auth_check_argv,
        expected_completion=expected_completion,
        progress_summary=progress_summary,
        remaining_tasks=remaining_tasks,
        timeout_sec=timeout_sec,
    )


def format_arguments_readable(argv: list[str] | tuple[str, ...]) -> str:
    """Format argv[1:] for human reading (never a raw JSON array)."""
    safe = redact_argv(argv)
    args = safe[1:] if len(safe) > 1 else []
    if not args:
        return "(none)"
    if os.name == "nt":
        return subprocess.list2cmdline(args)
    return " ".join(shlex.quote(a) for a in args)


def format_command_line(argv: list[str] | tuple[str, ...]) -> str:
    safe = redact_argv(argv)
    if not safe:
        return ""
    if os.name == "nt":
        return subprocess.list2cmdline(safe)
    return shlex.join(safe)


def format_command_parts(proposal: dict[str, Any]) -> dict[str, Any]:
    """Return visually separated fields for UI rendering of a continuation command."""
    argv = proposal.get("argv") or []
    if isinstance(argv, str):
        try:
            parsed = json.loads(argv)
            argv = parsed if isinstance(parsed, list) else [argv]
        except ValueError:
            argv = [argv]
    executable = proposal.get("executable") or (argv[0] if argv else "")
    safe_argv = redact_argv(argv)
    return {
        "agent_name": proposal.get("agent_name") or proposal.get("agent") or "",
        "session_id": proposal.get("session_id") or proposal.get("reference") or "",
        "executable": str(executable),
        "arguments_display": format_arguments_readable(safe_argv),
        "command_line": format_command_line(safe_argv),
        "project_dir": proposal.get("project_path") or proposal.get("project_dir") or "",
        "working_dir": proposal.get("working_dir") or proposal.get("cwd") or "",
        "prompt": redact_text(proposal.get("prompt") or proposal.get("continuation_prompt") or ""),
        "status": proposal.get("status") or "saved",
        "execution_mode": proposal.get("execution_mode") or ExecutionMode.MANUAL.value,
        "scheduled_time": proposal.get("scheduled_time") or proposal.get("updated_at") or "",
        "permission_status": proposal.get("permission_status") or "",
        "requires_desktop": bool(proposal.get("requires_desktop", False)),
        "requires_network": bool(proposal.get("requires_network", False)),
        "required_env": list(proposal.get("required_env") or []),
        "required_files": list(proposal.get("required_files") or []),
        "digest": proposal.get("approval_digest") or proposal.get("revision_digest") or "",
        "technical_argv": safe_argv,
    }
