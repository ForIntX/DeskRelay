import ctypes
import os
import re
import subprocess
import threading
from collections import Counter
from ctypes import wintypes
from pathlib import Path

from ..core.environment import external_env, external_program
from ..diagnostics import failure, log
from ..i18n import tr
from . import Desktop, startup_args, win32

SYSTEM = {
    "applicationframehost.exe",
    "shellexperiencehost.exe",
    "searchhost.exe",
    "searchapp.exe",
    "startmenuexperiencehost.exe",
    "textinputhost.exe",
    "lockapp.exe",
    "sihost.exe",
    "dwm.exe",
    "svchost.exe",
    "runtimebroker.exe",
    "systemsettingsbroker.exe",
    "taskhostw.exe",
    "conhost.exe",
    "devam.exe",
    "deskrelay.exe",
}


class Windows(Desktop):
    commands = {
        "shutdown": ["shutdown.exe", "/s", "/t", "0"],
        "restart": ["shutdown.exe", "/r", "/t", "0"],
    }
    registry = r"Software\Microsoft\Windows\CurrentVersion\Run"

    def session(self):
        return win32.logon_id()

    def scan(self):
        if not hasattr(self, "api"):
            self.api = win32.WindowAPI()
        rows = {}
        skipped = Counter()
        for hwnd in win32.enum_handles():
            try:
                reason = self.api.exclusion(hwnd)
                if reason:
                    skipped[reason] += 1
                    continue
                pid = self.api.pid(hwnd)
                if not pid or pid == os.getpid():
                    skipped["self/system"] += 1
                    continue
                path, app = self.api.application(hwnd, pid)
                if (
                    path.name.lower() in SYSTEM
                    or not path.is_absolute()
                    or path.suffix.lower() != ".exe"
                ):
                    skipped["system"] += 1
                    continue
                if app and "!" in app:
                    key = "aumid:" + app
                elif not Path(path).is_file():
                    skipped["unavailable"] += 1
                    continue
                else:
                    key = str(path)
                if key.casefold() in rows:
                    skipped["duplicate"] += 1
                    continue
                rows[key.casefold()] = {"id": key, "name": path.stem}
            except (OSError, ValueError) as error:
                skipped["inaccessible"] += 1
                failure("window skipped", error)
        log.info("workspace applications=%d excluded=%s", len(rows), dict(skipped))
        return sorted(rows.values(), key=lambda row: (row["name"].casefold(), row["id"]))

    def launch(self, key, folders):
        if key.startswith("aumid:"):
            app = key[6:]
            if not re.fullmatch(r"[\w.-]+![\w.-]+", app):
                raise ValueError("Invalid application identity")
            with external_program():
                os.startfile("shell:AppsFolder\\" + app)
            return
        if key.startswith("folder:"):
            path = Path(key[7:])
            if not path.is_absolute() or not path.is_dir():
                raise FileNotFoundError(tr("Klasör bulunamadı"))
            with external_program():
                os.startfile(str(path))
            return
        path = Path(key[1:-1] if key.startswith('"') and key.endswith('"') else key)
        if (
            not path.is_absolute()
            or path.suffix.lower() != ".exe"
            or not path.is_file()
            or path.name.lower() in SYSTEM
        ):
            raise ValueError("Unavailable executable")
        with external_program():
            args = [str(path)]
            if path.name.lower() in {"explorer.exe", "code.exe", "code - insiders.exe"}:
                args.extend(
                    str(Path(f)) for f in folders if Path(f).is_absolute() and Path(f).is_dir()
                )
            process = subprocess.Popen(args, cwd=path.parent, env=external_env())
        # Keep the Windows process handle alive until the launched app exits.
        threading.Thread(target=process.wait, daemon=True).start()

    def power(self, action):
        try:
            if action in ("shutdown", "restart"):
                cmd = self.commands[action].copy()
                if os.name == "nt":
                    cmd[0] = str(Path(os.environ["SystemRoot"]) / "System32" / "shutdown.exe")
                result = subprocess.run(
                    cmd,
                    check=True,
                    capture_output=True,
                    timeout=15,
                    env=external_env(),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                log.info("%s accepted returncode=%s", action, result.returncode)
            elif action == "lock":
                win32.checked(win32.bind("user32", "LockWorkStation", wintypes.BOOL)())
            elif action == "sleep":
                suspend = win32.bind(
                    "powrprof", "SetSuspendState", ctypes.c_ubyte, *([ctypes.c_ubyte] * 3)
                )
                with win32.sleep_permission():
                    win32.checked(suspend(False, False, False))
            else:
                raise ValueError(action)
        except subprocess.TimeoutExpired as error:
            failure("shutdown timeout", error)
            raise RuntimeError(tr("Windows yanıt vermedi. İstek tekrar gönderilmedi.")) from error
        except (OSError, subprocess.CalledProcessError) as error:
            failure("power denied", error)
            if isinstance(error, subprocess.CalledProcessError):
                code = error.returncode
                detail = (
                    (error.stderr or error.stdout or b"")
                    .decode("oem" if os.name == "nt" else "utf-8", errors="replace")
                    .strip()
                )
            else:
                code = getattr(error, "winerror", None) or error.errno
                detail = error.strerror
            message = tr("Windows isteği başarısız oldu (kod {code}).", code=code)
            if code in (5, 1300, 1314):
                message += " " + tr("Windows bu işlem için izin vermedi.")
            raise RuntimeError(message + " " + (detail or "")[:300]) from error

    def enabled(self):
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.registry) as key:
                return bool(winreg.QueryValueEx(key, "Devam2")[0])
        except FileNotFoundError:
            return False
        except OSError as error:
            failure("startup setting read", error)
            self.startup_error = tr(
                "Windows isteği başarısız oldu (kod {code}).",
                code=getattr(error, "winerror", None) or error.errno,
            )
            return False

    def autostart(self, enabled):
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.registry) as key:
            if enabled:
                winreg.SetValueEx(
                    key, "Devam2", 0, winreg.REG_SZ, subprocess.list2cmdline(startup_args())
                )
            elif self.enabled():
                winreg.DeleteValue(key, "Devam2")
