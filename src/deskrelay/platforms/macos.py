import os
import plistlib
import subprocess
from pathlib import Path

from . import Desktop, startup_args


class Mac(Desktop):
    commands = {
        "restart": ["/usr/bin/osascript", "-e", 'tell application "System Events" to restart'],
        "shutdown": ["/usr/bin/osascript", "-e", 'tell application "System Events" to shut down'],
        "sleep": ["/usr/bin/pmset", "sleepnow"],
        "lock": [
            "/usr/bin/osascript",
            "-e",
            'tell application "System Events" to keystroke "q" using {control down, command down}',
        ],
    }

    def __init__(self):
        self.start = Path.home() / "Library/LaunchAgents/io.devam.desktop.plist"

    def scan(self):
        from AppKit import NSApplicationActivationPolicyRegular, NSWorkspace

        apps = {}
        for app in NSWorkspace.sharedWorkspace().runningApplications():
            if (
                app.activationPolicy() == NSApplicationActivationPolicyRegular
                and app.processIdentifier() != os.getpid()
                and app.bundleIdentifier() != "com.apple.finder"
                and app.bundleURL()
            ):
                path = str(app.bundleURL().path())
                apps[path] = {"id": path, "name": str(app.localizedName())}
        return sorted(apps.values(), key=lambda app: app["name"])

    def launch(self, key, folders):
        if not Path(key).is_absolute() or not key.endswith(".app") or not Path(key).is_dir():
            raise ValueError(key)
        subprocess.run(["/usr/bin/open", key], check=True, timeout=6)

    def enabled(self):
        return self.start.exists()

    def autostart(self, enabled):
        if enabled:
            self.start.parent.mkdir(parents=True, exist_ok=True)
            self.start.write_bytes(
                plistlib.dumps(
                    dict(Label="io.devam.desktop", ProgramArguments=startup_args(), RunAtLoad=True)
                )
            )
        else:
            self.start.unlink(missing_ok=True)
