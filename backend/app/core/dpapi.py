"""Windows DPAPI (CryptProtectData) through ctypes: no extra dependency.

Used for secrets PrintFlow must keep but must not store readable (W2: the
Cloudflare tunnel token). The encrypted bytes can only be decrypted by the
same Windows user on the same PC: a copied database (a backup, a shop moved
to another PC) carries a secret nobody else can read, and the Owner pastes
it again there.

Decryption failures raise ``DpapiError`` and never include the data.
"""

from __future__ import annotations

import ctypes
import sys

_ENTROPY = b"PrintFlow online tunnel v1"  # binds the blob to this use
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class DpapiError(Exception):
    """The secret could not be encrypted or decrypted here."""


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def available() -> bool:
    return sys.platform == "win32"


def _blob(data: bytes) -> tuple[_Blob, ctypes.Array[ctypes.c_char]]:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _call(name: str, data: bytes) -> bytes:
    if not available():
        raise DpapiError("Secrets can only be stored on Windows.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    function = getattr(crypt32, name)
    function.restype = ctypes.c_int
    source, _keep = _blob(data)
    entropy, _keep_entropy = _blob(_ENTROPY)
    out = _Blob()
    # Both functions take: data in, description, entropy, reserved, prompt, flags, data out.
    ok = function(ctypes.byref(source), None, ctypes.byref(entropy), None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise DpapiError("Windows could not protect or read the secret on this PC.")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect(data: bytes) -> bytes:
    return _call("CryptProtectData", data)


def unprotect(blob: bytes) -> bytes:
    return _call("CryptUnprotectData", blob)
