"""Cross-platform background execution inspection and user-level runner enrollment."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.environment import external_env
from ..diagnostics import failure, log


@dataclass(frozen=True)
class BackgroundStatus:
    os_name: str
    session_type: str
    desktop_available: bool
    user_logged_in: bool
    home_encrypted_or_locked: bool
    autostart_enabled: bool
    runner_installed: bool
    runner_active: bool
    pre_login_supported: bool
    pre_login_enabled: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "os_name": self.os_name,
            "session_type": self.session_type,
            "desktop_available": self.desktop_available,
            "user_logged_in": self.user_logged_in,
            "home_encrypted_or_locked": self.home_encrypted_or_locked,
            "autostart_enabled": self.autostart_enabled,
            "runner_installed": self.runner_installed,
            "runner_active": self.runner_active,
            "pre_login_supported": self.pre_login_supported,
            "pre_login_enabled": self.pre_login_enabled,
            "reasons": list(self.reasons),
        }


def runner_args() -> list[str]:
    """Build the command-line invocation for the headless autonomous runner."""
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        target = (os.getenv("APPIMAGE") if sys.platform == "linux" else None) or str(exe)
        return [target, "--autonomous-runner"]
    if os.name == "nt" and exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")
    source = Path(__file__).resolve().parents[3] / "launch.py"
    if source.exists() and source.parent.joinpath("src/deskrelay").is_dir():
        return [str(exe), str(source), "--autonomous-runner"]
    return [str(exe), "-m", "deskrelay", "--autonomous-runner"]


class BackgroundManager(ABC):
    @abstractmethod
    def status(self, desktop=None) -> BackgroundStatus:
        """Inspect boot/login/desktop/runner/pre-login capability without modifying state."""

    @abstractmethod
    def install_runner(self, *, pre_login: bool = False) -> tuple[bool, str]:
        """Install user-level background execution unit."""

    @abstractmethod
    def uninstall_runner(self) -> tuple[bool, str]:
        """Remove user-level background execution unit."""

    def enable_pre_login(self) -> tuple[bool, str]:
        return False, "Pre-login background execution is not supported on this platform."


class LinuxBackground(BackgroundManager):
    """systemd user-service + optional linger enrollment (never requires root directly)."""

    UNIT_NAME = "deskrelay-autonomous.service"

    def __init__(self):
        cfg = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
        self.unit_path = cfg / "systemd/user" / self.UNIT_NAME

    def _systemd_available(self) -> bool:
        if not shutil.which("systemctl"):
            return False
        try:
            proc = subprocess.run(
                ["systemctl", "--user", "is-system-running"],
                capture_output=True,
                text=True,
                timeout=3,
                env=external_env(),
                check=False,
            )
            return proc.stdout.strip() in ("running", "degraded", "starting")
        except (OSError, subprocess.SubprocessError):
            return False

    def _linger_enabled(self) -> bool:
        if not shutil.which("loginctl"):
            return False
        user = os.getenv("USER") or os.getenv("LOGNAME") or ""
        if not user:
            return False
        try:
            proc = subprocess.run(
                ["loginctl", "show-user", user, "-p", "Linger", "--value"],
                capture_output=True,
                text=True,
                timeout=3,
                env=external_env(),
                check=False,
            )
            return proc.returncode == 0 and proc.stdout.strip().lower() == "yes"
        except (OSError, subprocess.SubprocessError):
            return False

    def _runner_active(self) -> bool:
        if not shutil.which("systemctl") or not self.unit_path.exists():
            return False
        try:
            proc = subprocess.run(
                ["systemctl", "--user", "is-active", self.UNIT_NAME],
                capture_output=True,
                text=True,
                timeout=3,
                env=external_env(),
                check=False,
            )
            return proc.returncode == 0 and proc.stdout.strip() == "active"
        except (OSError, subprocess.SubprocessError):
            return False

    def _encrypted_home(self) -> bool:
        home = str(Path.home())
        if (Path.home() / ".ecryptfs").exists():
            return True
        mounts = Path("/proc/mounts")
        if mounts.is_file():
            try:
                for line in mounts.read_text(encoding="utf-8", errors="ignore").splitlines():
                    parts = line.split()
                    if len(parts) >= 3 and parts[2] == "ecryptfs" and parts[1].startswith(home):
                        return True
            except OSError:
                pass
        return False

    def _session_info(self) -> tuple[str, bool, bool]:
        session_type = (os.getenv("XDG_SESSION_TYPE") or "").lower()
        has_display = bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))
        if not session_type:
            session_type = "wayland" if os.getenv("WAYLAND_DISPLAY") else "x11" if os.getenv("DISPLAY") else "headless"
        logged_in = bool(os.getenv("XDG_SESSION_ID") or has_display)
        return session_type, has_display, logged_in

    def render_unit(self, args: list[str] | None = None) -> str:
        cmd_parts = args or runner_args()

        def quote_systemd(arg: str) -> str:
            escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
            return f'"{escaped}"'

        exec_line = " ".join(quote_systemd(part) for part in cmd_parts)
        return (
            "[Unit]\n"
            "Description=DeskRelay Autonomous Continuation Runner\n"
            "After=network-online.target\n"
            "\n"
            "[Service]\n"
            "Type=simple\n"
            f"ExecStart={exec_line}\n"
            "Restart=on-failure\n"
            "RestartSec=15\n"
            "\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        )

    def status(self, desktop=None) -> BackgroundStatus:
        reasons: list[str] = []
        session_type, desktop_ok, logged_in = self._session_info()
        systemd_ok = self._systemd_available()
        linger = self._linger_enabled()
        encrypted = self._encrypted_home()
        installed = self.unit_path.exists()
        active = self._runner_active() if installed else False
        autostart_ok = bool(desktop.enabled()) if desktop is not None else False

        if not systemd_ok:
            reasons.append("systemd user session is not available; background runner cannot be managed automatically.")
        if not linger:
            reasons.append("User lingering is disabled (Linger=no). Pre-login execution requires 'loginctl enable-linger'.")
        if encrypted:
            reasons.append("Encrypted home directory detected. Pre-login execution may be unavailable until you sign in.")
        if session_type == "wayland":
            reasons.append("Wayland session detected. Interactive desktop discovery is limited, but CLI/headless continuations work.")
        if not desktop_ok:
            reasons.append("No graphical display detected. Tasks requiring a desktop will wait for a user session.")
        if not autostart_ok:
            reasons.append("Start DeskRelay at sign-in is disabled in Settings.")

        return BackgroundStatus(
            os_name="linux",
            session_type=session_type,
            desktop_available=desktop_ok,
            user_logged_in=logged_in,
            home_encrypted_or_locked=encrypted,
            autostart_enabled=autostart_ok,
            runner_installed=installed,
            runner_active=active,
            pre_login_supported=systemd_ok and not encrypted,
            pre_login_enabled=systemd_ok and linger and installed and not encrypted,
            reasons=tuple(reasons),
        )

    def install_runner(self, *, pre_login: bool = False) -> tuple[bool, str]:
        if not self._systemd_available():
            return False, "systemd --user is unavailable on this system."
        try:
            self.unit_path.parent.mkdir(parents=True, exist_ok=True)
            self.unit_path.write_text(self.render_unit(), encoding="utf-8")
            subprocess.run(
                ["systemctl", "--user", "daemon-reload"],
                check=True,
                capture_output=True,
                timeout=10,
                env=external_env(),
            )
            subprocess.run(
                ["systemctl", "--user", "enable", "--now", self.UNIT_NAME],
                check=True,
                capture_output=True,
                timeout=10,
                env=external_env(),
            )
            log.info("linux autonomous systemd user unit enabled")
            if pre_login:
                ok, msg = self.enable_pre_login()
                if not ok:
                    return True, f"User runner installed, but pre-login linger was not enabled: {msg}"
            return True, "DeskRelay autonomous runner service installed and enabled."
        except (OSError, subprocess.SubprocessError) as error:
            failure("install linux runner", error)
            return False, f"Could not install systemd user service ({type(error).__name__})."

    def uninstall_runner(self) -> tuple[bool, str]:
        try:
            if shutil.which("systemctl"):
                subprocess.run(
                    ["systemctl", "--user", "disable", "--now", self.UNIT_NAME],
                    capture_output=True,
                    timeout=10,
                    env=external_env(),
                    check=False,
                )
            self.unit_path.unlink(missing_ok=True)
            if shutil.which("systemctl"):
                subprocess.run(
                    ["systemctl", "--user", "daemon-reload"],
                    capture_output=True,
                    timeout=10,
                    env=external_env(),
                    check=False,
                )
            log.info("linux autonomous systemd user unit removed")
            return True, "DeskRelay autonomous runner service removed."
        except (OSError, subprocess.SubprocessError) as error:
            failure("uninstall linux runner", error)
            return False, f"Could not remove systemd user service ({type(error).__name__})."

    def enable_pre_login(self) -> tuple[bool, str]:
        if not shutil.which("loginctl"):
            return False, "loginctl is not available."
        user = os.getenv("USER") or os.getenv("LOGNAME") or ""
        if not user:
            return False, "Could not determine current username."
        if self._encrypted_home():
            return False, "Encrypted home directory detected; pre-login execution is unsafe/unavailable."
        try:
            proc = subprocess.run(
                ["loginctl", "enable-linger", user],
                capture_output=True,
                text=True,
                timeout=10,
                env=external_env(),
                check=False,
            )
            if proc.returncode == 0:
                log.info("linux user linger enabled")
                return True, f"Pre-login lingering enabled for {user}."
            return (
                False,
                f"System denied enable-linger (code {proc.returncode}). Run manually if authorized: loginctl enable-linger {user}",
            )
        except (OSError, subprocess.SubprocessError) as error:
            return False, f"Failed to run loginctl ({type(error).__name__})."


class WindowsBackground(BackgroundManager):
    """Windows Task Scheduler integration (ONLOGON + optional S4U ONSTART, no passwords)."""

    LOGON_TASK = "DeskRelay-Autonomous-Logon"
    STARTUP_TASK = "DeskRelay-Autonomous-Startup"

    def _task_exists(self, name: str) -> bool:
        try:
            proc = subprocess.run(
                ["schtasks.exe", "/Query", "/TN", name],
                capture_output=True,
                timeout=8,
                env=external_env(),
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def render_task_xml(self, *, pre_login: bool, args: list[str] | None = None) -> str:
        """Build a least-privilege Task Scheduler XML definition without plaintext passwords."""
        cmd_parts = args or runner_args()
        command = cmd_parts[0]
        arguments = subprocess.list2cmdline(cmd_parts[1:]) if len(cmd_parts) > 1 else ""
        ns = "http://schemas.microsoft.com/windows/2004/02/mit/task"
        task = ET.Element("Task", {"version": "1.2", "xmlns": ns})
        reg = ET.SubElement(task, "RegistrationInfo")
        ET.SubElement(reg, "Description").text = "DeskRelay Autonomous Continuation Runner"

        triggers = ET.SubElement(task, "Triggers")
        if pre_login:
            ET.SubElement(ET.SubElement(triggers, "BootTrigger"), "Enabled").text = "true"
        else:
            ET.SubElement(ET.SubElement(triggers, "LogonTrigger"), "Enabled").text = "true"

        principals = ET.SubElement(task, "Principals")
        principal = ET.SubElement(principals, "Principal", {"id": "Author"})
        ET.SubElement(principal, "LogonType").text = "S4U" if pre_login else "InteractiveToken"
        ET.SubElement(principal, "RunLevel").text = "LeastPrivilege"

        settings = ET.SubElement(task, "Settings")
        ET.SubElement(settings, "DisallowStartIfOnBatteries").text = "false"
        ET.SubElement(settings, "StopIfGoingOnBatteries").text = "false"
        ET.SubElement(settings, "ExecutionTimeLimit").text = "PT0S"
        ET.SubElement(settings, "MultipleInstancesPolicy").text = "IgnoreNew"

        actions = ET.SubElement(task, "Actions", {"Context": "Author"})
        exec_el = ET.SubElement(actions, "Exec")
        ET.SubElement(exec_el, "Command").text = command
        if arguments:
            ET.SubElement(exec_el, "Arguments").text = arguments

        return '<?xml version="1.0" encoding="UTF-16"?>\n' + ET.tostring(
            task, encoding="unicode"
        )

    def _interactive_desktop(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            import ctypes

            session_id = ctypes.c_ulong(0)
            kernel = ctypes.windll.kernel32
            if kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session_id)):
                return session_id.value > 0
            return False
        except Exception:
            return False

    def status(self, desktop=None) -> BackgroundStatus:
        reasons: list[str] = []
        desktop_ok = self._interactive_desktop()
        logon_ok = self._task_exists(self.LOGON_TASK) if sys.platform == "win32" else False
        startup_ok = self._task_exists(self.STARTUP_TASK) if sys.platform == "win32" else False
        autostart_ok = bool(desktop.enabled()) if desktop is not None else False
        if not desktop_ok:
            reasons.append("Non-interactive Windows session detected. Desktop tasks will wait for sign-in.")
        if not startup_ok:
            reasons.append("Pre-login S4U startup task is not enrolled. Sign-in execution is used by default.")
        else:
            reasons.append("S4U pre-login tasks cannot access DPAPI-encrypted user credentials or desktop windows.")
        if not autostart_ok:
            reasons.append("Start DeskRelay at sign-in is disabled in Settings.")
        return BackgroundStatus(
            os_name="windows",
            session_type="win-interactive" if desktop_ok else "win-service",
            desktop_available=desktop_ok,
            user_logged_in=desktop_ok,
            home_encrypted_or_locked=False,
            autostart_enabled=autostart_ok,
            runner_installed=logon_ok or startup_ok,
            runner_active=logon_ok or startup_ok,
            pre_login_supported=sys.platform == "win32",
            pre_login_enabled=startup_ok,
            reasons=tuple(reasons),
        )

    def install_runner(self, *, pre_login: bool = False) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "Windows Task Scheduler is only available on Windows."
        from tempfile import NamedTemporaryFile

        task_name = self.STARTUP_TASK if pre_login else self.LOGON_TASK
        xml_text = self.render_task_xml(pre_login=pre_login)
        try:
            with NamedTemporaryFile("w", suffix=".xml", encoding="utf-16", delete=False) as tmp:
                tmp.write(xml_text)
                xml_path = tmp.name
            try:
                proc = subprocess.run(
                    ["schtasks.exe", "/Create", "/TN", task_name, "/XML", xml_path, "/F"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    env=external_env(),
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            finally:
                Path(xml_path).unlink(missing_ok=True)
            if proc.returncode == 0:
                log.info("windows scheduled task registered task=%s", task_name)
                return True, f"Windows scheduled task '{task_name}' installed."
            return False, f"schtasks failed (code {proc.returncode}). Standard user permissions may restrict ONSTART tasks."
        except (OSError, subprocess.SubprocessError) as error:
            failure("install windows runner", error)
            return False, f"Could not create scheduled task ({type(error).__name__})."

    def uninstall_runner(self) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "Windows Task Scheduler is only available on Windows."
        errors = []
        for task_name in (self.LOGON_TASK, self.STARTUP_TASK):
            proc = subprocess.run(
                ["schtasks.exe", "/Delete", "/TN", task_name, "/F"],
                capture_output=True,
                timeout=10,
                env=external_env(),
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode not in (0, 1):
                errors.append(task_name)
        if errors:
            return False, f"Could not remove task(s): {', '.join(errors)}"
        return True, "DeskRelay Windows scheduled tasks removed."

    def enable_pre_login(self) -> tuple[bool, str]:
        return self.install_runner(pre_login=True)


class MacBackground(BackgroundManager):
    """macOS LaunchAgent support (sign-in only; FileVault/pre-login limitations documented)."""

    LABEL = "io.deskrelay.autonomous"

    def __init__(self):
        self.plist_path = Path.home() / "Library/LaunchAgents" / f"{self.LABEL}.plist"

    def status(self, desktop=None) -> BackgroundStatus:
        installed = self.plist_path.exists()
        autostart_ok = bool(desktop.enabled()) if desktop is not None else False
        reasons = [
            "macOS LaunchAgents run after user sign-in; pre-login execution is not supported without FileVault unlock and system daemons."
        ]
        if not autostart_ok:
            reasons.append("Start DeskRelay at sign-in is disabled in Settings.")
        return BackgroundStatus(
            os_name="macos",
            session_type="macos-gui",
            desktop_available=sys.platform == "darwin",
            user_logged_in=True,
            home_encrypted_or_locked=False,
            autostart_enabled=autostart_ok,
            runner_installed=installed,
            runner_active=installed,
            pre_login_supported=False,
            pre_login_enabled=False,
            reasons=tuple(reasons),
        )

    def install_runner(self, *, pre_login: bool = False) -> tuple[bool, str]:
        if pre_login:
            return False, "macOS pre-login user-agent execution is not supported."
        try:
            self.plist_path.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "Label": self.LABEL,
                "ProgramArguments": runner_args(),
                "RunAtLoad": True,
                "KeepAlive": False,
            }
            self.plist_path.write_bytes(plistlib.dumps(data))
            return True, "macOS autonomous LaunchAgent installed."
        except OSError as error:
            return False, f"Could not write LaunchAgent ({type(error).__name__})."

    def uninstall_runner(self) -> tuple[bool, str]:
        self.plist_path.unlink(missing_ok=True)
        return True, "macOS autonomous LaunchAgent removed."


def background_manager() -> BackgroundManager:
    if sys.platform == "win32":
        return WindowsBackground()
    if sys.platform == "darwin":
        return MacBackground()
    return LinuxBackground()
