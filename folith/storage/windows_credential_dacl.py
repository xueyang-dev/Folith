"""Windows-only thin boundary: explicit owner-only DACL for credential files.

Kept out of the shared writer so POSIX and Qt code never import Win32 types.
The helper is called with the *already open* temp-file descriptor, before any
secret is written, so there is no inherited-ACL window even under a permissive
parent directory (e.g. ``D:\\`` with ``Authenticated Users:(M)``).

Only stdlib ``ctypes``/``advapi32`` is used; no pywin32 dependency.  A failure
to apply the DACL must fail the write rather than silently leave a credential
file readable by other accounts.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

# Win32 constants (see winnt.h / winbase.h / securitybaseapi.h).
_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_GENERIC_ALL = 0x10000000
_ACL_REVISION = 2
_WIN_LOCAL_SYSTEM_SID = 22
_WIN_BUILTIN_ADMINISTRATORS_SID = 26

# Maximum SID size (14 + 15*4 bytes); ample room for well-known and user SIDs.
_SID_BUFFER_SIZE = 256
# ACL with three GENERIC_ALL allow ACEs: header + (8 + SID) per ACE.
_ACL_BUFFER_SIZE = 1024


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class _TokenUser(ctypes.Structure):
    _fields_ = [("User", _SidAndAttributes)]


def _win_error(function: str, code: int) -> OSError:
    import ctypes as _ctypes

    error = OSError(code, f"{function} failed: {_ctypes.FormatError(code)}")
    error.winerror = code
    return error


def _kernel32():
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    library.GetCurrentProcess.argtypes = []
    library.GetCurrentProcess.restype = wintypes.HANDLE
    library.CloseHandle.argtypes = [wintypes.HANDLE]
    library.CloseHandle.restype = wintypes.BOOL
    return library


def _advapi32():
    library = ctypes.WinDLL("advapi32", use_last_error=True)
    library.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    library.OpenProcessToken.restype = wintypes.BOOL
    library.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD)]
    library.GetTokenInformation.restype = wintypes.BOOL
    library.CopySid.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    library.CopySid.restype = wintypes.BOOL
    library.GetLengthSid.argtypes = [ctypes.c_void_p]
    library.GetLengthSid.restype = wintypes.DWORD
    library.CreateWellKnownSid.argtypes = [
        ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD)]
    library.CreateWellKnownSid.restype = wintypes.BOOL
    library.InitializeAcl.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD]
    library.InitializeAcl.restype = wintypes.BOOL
    library.AddAccessAllowedAce.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    library.AddAccessAllowedAce.restype = wintypes.BOOL
    library.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    library.SetNamedSecurityInfoW.restype = wintypes.DWORD
    return library


def _current_user_sid(advapi, kernel) -> bytes:
    """Return a copy of the process token user's SID as a byte string."""
    process = kernel.GetCurrentProcess()
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
        raise _win_error("OpenProcessToken", ctypes.get_last_error())
    try:
        needed = wintypes.DWORD()
        advapi.GetTokenInformation(
            token, _TOKEN_USER, None, 0, ctypes.byref(needed))
        buffer = ctypes.create_string_buffer(needed.value or ctypes.sizeof(_TokenUser))
        if not advapi.GetTokenInformation(
                token, _TOKEN_USER, buffer, len(buffer), ctypes.byref(needed)):
            raise _win_error("GetTokenInformation", ctypes.get_last_error())
        user = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents
        if not user.User.Sid:
            raise OSError("GetTokenInformation returned an empty user SID")
        sid = ctypes.create_string_buffer(_SID_BUFFER_SIZE)
        if not advapi.CopySid(_SID_BUFFER_SIZE, sid, ctypes.c_void_p(user.User.Sid)):
            raise _win_error("CopySid", ctypes.get_last_error())
        return sid.raw[: advapi.GetLengthSid(sid)]
    finally:
        kernel.CloseHandle(token)


def _well_known_sid(library, kind: int) -> bytes:
    size = wintypes.DWORD(_SID_BUFFER_SIZE)
    sid = ctypes.create_string_buffer(size.value)
    if not library.CreateWellKnownSid(kind, None, sid, ctypes.byref(size)):
        raise _win_error("CreateWellKnownSid", ctypes.get_last_error())
    return sid.raw[: library.GetLengthSid(sid)]


def apply_owner_only_dacl(path) -> None:
    """Grant full control to this user, SYSTEM and Administrators only.

    Inheritance is disabled (SE_DACL_PROTECTED), so a permissive parent such as
    ``Authenticated Users:(M)`` cannot leak into the credential file.  Call on
    the freshly created temp file before writing any secret material.  The
    path-based API is deliberate: the mkstemp descriptor only carries
    GENERIC_READ|GENERIC_WRITE, while SetSecurityInfo requires WRITE_DAC on the
    handle; SetNamedSecurityInfoW opens the object with the rights it needs.
    """
    library = _advapi32()
    acl = ctypes.create_string_buffer(_ACL_BUFFER_SIZE)
    if not library.InitializeAcl(acl, len(acl), _ACL_REVISION):
        raise _win_error("InitializeAcl", ctypes.get_last_error())
    for sid in (
        _current_user_sid(library, _kernel32()),
        _well_known_sid(library, _WIN_LOCAL_SYSTEM_SID),
        _well_known_sid(library, _WIN_BUILTIN_ADMINISTRATORS_SID),
    ):
        if not library.AddAccessAllowedAce(acl, _ACL_REVISION, _GENERIC_ALL, sid):
            raise _win_error("AddAccessAllowedAce", ctypes.get_last_error())

    status = library.SetNamedSecurityInfoW(
        str(path), _SE_FILE_OBJECT,
        _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
        None, None, acl, None)
    if status:  # DWORD error code, not a BOOL.
        raise _win_error("SetNamedSecurityInfoW", status)
