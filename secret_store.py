"""Saves the router passwords so the dashboard does not ask every time.

Windows: encrypted with DPAPI (CryptProtectData). The file can only be decrypted by the same
Windows user on the same PC, so copying it elsewhere gives nothing usable. It lives in
%LOCALAPPDATA%\\MultiWAN-Dashboard, outside the project folder, so it is never shared with it.

Linux / Android (Termux, Homedroid, a Raspberry Pi...): there is no per-user encryption to lean
on, so the password is stored as a plain file readable only by its owner (mode 0600) in
~/.config/multiwan-dashboard (or $XDG_CONFIG_HOME). Anyone with access to that user account or
the phone's storage can read it. If you would rather not store it, set the environment variables
W30E_PASSWORD, DSL1_PASSWORD and DSL2_PASSWORD instead: they take priority and nothing is written.

Set DASH_HOME to use another folder for the settings, labels, log and passwords.
"""

import os
from pathlib import Path

_IS_WINDOWS = os.name == "nt"


def _app_dir() -> Path:
    if os.environ.get("DASH_HOME"):
        return Path(os.environ["DASH_HOME"])
    if _IS_WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MultiWAN-Dashboard"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "multiwan-dashboard"


APP_DIR = _app_dir()
SECRET_FILE = APP_DIR / "w30e-password.bin"


def _file(name):
    return SECRET_FILE if name == "w30e" else APP_DIR / f"{name}-password.bin"


def _env(name):
    """A password given through the environment (W30E_PASSWORD, DSL1_PASSWORD...), or None."""
    v = os.environ.get(f"{name.upper()}_PASSWORD")
    return v or None


if _IS_WINDOWS:
    import ctypes
    import ctypes.wintypes as wt

    _ENTROPY = b"multiwan-dashboard"
    _UI_FORBIDDEN = 0x1

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _blob(data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_Blob), wt.LPCWSTR, ctypes.POINTER(_Blob),
                                          ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(_Blob)]
    _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                                            ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(_Blob)]

    def _take(out: _Blob) -> bytes:
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))

    def _protect(password: str) -> bytes:
        data, _b1 = _blob(password.encode("utf-8"))
        ent, _b2 = _blob(_ENTROPY)
        out = _Blob()
        if not _crypt32.CryptProtectData(ctypes.byref(data), "multiwan dashboard", ctypes.byref(ent),
                                         None, None, _UI_FORBIDDEN, ctypes.byref(out)):
            raise OSError("Windows could not encrypt the password")
        return _take(out)

    def _unprotect(raw: bytes):
        data, _b1 = _blob(raw)
        ent, _b2 = _blob(_ENTROPY)
        out = _Blob()
        if not _crypt32.CryptUnprotectData(ctypes.byref(data), None, ctypes.byref(ent),
                                           None, None, _UI_FORBIDDEN, ctypes.byref(out)):
            return None
        return _take(out).decode("utf-8")
else:
    def _protect(password: str) -> bytes:
        return password.encode("utf-8")

    def _unprotect(raw: bytes):
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return None


def save(password: str, name: str = "w30e") -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    f = _file(name)
    blob = _protect(password)
    if _IS_WINDOWS:
        f.write_bytes(blob)
    else:
        # create the file owner-only from the start, so it is never briefly readable by others
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        os.chmod(f, 0o600)


def load(name: str = "w30e"):
    """Returns the password (environment variable first, then the saved file), or None when
    there is none or it can't be read."""
    v = _env(name)
    if v:
        return v
    f = _file(name)
    if not f.exists():
        return None
    return _unprotect(f.read_bytes())


def forget(name: str = "w30e") -> None:
    try:
        _file(name).unlink()
    except FileNotFoundError:
        pass
