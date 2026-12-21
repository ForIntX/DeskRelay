"""Small, pointer-width-safe Win32 bindings. Imported only by the Windows backend."""

import ctypes as c
from contextlib import contextmanager
from ctypes import wintypes as w
from pathlib import PureWindowsPath

from ..diagnostics import failure, log


def bind(dll, name, result, *args):
    func = getattr(c.WinDLL(dll, use_last_error=True), name)
    func.argtypes, func.restype = args, result
    return func


def checked(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


def logon_id():
    # TokenStatistics.AuthenticationId is stable across processes in one sign-in
    # and changes across logouts, including Fast Startup and remote sign-ins.
    handle = w.HANDLE()
    current = bind("kernel32", "GetCurrentProcess", w.HANDLE)
    open_token = bind(
        "advapi32", "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)
    )
    query = bind(
        "advapi32",
        "GetTokenInformation",
        w.BOOL,
        w.HANDLE,
        c.c_int,
        c.c_void_p,
        w.DWORD,
        c.POINTER(w.DWORD),
    )
    checked(open_token(current(), 0x8, c.byref(handle)))  # TOKEN_QUERY
    try:
        data = c.create_string_buffer(128)
        length = w.DWORD()
        checked(query(handle, 10, data, len(data), c.byref(length)))
        return "windows-" + data.raw[8:16].hex()
    finally:
        checked(bind("kernel32", "CloseHandle", w.BOOL, w.HANDLE)(handle))


def enum_handles(parent=None):
    handles = []
    callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    @callback
    def record(hwnd, _):
        handles.append(hwnd)
        return True

    if parent is None:
        checked(bind("user32", "EnumWindows", w.BOOL, callback, w.LPARAM)(record, 0))
    else:
        bind("user32", "EnumChildWindows", w.BOOL, w.HWND, callback, w.LPARAM)(parent, record, 0)
    return handles


class WindowAPI:
    def __init__(self):
        def user(name, result, *args):
            return bind("user32", name, result, w.HWND, *args)

        self.visible = user("IsWindowVisible", w.BOOL)
        self.owner = user("GetWindow", w.HWND, w.UINT)
        self.style = user("GetWindowLongW", w.LONG, c.c_int)
        self.proc = user("GetWindowThreadProcessId", w.DWORD, c.POINTER(w.DWORD))
        self.class_name = user("GetClassNameW", c.c_int, w.LPWSTR, c.c_int)
        self.attribute = bind(
            "dwmapi", "DwmGetWindowAttribute", w.LONG, w.HWND, w.DWORD, c.c_void_p, w.DWORD
        )
        self.open = bind("kernel32", "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        self.close = bind("kernel32", "CloseHandle", w.BOOL, w.HANDLE)
        self.image = bind(
            "kernel32",
            "QueryFullProcessImageNameW",
            w.BOOL,
            w.HANDLE,
            w.DWORD,
            w.LPWSTR,
            c.POINTER(w.DWORD),
        )
        self.app_id = bind(
            "kernel32", "GetApplicationUserModelId", w.LONG, w.HANDLE, c.POINTER(w.UINT), w.LPWSTR
        )

    def pid(self, hwnd):
        pid = w.DWORD()
        checked(self.proc(hwnd, c.byref(pid)))
        return pid.value

    def exclusion(self, hwnd):
        if not self.visible(hwnd):
            return "hidden"
        cls = c.create_unicode_buffer(256)
        checked(self.class_name(hwnd, cls, len(cls)))
        if cls.value in {
            "Progman",
            "WorkerW",
            "Shell_TrayWnd",
            "Shell_SecondaryTrayWnd",
            "tooltips_class32",
        }:
            return "shell"
        style = self.style(hwnd, -20)
        if not style & 0x40000:  # WS_EX_APPWINDOW overrides ownership
            if style & (0x80 | 0x08000000):
                return "tool"
            if self.owner(hwnd, 4):
                return "owned"
        cloaked = w.DWORD()
        hr = self.attribute(hwnd, 14, c.byref(cloaked), c.sizeof(cloaked))
        if hr < 0:
            log.warning("window attribute unavailable hresult=%d", hr)
        if cloaked.value:
            return "cloaked"
        return None

    def identity(self, pid):
        handle = self.open(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        checked(handle)
        try:
            path = c.create_unicode_buffer(32768)
            length = w.DWORD(len(path))
            checked(self.image(handle, 0, path, c.byref(length)))
            app = c.create_unicode_buffer(256)
            n = w.UINT(len(app))
            result = self.app_id(handle, c.byref(n), app)
            return PureWindowsPath(path.value), app.value if result == 0 else ""
        finally:
            checked(self.close(handle))

    def application(self, hwnd, pid):
        path, app = self.identity(pid)
        if path.name.lower() == "applicationframehost.exe":
            for child in enum_handles(hwnd):
                try:
                    other = self.pid(child)
                    if other != pid and self.visible(child):
                        candidate, identity = self.identity(other)
                        if identity:
                            return candidate, identity
                except OSError as error:
                    failure("window child", error)
        return path, app


class TokenPrivilege(c.Structure):
    # TOKEN_PRIVILEGES with one LUID_AND_ATTRIBUTES entry.
    _fields_ = [("count", w.DWORD), ("low", w.DWORD), ("high", w.LONG), ("attributes", w.DWORD)]


@contextmanager
def sleep_permission():
    """SetSuspendState requires an assigned shutdown right. Never request elevation."""
    current = bind("kernel32", "GetCurrentProcess", w.HANDLE)
    open_token = bind(
        "advapi32", "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)
    )
    lookup = bind("advapi32", "LookupPrivilegeValueW", w.BOOL, w.LPCWSTR, w.LPCWSTR, c.c_void_p)
    adjust = bind(
        "advapi32",
        "AdjustTokenPrivileges",
        w.BOOL,
        w.HANDLE,
        w.BOOL,
        c.POINTER(TokenPrivilege),
        w.DWORD,
        c.POINTER(TokenPrivilege),
        c.POINTER(w.DWORD),
    )
    token = w.HANDLE()
    checked(open_token(current(), 0x28, c.byref(token)))  # TOKEN_QUERY | TOKEN_ADJUST_PRIVILEGES
    try:
        requested = TokenPrivilege(1, 0, 0, 2)
        previous = TokenPrivilege()
        length = w.DWORD()
        checked(lookup(None, "SeShutdownPrivilege", c.byref(requested, TokenPrivilege.low.offset)))
        checked(
            adjust(
                token,
                False,
                c.byref(requested),
                c.sizeof(previous),
                c.byref(previous),
                c.byref(length),
            )
        )
        # A successful call can still report ERROR_NOT_ALL_ASSIGNED.
        code = c.get_last_error()
        if code:
            raise c.WinError(code)
        try:
            yield
        finally:
            if previous.count:
                checked(adjust(token, False, c.byref(previous), 0, None, None))
                code = c.get_last_error()
                if code:
                    raise c.WinError(code)
    finally:
        checked(bind("kernel32", "CloseHandle", w.BOOL, w.HANDLE)(token))
