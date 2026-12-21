"""Pin process identities with wait-only handles, including observed descendants."""

import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
import weakref

import psutil

from ..diagnostics import log, failure
from ..i18n import tr
from .win32 import bind, checked


class ProcessEntry(c.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("usage", w.DWORD),
        ("pid", w.DWORD),
        ("heap", c.c_size_t),
        ("module", w.DWORD),
        ("threads", w.DWORD),
        ("parent", w.DWORD),
        ("priority", w.LONG),
        ("flags", w.DWORD),
        ("name", w.WCHAR * 260),
    ]


@lru_cache(maxsize=1)
def api():
    return ProcessAPI()


class ProcessAPI:
    def __init__(self):
        self.open = bind("kernel32", "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        self.wait = bind("kernel32", "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
        self.close = bind("kernel32", "CloseHandle", w.BOOL, w.HANDLE)
        self.exit_code = bind(
            "kernel32", "GetExitCodeProcess", w.BOOL, w.HANDLE, c.POINTER(w.DWORD)
        )
        self.snapshot = bind("kernel32", "CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
        self.first = bind("kernel32", "Process32FirstW", w.BOOL, w.HANDLE, c.POINTER(ProcessEntry))
        self.next = bind("kernel32", "Process32NextW", w.BOOL, w.HANDLE, c.POINTER(ProcessEntry))

    def children(self):
        # Capture parent links even if a short-lived launcher has already exited.
        snapshot = self.snapshot(2, 0)
        checked(snapshot != c.c_void_p(-1).value)
        try:
            item = ProcessEntry()
            item.size = c.sizeof(item)
            checked(self.first(snapshot, c.byref(item)))
            children = {}
            while True:
                children.setdefault(item.parent, []).append(item.pid)
                if not self.next(snapshot, c.byref(item)):
                    if c.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                        checked(False)
                    return children
        finally:
            checked(self.close(snapshot))

    def status(self, handle):
        result = self.wait(handle, 0)
        if result == 258:  # WAIT_TIMEOUT
            return None
        checked(result == 0)
        code = w.DWORD()
        checked(self.exit_code(handle, c.byref(code)))
        return code.value


def release(handles):
    for handle in handles.values():
        if not api().close(handle):
            failure("job close", c.WinError(c.get_last_error()))
    handles.clear()


class ProcessTree:
    def __init__(self, pid, started=None):
        self.root = pid
        self.handles = {}
        self.close = weakref.finalize(self, release, self.handles)
        self.done = False
        try:
            self.attach(pid)
            if started is not None and psutil.Process(pid).create_time() != started:
                raise RuntimeError(tr("Seçilen işlem kapanmış. Listeden tekrar seç."))
        except Exception:
            self.close()
            raise

    def attach(self, pid):
        handle = api().open(
            0x100000 | 0x1000, False, pid
        )  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        checked(handle)
        self.handles[pid] = handle

    def poll(self):
        if self.done:
            return True
        # Take the snapshot AFTER checking liveness. If any parent was running
        # it must be checked again before completion can be committed.
        running = False
        for pid, handle in self.handles.items():
            code = api().status(handle)
            if code is None:
                running = True
            elif code:
                log.error("job pid=%d returncode=%d", pid, code)
                raise RuntimeError(tr("İşlem başarısız oldu (çıkış kodu {status}).", status=code))
        children = api().children()
        pending = list(self.handles)
        while pending:
            for pid in children.get(pending.pop(), ()):
                if pid in self.handles:
                    continue
                self.attach(pid)
                log.info("job child attached pid=%d", pid)
                pending.append(pid)
                running = True
        if running:
            return False
        self.done = True
        self.close()
        return True
