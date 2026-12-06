"""Read-only Windows checks for permissions that Setup needs."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
from stat import S_ISDIR

import er_echo_setup as setup


TOKEN_QUERY = 0x0008
TOKEN_INTEGRITY_LEVEL = 25
MEDIUM_INTEGRITY_RID = 0x2000
FILE_ADD_FILE = FILE_WRITE_DATA = 0x0002
FILE_ADD_SUBDIRECTORY = 0x0004
FILE_SHARE_ALL = 0x0007
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
INVALID_HANDLE = ctypes.c_void_p(-1).value
WRITE_DENIED = {5, 19}  # ERROR_ACCESS_DENIED, ERROR_WRITE_PROTECT

if os.name == "nt":
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
    )
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = (
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    )
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.GetSidSubAuthorityCount.argtypes = (wintypes.LPVOID,)
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.argtypes = (wintypes.LPVOID, wintypes.DWORD)
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)


def is_low_integrity() -> bool:
    if os.name != "nt":
        return False
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        return False
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
        if not size.value:
            return False
        info = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, TOKEN_INTEGRITY_LEVEL, info, size.value, ctypes.byref(size)):
            return False
        # TOKEN_MANDATORY_LABEL starts with the SID pointer of a SID_AND_ATTRIBUTES.
        sid = ctypes.cast(info, ctypes.POINTER(ctypes.c_void_p)).contents
        count = advapi32.GetSidSubAuthorityCount(sid).contents.value
        return advapi32.GetSidSubAuthority(sid, count - 1).contents.value < MEDIUM_INTEGRITY_RID
    finally:
        kernel32.CloseHandle(token)


def _write_denied(path: Path, access: int, *, directory=False) -> bool:
    if os.name != "nt":
        return False
    flags = FILE_FLAG_BACKUP_SEMANTICS if directory else 0
    handle = kernel32.CreateFileW(str(path), access, FILE_SHARE_ALL, None, OPEN_EXISTING, flags, None)
    if handle == INVALID_HANDLE:
        return ctypes.get_last_error() in WRITE_DENIED
    kernel32.CloseHandle(handle)
    return False


def _blocked_directory(path: Path, access: int) -> Path | None:
    for folder in (path, *path.parents):
        try:
            mode = folder.stat().st_mode
        except FileNotFoundError:
            continue
        except PermissionError:
            return folder
        except OSError:
            return None
        needed = access if folder == path else FILE_ADD_SUBDIRECTORY
        if S_ISDIR(mode) and _write_denied(folder, needed, directory=True):
            return folder
        return None
    return None


def blocked_install_path(target: setup.Target) -> Path | None:
    loader_folder = target.root / "me3" if target.kind == setup.KIND_ME3 else target.root
    for folder, access in ((target.plugin_dir, FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY),
                           (loader_folder, FILE_ADD_FILE)):
        if blocked := _blocked_directory(folder, access):
            return blocked
    if _write_denied(target.ini_path, FILE_WRITE_DATA):
        return target.ini_path
    return None


def archive_storage_denied(roots: list[Path]) -> bool:
    return bool(roots) and all(_blocked_directory(root, FILE_ADD_SUBDIRECTORY) for root in roots)
