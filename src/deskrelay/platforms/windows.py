import ctypes
import os
import subprocess
from ctypes import wintypes
from pathlib import Path

import psutil

from ..i18n import tr
from . import Desktop, startup_args


class Windows(Desktop):
    commands = {"shutdown": ["shutdown.exe", "/s", "/t", "0"]}
    registry = r"Software\Microsoft\Windows\CurrentVersion\Run"

    def scan(self):
        user = ctypes.windll.user32
        rows = {}

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def visit(hwnd, _):
            handle = wintypes.HWND(hwnd)
            if user.IsWindowVisible(handle) and user.GetWindowTextLengthW(handle) > 0:
                pid = wintypes.DWORD()
                user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
                try:
                    exe = Path(psutil.Process(pid.value).exe())
                    if (
                        pid.value != os.getpid()
                        and exe.name.lower()
                        not in (
                            "explorer.exe",
                            "applicationframehost.exe",
                            "shellexperiencehost.exe",
                            "searchhost.exe",
                            "devam.exe",
                            "deskrelay.exe",
                        )
                        and exe.suffix.lower() == ".exe"
                    ):
                        rows[str(exe)] = self.manual(exe)
                except (OSError, psutil.Error):
                    pass
            return True

        if not user.EnumWindows(visit, 0):
            raise OSError(tr("Pencere listesi alınamadı."))
        return sorted(rows.values(), key=lambda r: r["name"])

    def launch(self, key, folders):
        path = Path(key)
        if not path.is_absolute() or path.suffix.lower() != ".exe" or not path.is_file():
            raise ValueError(key)
        subprocess.Popen([str(path)])

    def power(self, action):
        if action == "shutdown":
            return super().power(action)
        if action == "lock":
            ok = ctypes.windll.user32.LockWorkStation()
        elif action == "sleep":
            ok = ctypes.windll.powrprof.SetSuspendState(False, False, False)
        else:
            raise ValueError(action)
        if not ok:
            raise OSError(tr("Sistem isteği reddetti."))

    def enabled(self):
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.registry) as key:
                return bool(winreg.QueryValueEx(key, "Devam2")[0])
        except FileNotFoundError:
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
