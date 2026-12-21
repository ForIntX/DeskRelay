"""Install a Linux bundle for one user and retain the old desktop entries for rollback."""

import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def entry(binary, icon, name, argument=""):
    path = str(binary)
    for char in ("\\", '"', "`", "$"):
        path = path.replace(char, "\\" + char)
    path = path.replace("\\", "\\\\").replace("%", "%%")
    return f"""[Desktop Entry]
Type=Application
Name={name}
Exec="{path}"{argument}
Icon={icon}
Terminal=false
Categories=Utility;
"""


def install(project, data, config, shortcuts=False):
    source = project / "dist/DeskRelay"
    if not os.access(source / "DeskRelay", os.X_OK) or not (source / "_internal").is_dir():
        raise FileNotFoundError("Build the Linux bundle in dist/DeskRelay first.")
    base = data / "deskrelay-desktop"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup = Path(tempfile.mkdtemp(dir=base, prefix="backup-"))
    target = base / "current"
    old_menu = data / "applications/kaldigim-yer.desktop"
    old_login = config / "autostart/kaldigim-yer.desktop"
    previous_menu = old_menu.with_name("devam2.desktop")
    previous_login = old_login.with_name("devam2.desktop")
    menu = old_menu.with_name("deskrelay.desktop")
    login = old_login.with_name("deskrelay.desktop")
    legacy = [old_menu, old_login, previous_menu, previous_login]
    enabled = login.exists() or (
        not menu.exists()
        and (previous_login.exists() or (not previous_menu.exists() and old_login.exists()))
    )
    binary = target / "DeskRelay"
    icon = target / "deskrelay.png"
    entries = {menu: entry(binary, icon, "DeskRelay")}
    if enabled:
        entries[login] = entry(binary, icon, "DeskRelay", " --login")
    if shortcuts:
        folder = project / "shortcuts"
        legacy.extend([folder / "My Workspace.desktop", folder / "After Jobs Finish.desktop"])
        entries[folder / "DeskRelay.desktop"] = entries[menu]
    with tempfile.TemporaryDirectory(dir=base) as temp:
        bundle = Path(temp) / "bundle"
        shutil.copytree(source, bundle, symlinks=True)
        shutil.copy2(project / "packaging/deskrelay.png", bundle / "deskrelay.png")
        if target.exists():
            target.rename(backup / "bundle")
        moved = {}
        installed = []
        try:
            bundle.rename(target)
            for path in (*legacy, *entries):
                if path.exists():
                    dest = backup / path.parent.name / path.name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, dest)
                    moved[path] = dest
                    path.unlink()
            for path, content in entries.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                installed.append(path)
                path.write_text(content, encoding="utf-8")
                if path.parent.name == "shortcuts":
                    path.chmod(0o755)
                if shutil.which("desktop-file-validate"):
                    subprocess.run(["desktop-file-validate", path], check=True)
        except Exception:
            for path in installed:
                path.unlink(missing_ok=True)
            for path, dest in moved.items():
                shutil.copy2(dest, path)
            if target.exists():
                target.rename(Path(temp) / "failed")
            if (backup / "bundle").exists():
                (backup / "bundle").rename(target)
            raise
    return backup


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--shortcuts", action="store_true", help="Create one local launcher in the project directory"
    )
    args = parser.parse_args()
    home = Path.home()
    print(
        install(
            Path(__file__).resolve().parents[1],
            Path(os.getenv("XDG_DATA_HOME") or home / ".local/share"),
            Path(os.getenv("XDG_CONFIG_HOME") or home / ".config"),
            args.shortcuts,
        )
    )
