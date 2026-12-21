"""Saves the router passwords encrypted with Windows DPAPI (CryptProtectData).

The file can only be decrypted by the same Windows user on the same PC. Copying it to
another computer or reading it as another user gives nothing usable. It lives in
%LOCALAPPDATA%\\MultiWAN-Dashboard, outside the project folder, so it is never shared with it.
"""

import ctypes
import ctypes.wintypes as wt
import os
from pathlib import Path

APP_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MultiWAN-Dashboard"
SECRET_FILE = APP_DIR / "w30e-password.bin"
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


def _file(name):
    return SECRET_FILE if name == "w30e" else APP_DIR / f"{name}-password.bin"


def save(password: str, name: str = "w30e") -> None:
    data, _b1 = _blob(password.encode("utf-8"))
    ent, _b2 = _blob(_ENTROPY)
    out = _Blob()
    if not _crypt32.CryptProtectData(ctypes.byref(data), "multiwan dashboard", ctypes.byref(ent),
                                     None, None, _UI_FORBIDDEN, ctypes.byref(out)):
        raise OSError("Windows could not encrypt the password")
    APP_DIR.mkdir(parents=True, exist_ok=True)
    _file(name).write_bytes(_take(out))


def load(name: str = "w30e"):
    """Returns the saved password, or None when there is none or it can't be decrypted."""
    f = _file(name)
    if not f.exists():
        return None
    data, _b1 = _blob(f.read_bytes())
    ent, _b2 = _blob(_ENTROPY)
    out = _Blob()
    if not _crypt32.CryptUnprotectData(ctypes.byref(data), None, ctypes.byref(ent),
                                       None, None, _UI_FORBIDDEN, ctypes.byref(out)):
        return None
    return _take(out).decode("utf-8")


def forget(name: str = "w30e") -> None:
    try:
        _file(name).unlink()
    except FileNotFoundError:
        pass
