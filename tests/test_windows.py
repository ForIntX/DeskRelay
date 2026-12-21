import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import Mock, patch

from deskrelay import diagnostics
from deskrelay.platforms import win32
from deskrelay.platforms.windows import Windows


class WindowsTests(unittest.TestCase):
    def test_visible_apps_and_identity(self):
        backend = Windows()
        api = backend.api = Mock()
        api.exclusion.side_effect = lambda h: "tool" if h == 8 else None
        api.pid.side_effect = lambda h: os.getpid() if h == 7 else h + 1000000

        def resolve(h, pid):
            if h == 1:
                raise PermissionError("inaccessible")
            name = {
                2: "Editor",
                3: "EDITOR",
                4: "SearchHost",
                5: "DeskRelay",
                6: "Photo",
                9: "Explorer",
            }[h]
            return PureWindowsPath("C:/Apps/" + name + ".exe"), "Family_123!Photo" if h == 6 else ""

        api.application.side_effect = resolve
        with (
            patch.object(win32, "enum_handles", return_value=range(1, 10)),
            patch.object(Path, "is_file", return_value=True),
        ):
            rows = backend.scan()
        self.assertEqual([x["name"] for x in rows], ["Editor", "Explorer", "Photo"])
        self.assertEqual(rows[-1]["id"], "aumid:Family_123!Photo")

    def test_packaged_activation_and_validation(self):
        with patch.object(os, "startfile", create=True) as start:
            Windows().launch("aumid:Family_123!Photo", [])
            start.assert_called_once_with(r"shell:AppsFolder\Family_123!Photo")
            for key in ("aumid:../bad!app", "missing.exe", "not-executable.txt"):
                with self.assertRaises(ValueError):
                    Windows().launch(key, [])

    def test_restore_case_and_bad_exe(self):
        desktop = Windows()
        with (
            patch("platform.system", return_value="Windows"),
            patch.object(desktop, "scan", return_value=[{"id": "A"}]),
            patch.object(desktop, "launch", side_effect=OSError("failed")) as launch,
        ):
            self.assertEqual(
                desktop.restore([{"id": a, "name": a} for a in "abc"], ["B"]), (0, ["c"])
            )
            launch.assert_called_once_with("c", [])

    def test_filter_window_flags(self):
        api = win32.WindowAPI.__new__(win32.WindowAPI)
        api.visible = Mock(return_value=True)
        api.style = Mock(return_value=0)
        api.owner = Mock(return_value=0)
        api.class_name = Mock(return_value=1)
        api.attribute = Mock(return_value=0)
        self.assertIsNone(api.exclusion(42))
        api.style.return_value = 0x80
        self.assertEqual(api.exclusion(42), "tool")
        api.style.return_value = 0
        api.owner.return_value = 1
        self.assertEqual(api.exclusion(42), "owned")
        api.owner.return_value = 0

        def cloak(hwnd, attr, value, size):
            value._obj.value = 1
            return 0

        api.attribute.side_effect = cloak
        self.assertEqual(api.exclusion(42), "cloaked")
        api.visible.return_value = False
        self.assertEqual(api.exclusion(42), "hidden")

    def test_no_forcing_and_error_details(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            Windows().power("shutdown")
            args = run.call_args.args[0]
            self.assertEqual(args[1:], ["/s", "/t", "0"])
            run.side_effect = subprocess.CalledProcessError(5, args, stderr=b"access denied")
            with self.assertRaisesRegex(RuntimeError, "5.*access denied"):
                Windows().power("shutdown")
            run.side_effect = subprocess.TimeoutExpired(args, 15)
            with self.assertRaises(RuntimeError):
                Windows().power("shutdown")
            self.assertEqual(run.call_count, 3)
        with (
            patch.object(win32, "bind") as bind,
            patch.object(win32, "sleep_permission"),
            patch.object(win32, "checked", side_effect=PermissionError(5, "denied")),
        ):
            for action in ("lock", "sleep"):
                with self.assertRaisesRegex(RuntimeError, "denied"):
                    Windows().power(action)
            bind.return_value.assert_called_with(False, False, False)

    def test_missing_sleep_right_never_calls_or_retries_suspend(self):
        with (
            patch.object(win32, "bind") as bind,
            patch.object(
                win32, "sleep_permission", side_effect=PermissionError(1300, "not assigned")
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "1300"):
                Windows().power("sleep")
            bind.return_value.assert_not_called()

    def test_sleep_right_is_restored_on_api_error(self):
        functions = {
            name: Mock(return_value=True)
            for name in (
                "GetCurrentProcess",
                "OpenProcessToken",
                "CloseHandle",
                "LookupPrivilegeValueW",
                "AdjustTokenPrivileges",
            )
        }

        def adjust(token, disabled, new, size, old, length):
            if old:
                old._obj.count = 1
            return True

        functions["AdjustTokenPrivileges"].side_effect = adjust
        with (
            patch.object(win32, "bind", side_effect=lambda lib, name, *args: functions[name]),
            patch.object(win32.c, "get_last_error", return_value=0, create=True),
        ):
            with self.assertRaisesRegex(RuntimeError, "fixture"):
                with win32.sleep_permission():
                    raise RuntimeError("fixture")
        self.assertEqual(functions["AdjustTokenPrivileges"].call_count, 2)
        functions["CloseHandle"].assert_called_once()

    def test_diagnostics_rotate_without_sensitive_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            handler = diagnostics.configure(Path(tmp))
            handler.maxBytes = 120
            try:
                for _ in range(10):
                    diagnostics.failure(
                        "fixture", OSError(5, "https://private.example/token", "private-user")
                    )
            finally:
                diagnostics.log.removeHandler(handler)
                handler.close()
            files = list(Path(tmp).glob("*.log*"))
            self.assertEqual(len(files), 4)
            text = "".join(f.read_text() for f in files)
            self.assertIn("code=5", text)
            self.assertNotIn("private", text)


@unittest.skipUnless(sys.platform == "win32", "requires Win32")
class RealWindows(unittest.TestCase):
    def test_session_and_real_window(self):
        api = win32.WindowAPI()
        self.assertEqual(win32.logon_id(), win32.logon_id())
        self.assertEqual(
            api.identity(os.getpid())[0].name.lower(), Path(sys.executable).name.lower()
        )
        # A separate process owns two untitled top-level windows on the CI desktop.
        script = """import ctypes as c,sys
from ctypes import wintypes as w
u=c.WinDLL('user32',use_last_error=True)
create=u.CreateWindowExW
create.restype=w.HWND
create.argtypes=[w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,c.c_int,c.c_int,c.c_int,c.c_int,w.HWND,w.HMENU,w.HINSTANCE,c.c_void_p]
handles=[create(0,'STATIC','',0x10cf0000,0,0,200,100,None,None,None,None) for i in range(2)]
print(*handles,flush=True)
sys.stdin.readline()
"""
        with subprocess.Popen(
            [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as child:
            try:
                ids = list(map(int, child.stdout.readline().split()))
                self.assertEqual(len(ids), 2)
                self.assertTrue(all(ids))
                self.assertTrue(set(ids) <= set(win32.enum_handles()))
                self.assertTrue(all(api.pid(h) == child.pid for h in ids))
                with patch.object(win32, "enum_handles", return_value=ids):
                    rows = Windows().scan()
                    self.assertEqual(len(rows), 1)
                    self.assertTrue(Path(rows[0]["id"]).samefile(sys.executable))
            finally:
                child.stdin.close()
                child.wait(timeout=10)

    def test_restore_real_desktop_executable(self):
        import time

        from deskrelay.core.store import Store

        compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        if not compiler.exists():
            self.skipTest("The test fixture needs the Windows .NET Framework compiler")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Workspace Fixture.exe"
            subprocess.run(
                [
                    str(compiler),
                    "/nologo",
                    "/target:winexe",
                    "/reference:System.Windows.Forms.dll",
                    f"/out:{path}",
                    str(Path(__file__).with_name("window_fixture.cs")),
                ],
                check=True,
            )
            desktop = Windows()
            db = Store(Path(tmp))
            try:
                db.begin("session-a")
                db.capture([desktop.manual(path)])
                db.begin("session-b")
                apps = db.get("previous")["apps"]
                self.assertEqual(desktop.restore(apps, []), (1, []))
                until = time.monotonic() + 12
                while time.monotonic() < until:
                    if any(row["id"].casefold() == str(path).casefold() for row in desktop.scan()):
                        break
                    time.sleep(0.1)
                else:
                    self.fail("Saved fixture did not reopen")
                self.assertEqual(desktop.restore(apps, []), (0, []))
            finally:
                db.db.close()
                # The OS holds the executable open until the form exits.
                until = time.monotonic() + 10
                while path.exists():
                    try:
                        path.unlink()
                    except PermissionError:
                        if time.monotonic() > until:
                            raise
                        time.sleep(0.2)
