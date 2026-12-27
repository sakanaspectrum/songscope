"""Persist one cloud profile in the current user's Windows Credential Manager."""

import ctypes
import json
import sys


_TARGET_NAME = "SongScope/cloud-profile/v1"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168
_MAX_BLOB_SIZE = 2560
_PROFILE_FIELDS = {"provider", "model", "base_url", "api_key"}

_UNSUPPORTED_ERROR = "当前系统不支持安全保存凭据。"
_NATIVE_ERROR = "无法访问系统凭据存储。"
_LOAD_ERROR = "读取已保存的凭据失败。"
_SAVE_ERROR = "保存凭据失败。"
_DELETE_ERROR = "删除已保存的凭据失败。"
_SIZE_ERROR = "凭据数据过大，无法安全保存。"

# Fixed-width Win32 types also keep the structures importable on other platforms.
_DWORD = ctypes.c_uint32
_BOOL = ctypes.c_int32
_LPBYTE = ctypes.POINTER(ctypes.c_ubyte)


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", _DWORD),
        ("dwHighDateTime", _DWORD),
    ]


class _CREDENTIAL_ATTRIBUTEW(ctypes.Structure):
    _fields_ = [
        ("Keyword", ctypes.c_wchar_p),
        ("Flags", _DWORD),
        ("ValueSize", _DWORD),
        ("Value", _LPBYTE),
    ]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", _DWORD),
        ("Type", _DWORD),
        ("TargetName", ctypes.c_wchar_p),
        ("Comment", ctypes.c_wchar_p),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", _DWORD),
        ("CredentialBlob", _LPBYTE),
        ("Persist", _DWORD),
        ("AttributeCount", _DWORD),
        ("Attributes", ctypes.POINTER(_CREDENTIAL_ATTRIBUTEW)),
        ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


_PCREDENTIALW = ctypes.POINTER(_CREDENTIALW)


def available() -> bool:
    return sys.platform == "win32"


def _get_native_api():
    """Bind lazily so importing this module never accesses stored credentials."""
    if not available():
        raise RuntimeError(_UNSUPPORTED_ERROR)
    try:
        api = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
        api.CredWriteW.argtypes = [_PCREDENTIALW, _DWORD]
        api.CredWriteW.restype = _BOOL
        api.CredReadW.argtypes = [
            ctypes.c_wchar_p, _DWORD, _DWORD, ctypes.POINTER(_PCREDENTIALW)
        ]
        api.CredReadW.restype = _BOOL
        api.CredDeleteW.argtypes = [ctypes.c_wchar_p, _DWORD, _DWORD]
        api.CredDeleteW.restype = _BOOL
        api.CredFree.argtypes = [ctypes.c_void_p]
        api.CredFree.restype = None
        return api
    except Exception:
        raise RuntimeError(_NATIVE_ERROR) from None


def load_profile() -> dict | None:
    api = _get_native_api()
    credential = _PCREDENTIALW()
    try:
        try:
            if not api.CredReadW(
                _TARGET_NAME, _CRED_TYPE_GENERIC, 0, ctypes.byref(credential)
            ):
                if ctypes.get_last_error() == _ERROR_NOT_FOUND:
                    return None
                raise RuntimeError(_LOAD_ERROR)
            if not credential:
                raise ValueError
            record = credential.contents
            size = record.CredentialBlobSize
            if not 0 < size <= _MAX_BLOB_SIZE or not record.CredentialBlob:
                raise ValueError
            # Copy before CredFree; never decode through a released native pointer.
            payload = ctypes.string_at(record.CredentialBlob, size)
        finally:
            if credential:
                api.CredFree(credential)

        profile = json.loads(payload.decode("utf-8"))
        if (
            not isinstance(profile, dict)
            or set(profile) != _PROFILE_FIELDS
            or not all(isinstance(value, str) for value in profile.values())
        ):
            raise ValueError
        return profile
    except Exception:
        raise RuntimeError(_LOAD_ERROR) from None


def save_profile(profile: dict) -> None:
    api = _get_native_api()
    try:
        payload = json.dumps(profile, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except Exception:
        raise RuntimeError(_SAVE_ERROR) from None
    if len(payload) > _MAX_BLOB_SIZE:
        raise RuntimeError(_SIZE_ERROR)

    try:
        # Keep both the byte array and structure alive until CredWriteW returns.
        blob = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
        credential = _CREDENTIALW(
            Type=_CRED_TYPE_GENERIC,
            TargetName=_TARGET_NAME,
            CredentialBlobSize=len(payload),
            CredentialBlob=ctypes.cast(blob, _LPBYTE),
            Persist=_CRED_PERSIST_LOCAL_MACHINE,
        )
        if not api.CredWriteW(ctypes.byref(credential), 0):
            raise RuntimeError(_SAVE_ERROR)
    except Exception:
        raise RuntimeError(_SAVE_ERROR) from None


def delete_profile() -> None:
    api = _get_native_api()
    try:
        if not api.CredDeleteW(_TARGET_NAME, _CRED_TYPE_GENERIC, 0):
            if ctypes.get_last_error() != _ERROR_NOT_FOUND:
                raise RuntimeError(_DELETE_ERROR)
    except Exception:
        raise RuntimeError(_DELETE_ERROR) from None
