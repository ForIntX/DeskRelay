"""Build DeskRelay with a fixed, visible package ID shared by the release matrix."""

import os
import runpy
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

BUILD_INFO = Path(__file__).resolve().parents[1] / "src/deskrelay/build_info.py"


def package_number(path, *, advance=False):
    number = runpy.run_path(str(path))["PACKAGE_NUMBER"]
    if type(number) is not int or number < 1:
        raise ValueError("Expected a positive DeskRelay package number")
    if advance:
        text = path.read_text(encoding="utf-8")
        old = f"PACKAGE_NUMBER = {number}"
        if text.count(old) != 1:
            raise ValueError("Could not update DeskRelay package number")
        number += 1
        path.write_text(text.replace(old, f"PACKAGE_NUMBER = {number}"), encoding="utf-8")
    return str(number)


def main():
    if sys.argv[1:] == ["--next-package"]:
        print("DeskRelay package", package_number(BUILD_INFO, advance=True))
        return
    code = package_number(BUILD_INFO)
    print(f"DeskRelay build {code}", flush=True)
    with TemporaryDirectory(prefix="deskrelay-build-") as folder:
        stamp = Path(folder, "deskrelay-build.txt")
        stamp.write_text(code, encoding="ascii")
        args = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--windowed",
            "--name",
            "DeskRelay",
            "--paths",
            "src",
            "--add-data",
            f"{stamp}{os.pathsep}.",
        ]
        if sys.platform == "win32":
            args += ["--collect-all", "winrt"]
        subprocess.run([*args, *sys.argv[1:], "launch.py"], check=True)


if __name__ == "__main__":
    main()
