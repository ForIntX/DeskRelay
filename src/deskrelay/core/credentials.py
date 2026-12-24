"""Zero-dependency native OS credential storage. Never persists plaintext secrets to SQLite."""

from __future__ import annotations

import os
import subprocess
import sys
from abc import ABC, abstractmethod


class CredentialError(RuntimeError):
    """Raised when the operating system credential store cannot satisfy a request."""


class CredentialStore(ABC):
    @abstractmethod
    def available(self) -> tuple[bool, str]:
        """Return (is_available, human_readable_reason)."""

    @abstractmethod
    def set_secret(self, key: str, value: str) -> None:
        """Store a secret securely in the OS keyring."""

    @abstractmethod
    def get_secret(self, key: str) -> str | None:
        """Retrieve a secret or None if not found."""

    @abstractmethod
    def delete_secret(self, key: str) -> None:
        """Remove a stored secret if present."""


class UnavailableCredentialStore(CredentialStore):
    def __init__(self, reason: str):
        self.reason = reason

    def available(self) -> tuple[bool, str]:
        return False, self.reason

    def set_secret(self, key: str, value: str) -> None:
        raise CredentialError(self.reason)

    def get_secret(self, key: str) -> str | None:
        return None

    def delete_secret(self, key: str) -> None:
        return None


class LinuxSecretService(CredentialStore):
    """Freedesktop Secret Service backend using DeskRelay's existing jeepney dependency."""

    _SERVICE = "org.freedesktop.secrets"
    _PATH = "/org/freedesktop/secrets"
    _IFACE_SERVICE = "org.freedesktop.Secret.Service"
    _IFACE_COLLECTION = "org.freedesktop.Secret.Collection"
    _IFACE_ITEM = "org.freedesktop.Secret.Item"
    _ALIAS = "/org/freedesktop/secrets/aliases/default"

    def _connect(self):
        from jeepney.io.blocking import open_dbus_connection

        return open_dbus_connection(bus="SESSION")

    def _open_session(self, conn):
        from jeepney import DBusAddress, new_method_call

        addr = DBusAddress(self._PATH, bus_name=self._SERVICE, interface=self._IFACE_SERVICE)
        msg = new_method_call(addr, "OpenSession", "sv", ("plain", ("s", "")))
        reply = conn.send_and_get_reply(msg, timeout=3)
        return reply.body[1]

    def _search(self, conn, key: str):
        from jeepney import DBusAddress, new_method_call

        addr = DBusAddress(self._PATH, bus_name=self._SERVICE, interface=self._IFACE_SERVICE)
        attrs = {"service": "deskrelay", "account": key}
        msg = new_method_call(addr, "SearchItems", "a{ss}", (attrs,))
        reply = conn.send_and_get_reply(msg, timeout=3)
        unlocked = list(reply.body[0]) if reply.body else []
        locked = list(reply.body[1]) if len(reply.body) > 1 else []
        return unlocked, locked

    def available(self) -> tuple[bool, str]:
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            return False, "No D-Bus session bus available (Secret Service unavailable)."
        try:
            with self._connect() as conn:
                self._open_session(conn)
            return True, "Freedesktop Secret Service available."
        except Exception as error:
            return False, f"Secret Service unavailable ({type(error).__name__})."

    def set_secret(self, key: str, value: str) -> None:
        from jeepney import DBusAddress, new_method_call

        try:
            with self._connect() as conn:
                session_path = self._open_session(conn)
                collection = DBusAddress(
                    self._ALIAS, bus_name=self._SERVICE, interface=self._IFACE_COLLECTION
                )
                props = {
                    "org.freedesktop.Secret.Item.Label": ("s", f"DeskRelay:{key}"),
                    "org.freedesktop.Secret.Item.Attributes": (
                        "a{ss}",
                        {"service": "deskrelay", "account": key},
                    ),
                }
                secret_struct = (session_path, b"", value.encode("utf-8"), "text/plain")
                msg = new_method_call(
                    collection,
                    "CreateItem",
                    "a{sv}(oayays)b",
                    (props, secret_struct, True),
                )
                reply = conn.send_and_get_reply(msg, timeout=5)
                if reply.header.message_type.name == "error":
                    raise CredentialError("Secret Service refused to store secret.")
        except CredentialError:
            raise
        except Exception as error:
            raise CredentialError(f"Secret Service store failed ({type(error).__name__}).") from error

    def get_secret(self, key: str) -> str | None:
        from jeepney import DBusAddress, new_method_call

        try:
            with self._connect() as conn:
                session_path = self._open_session(conn)
                unlocked, _locked = self._search(conn, key)
                if not unlocked:
                    return None
                item = DBusAddress(unlocked[0], bus_name=self._SERVICE, interface=self._IFACE_ITEM)
                msg = new_method_call(item, "GetSecret", "o", (session_path,))
                reply = conn.send_and_get_reply(msg, timeout=5)
                if not reply.body or not reply.body[0]:
                    return None
                raw = reply.body[0][2]
                return bytes(raw).decode("utf-8")
        except Exception:
            return None

    def delete_secret(self, key: str) -> None:
        from jeepney import DBusAddress, new_method_call

        try:
            with self._connect() as conn:
                unlocked, locked = self._search(conn, key)
                for path in (*unlocked, *locked):
                    item = DBusAddress(path, bus_name=self._SERVICE, interface=self._IFACE_ITEM)
                    msg = new_method_call(item, "Delete", "", ())
                    conn.send_and_get_reply(msg, timeout=5)
        except Exception:
            return


class WindowsCredentialManager(CredentialStore):
    """Windows Credential Manager backend via ctypes advapi32 (no third-party packages)."""

    _CRED_TYPE_GENERIC = 1
    _CRED_PERSIST_LOCAL_MACHINE = 2

    def _target(self, key: str) -> str:
        return f"DeskRelay:{key}"

    def available(self) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "Windows Credential Manager is only available on Windows."
        try:
            import ctypes

            ctypes.windll.advapi32  # noqa: B018
            return True, "Windows Credential Manager available."
        except Exception as error:
            return False, f"Windows Credential Manager unavailable ({type(error).__name__})."

    def set_secret(self, key: str, value: str) -> None:
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        blob = value.encode("utf-16-le")
        buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
        cred = CREDENTIALW()
        cred.Type = self._CRED_TYPE_GENERIC
        cred.TargetName = self._target(key)
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = buf
        cred.Persist = self._CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "DeskRelay"
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
        advapi.CredWriteW.restype = wintypes.BOOL
        if not advapi.CredWriteW(ctypes.byref(cred), 0):
            code = ctypes.get_last_error()
            raise CredentialError(f"Windows CredWriteW failed (code {code}).")

    def get_secret(self, key: str) -> str | None:
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi.CredReadW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(CREDENTIALW)),
        ]
        advapi.CredReadW.restype = wintypes.BOOL
        advapi.CredFree.argtypes = [ctypes.c_void_p]
        ptr = ctypes.POINTER(CREDENTIALW)()
        if not advapi.CredReadW(self._target(key), self._CRED_TYPE_GENERIC, 0, ctypes.byref(ptr)):
            return None
        try:
            size = ptr.contents.CredentialBlobSize
            raw = ctypes.string_at(ptr.contents.CredentialBlob, size)
            return raw.decode("utf-16-le")
        finally:
            advapi.CredFree(ptr)

    def delete_secret(self, key: str) -> None:
        import ctypes
        from ctypes import wintypes

        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        advapi.CredDeleteW.restype = wintypes.BOOL
        advapi.CredDeleteW(self._target(key), self._CRED_TYPE_GENERIC, 0)


class MacKeychain(CredentialStore):
    """macOS Keychain backend using /usr/bin/security."""

    _SERVICE = "DeskRelay"

    def available(self) -> tuple[bool, str]:
        if sys.platform != "darwin":
            return False, "macOS Keychain is only available on macOS."
        if not os.path.exists("/usr/bin/security"):
            return False, "macOS security CLI not found."
        return True, "macOS Keychain available."

    def set_secret(self, key: str, value: str) -> None:
        result = subprocess.run(
            ["/usr/bin/security", "add-generic-password", "-U", "-s", self._SERVICE, "-a", key, "-w", value],
            capture_output=True,
            timeout=5,
            check=False,
        )
        if result.returncode != 0:
            raise CredentialError(f"macOS Keychain write failed (code {result.returncode}).")

    def get_secret(self, key: str) -> str | None:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", self._SERVICE, "-a", key, "-w"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode != 0:
            return None
        return result.stdout.rstrip("\n")

    def delete_secret(self, key: str) -> None:
        subprocess.run(
            ["/usr/bin/security", "delete-generic-password", "-s", self._SERVICE, "-a", key],
            capture_output=True,
            timeout=5,
            check=False,
        )


def credential_store() -> CredentialStore:
    if sys.platform == "win32":
        return WindowsCredentialManager()
    if sys.platform == "darwin":
        return MacKeychain()
    if sys.platform.startswith("linux"):
        return LinuxSecretService()
    return UnavailableCredentialStore(f"No native credential store for platform {sys.platform}")


def get_secret_or_env(store: CredentialStore, key: str, env_name: str | None = None) -> str | None:
    """Read secret from OS credential store first, falling back to an explicit env var."""
    value = store.get_secret(key)
    if value:
        return value
    if env_name:
        env_val = os.environ.get(env_name)
        if env_val and env_val.strip():
            return env_val.strip()
    return None
