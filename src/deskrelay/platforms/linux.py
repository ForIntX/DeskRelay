import configparser
import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..core.environment import external_env
from ..i18n import tr
from . import Desktop, startup_args


def local_folder(uri):
    if isinstance(uri, str) and uri.startswith("file:///"):
        path = unquote(urlsplit(uri).path)
        if Path(path).is_dir():
            return path


def config():
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")


def identify(output, keys):
    found, unknown = set(), set()
    for line in output.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        name = parts[2].lower()
        instance, _, group = name.partition(".")
        if group in (
            "deskrelay",
            "devam",
            "devam2",
            "nemo-desktop",
            "cinnamon",
            "deskrelay.py",
            "launch.py",
            "kaldigim-yer",
            "cinnamon-screensaver",
        ):
            continue
        app = keys.get(group) or keys.get(instance)
        if app:
            found.add(app)
        else:
            unknown.add(group or instance)
    return sorted(found), sorted(unknown)


def code_folders(output):
    # Match only a complete workspace name from a VS Code window.
    names = set()
    for line in output.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5 and parts[2].lower() == "code.code":
            fields = parts[4].rsplit(" - ", 2)
            if len(fields) >= 2 and fields[-1] == "Visual Studio Code":
                names.add(fields[-2])
    if not names:
        return []
    matches = {name: set() for name in names}
    base = config() / "Code/User/workspaceStorage"
    for file in base.glob("*/workspace.json"):
        try:
            data = json.loads(file.read_text())
            folder = local_folder(data.get("folder")) if isinstance(data, dict) else None
            if folder and Path(folder).name in names:
                matches[Path(folder).name].add(folder)
        except (ValueError, OSError):
            continue
    return sorted(next(iter(paths)) for paths in matches.values() if len(paths) == 1)


def nemo_folders():
    from PySide6.QtDBus import QDBusConnection, QDBusMessage

    query = QDBusMessage.createMethodCall(
        "org.freedesktop.FileManager1",
        "/org/freedesktop/FileManager1",
        "org.freedesktop.DBus.Properties",
        "Get",
    )
    query.setAutoStartService(False)
    query.setArguments(["org.freedesktop.FileManager1", "OpenLocations"])
    result = QDBusConnection.sessionBus().call(query, timeout=700)
    if result.type() != QDBusMessage.MessageType.ReplyMessage:
        return []
    value = result.arguments()[0]
    if hasattr(value, "variant"):
        value = value.variant()
    return sorted({p for uri in value if (p := local_folder(uri))})


class Linux(Desktop):
    commands = {
        "lock": ["loginctl", "lock-session"],
        "sleep": ["systemctl", "--check-inhibitors=yes", "--no-ask-password", "suspend"],
        "restart": ["systemctl", "--check-inhibitors=yes", "--no-ask-password", "reboot"],
        "shutdown": ["systemctl", "--check-inhibitors=yes", "--no-ask-password", "poweroff"],
    }

    def __init__(self):
        self.start = config() / "autostart/deskrelay.desktop"
        if (
            os.getenv("XDG_SESSION_TYPE") == "wayland"
            or not os.getenv("DISPLAY")
            or not shutil.which("wmctrl")
        ):
            self.unavailable = "Otomatik algılama için X11 ve wmctrl gerekiyor. Uygulama listesini elle oluşturabilirsin."
        self.files = {}
        matches = {}
        paths = [
            os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share",
            *os.getenv("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":"),
        ]
        for base in paths:
            for file in sorted((Path(base) / "applications").glob("*.desktop")):
                if file.name in self.files or file.name in (
                    "deskrelay.desktop",
                    "devam2.desktop",
                    "kaldigim-yer.desktop",
                ):
                    continue
                parser = configparser.ConfigParser(interpolation=None, strict=False)
                try:
                    parser.read(file, encoding="utf8")
                    entry = parser["Desktop Entry"]
                    if (
                        entry.get("Type") != "Application"
                        or entry.getboolean("Hidden", False)
                        or not entry.get("Exec")
                    ):
                        continue
                    exe = Path(shlex.split(entry["Exec"])[0]).name
                    self.files[file.name] = (
                        file,
                        entry.get("Name", file.stem),
                        entry.get("Icon", ""),
                    )
                    if (
                        entry.getboolean("NoDisplay", False)
                        and file.name != "org.gnome.Terminal.desktop"
                    ):
                        continue
                    for rank, key in enumerate(
                        (exe, file.stem.split(".")[-1], entry.get("StartupWMClass"), file.stem)
                    ):
                        if key and key.lower() not in (
                            "env",
                            "sh",
                            "java",
                            "python",
                            "python3",
                            "flatpak",
                            "tk",
                        ):
                            matches.setdefault(key.lower(), []).append((rank, file.name))
                except (configparser.Error, KeyError, ValueError, IndexError, OSError):
                    continue
        self.keys = {}
        for key, items in matches.items():
            best = max(items)[0]
            names = {i for score, i in items if score == best}
            if len(names) == 1:
                self.keys[key] = names.pop()

    def scan(self):
        if self.unavailable:
            raise RuntimeError(tr(self.unavailable))
        output = subprocess.check_output(
            ["wmctrl", "-lx"], timeout=3, errors="replace", env=external_env()
        )
        ids, _ = identify(output, self.keys)
        rows = []
        for key in ids:
            entry = self.manual(self.files[key][0])
            if key == "code.desktop":
                entry["folders"] = code_folders(output)
            elif key == "nemo.desktop":
                entry["folders"] = nemo_folders()
            rows.append(entry)
        return rows

    def manual(self, path):
        if path.name not in self.files or self.files[path.name][0] != path:
            raise ValueError(tr("Uygulama dizininden bir .desktop dosyası seç."))
        _, name, icon = self.files[path.name]
        return {"id": path.name, "name": name, "icon": icon}

    def launch(self, key, folders):
        if key not in self.files:
            raise ValueError(key)
        subprocess.run(
            ["gio", "launch", str(self.files[key][0]), *folders],
            timeout=6,
            check=True,
            env=external_env(),
        )

    def enabled(self):
        return self.start.exists()

    def autostart(self, enabled):
        if not enabled:
            self.start.unlink(missing_ok=True)
            return
        self.start.parent.mkdir(parents=True, exist_ok=True)

        def quote(arg):
            for ch in ("\\", '"', "`", "$"):
                arg = arg.replace(ch, "\\" + ch)
            return '"' + arg.replace("\\", "\\\\").replace("%", "%%") + '"'

        command = " ".join(map(quote, startup_args()))
        self.start.write_text(
            f"[Desktop Entry]\nName=DeskRelay\nType=Application\nExec={command}\nTerminal=false\n",
            encoding="utf8",
        )
