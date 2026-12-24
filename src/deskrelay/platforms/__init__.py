import os
import platform
import subprocess
import sys
from pathlib import Path

import psutil

from ..core.environment import external_env
from ..diagnostics import failure, log
from ..i18n import tr


def desktop():
    system = platform.system()
    if system == "Windows":
        from .windows import Windows

        return Windows()
    if system == "Darwin":
        from .macos import Mac

        return Mac()
    if system == "Linux":
        from .linux import Linux

        return Linux()
    raise RuntimeError(tr("Desteklenmeyen sistem: ") + system)


def startup_args():
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return [(os.getenv("APPIMAGE") if sys.platform == "linux" else None) or str(exe), "--login"]
    if os.name == "nt" and exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")
    source = Path(__file__).resolve().parents[3] / "launch.py"
    if source.exists() and source.parent.joinpath("src/deskrelay").is_dir():
        return [str(exe), str(source), "--login"]
    return [str(exe), "-m", "deskrelay", "--login"]


class Desktop:
    unavailable = ""
    actions = ("notify", "lock", "sleep", "shutdown", "restart")

    def session(self):
        return f"{int(psutil.boot_time())}-{os.getenv('XDG_SESSION_ID', '')}"

    def power(self, action):
        subprocess.run(
            self.commands[action], check=True, timeout=15, capture_output=True, env=external_env()
        )

    def manual(self, path):
        return {"id": str(path), "name": path.stem}

    def restore(self, apps, excluded):
        windows = platform.system() == "Windows"

        def normalize(value):
            return value.strip('"').casefold() if windows else value

        excluded = {normalize(key) for key in excluded}
        live = {} if self.unavailable else {normalize(app["id"]): app for app in self.scan()}
        failures = []
        self.restore_errors = {}
        count = 0
        for app in apps:
            key = normalize(app["id"])
            if key in excluded:
                continue
            folders = [
                f
                for f in app.get("folders", [])
                if Path(f).is_absolute()
                and Path(f).is_dir()
                and f not in live.get(key, {}).get("folders", [])
            ]
            if key in live and not folders:
                continue
            try:
                self.launch(app["id"], list(dict.fromkeys(folders)))
                live[key] = {"folders": [*live.get(key, {}).get("folders", []), *folders]}
                count += 1
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                failure("restore launch", error)
                failures.append(app["name"])
                self.restore_errors[app["name"]] = tr(
                    "Erişim reddedildi"
                    if isinstance(error, PermissionError)
                    else "Dosya bulunamadı veya açılamıyor"
                )
        log.info("restore submitted=%d failed=%d", count, len(failures))
        return count, failures
