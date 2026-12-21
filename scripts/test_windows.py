"""Run from a Windows checkout with Python 3.12 x64 and DeskRelay installed."""

import argparse
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def block_power(event, args):
    # Additional guard behind the mocks in the test suite.
    if event == "subprocess.Popen":
        program = str(args[0] or args[1]).split(".exe")[0].strip('"')
        if Path(program).name.lower() in {"shutdown", "logoff", "rundll32"}:
            raise AssertionError("Unexpected power command")
    if event == "ctypes.dlsym" and args[1] in {
        "LockWorkStation",
        "SetSuspendState",
        "ExitWindowsEx",
        "InitiateSystemShutdownExW",
    }:
        raise AssertionError("Unexpected power API")


def suite():
    sys.addaudithook(block_power)
    sys.path.insert(0, str(ROOT / "src"))
    tests = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    result = unittest.TextTestRunner(verbosity=2).run(tests)
    print(
        f"Tests={result.testsRun} failures={len(result.failures)} "
        f"errors={len(result.errors)} skipped={len(result.skipped)}"
    )
    return int(not result.testsRun or not result.wasSuccessful() or bool(result.skipped))


def live_media():
    from deskrelay.platforms.windows_media import sessions

    with ThreadPoolExecutor(max_workers=1) as pool:
        samples = pool.submit(sessions).result(timeout=15)
    print(f"GSMTC enumeration succeeded. Sessions returned: {len(samples)}")


def main():
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise SystemExit("Use 64-bit Python on Windows.")
    base = Path(os.environ["LOCALAPPDATA"])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, default=base / "Programs/DeskRelay/DeskRelay.exe")
    parser.add_argument("--stage", choices=["suite", "media"], help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.stage == "suite":
        return suite()
    if args.stage == "media":
        sys.path.insert(0, str(ROOT / "src"))
        live_media()
        return 0

    report = base / "DeskRelay" / "tests"
    report.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="run-", dir=report))
    print("Reports in", folder, flush=True)
    python = sys.executable
    stages = [
        ("suite", [python, __file__, "--stage", "suite"], 420),
        ("media", [python, __file__, "--stage", "media"], 45),
        ("source", [python, "launch.py", "--smoke-test"], 90),
        ("installed", [str(args.exe.resolve()), "--smoke-test"], 90),
    ]
    failures = []
    with tempfile.TemporaryDirectory() as temp:
        env = dict(
            os.environ,
            QT_QPA_PLATFORM="offscreen",
            LOCALAPPDATA=temp,
            PYTHONUTF8="1",
            CODEX_HOME=str(Path(temp) / "codex"),
        )
        for name, command, limit in stages:
            print("Running", name, flush=True)
            output = folder / f"{name}.txt"
            diagnostics = Path(temp) / "DeskRelay/logs/deskrelay.log"
            offset = diagnostics.stat().st_size if diagnostics.exists() else 0
            try:
                with output.open("wb") as log:
                    subprocess.run(
                        command,
                        cwd=ROOT,
                        env=env,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        check=True,
                        timeout=limit,
                    )
                if name in {"source", "installed"}:
                    marker = f"smoke passed frozen={name == 'installed'}"
                    data = diagnostics.read_bytes()[offset:]
                    if marker.encode() not in data:
                        raise RuntimeError(f"Missing {marker}")
            except (OSError, subprocess.SubprocessError, RuntimeError) as error:
                failures.append(name)
                print("FAIL", name, error)
            else:
                print("PASS", name)
            if output.exists():
                lines = output.read_text(encoding="utf-8", errors="replace").splitlines()
                for line in lines[-12 if name in failures else -1 :]:
                    print(line)
        if diagnostics.exists():
            (folder / "smoke.log").write_bytes(diagnostics.read_bytes())
    print("FAILED " + ", ".join(failures) if failures else "ALL STAGES PASSED")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
