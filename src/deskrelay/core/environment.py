"""Keep PyInstaller's bundled libraries out of child processes."""

import os
import sys
from contextlib import contextmanager
from threading import RLock

_launch_lock = RLock()


def external_env():
    env = os.environ.copy()
    # Only the explicitly delegated job should inherit this run's grant.
    env.pop("DESKRELAY_RUN_KEY", None)
    if getattr(sys, "frozen", False):
        if sys.platform == "win32":
            base = os.path.normcase(os.path.normpath(sys._MEIPASS))
            env["PATH"] = os.pathsep.join(
                part
                for part in env.get("PATH", "").split(os.pathsep)
                if not (os.path.normcase(os.path.normpath(part.strip('"'))) + os.sep).startswith(
                    base + os.sep
                )
            )
        if "LD_LIBRARY_PATH_ORIG" in env:
            env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
        else:
            env.pop("LD_LIBRARY_PATH", None)
        for key in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
            env.pop(key, None)
    return env


@contextmanager
def external_program():
    """Do not pass PyInstaller's DLL directory to third-party Windows programs."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        yield
        return
    from ctypes import wintypes

    from ..platforms.win32 import bind, checked

    set_directory = bind("kernel32", "SetDllDirectoryW", wintypes.BOOL, wintypes.LPCWSTR)
    with _launch_lock:
        checked(set_directory(None))
        try:
            yield
        finally:
            checked(set_directory(sys._MEIPASS))
