"""Watch the actual game started by Setup, independent of the launcher and DLL."""
import asyncio
import ctypes as ct
from ctypes import wintypes as w
import json
import ntpath
import os


_GAME = "eldenring.exe"
_QUERY_LIMITED = 0x1000
_SYNCHRONIZE = 0x100000
_EPOCH_TICKS = 116444736000000000  # 100 ns ticks from 1601 to the Unix epoch

# Internal console exit codes. The supervisor translates them to fixed,
# non-sensitive reasons and keeps Setup's public 0 / 1 / 3 interface.
SESSION_REASONS = {
    10: "frame_timeout", 11: "session_changed", 12: "world_changed",
    13: "not_granted", 14: "disconnected", 15: "unknown_result",
}


# This module is available in both the console and the Setup doctor, even
# when the game protocol or the model runtime cannot be imported.
HISTORY_LIMIT = 32
HISTORY_FILE = "voice-recovery-history.json"
RECOVERY_TOOLS = ("get_battlefield", "get_actor", "get_abilities", "wait_events", "move",
                  "gesture", "cancel", "focus", "position", "cast", "set_rule", "get_history")
RECOVERY_STAGES = ("game_eof", "game_invalid", "game_heartbeat", "game_io", "tool_timeout",
                   "tool_eof", "tool_io", "tool_reply", "voice_host")


def recovery_item(data, *, history=False):
    """Fixed fields only. Never carry arbitrary data forward from the old log."""
    if not isinstance(data, dict):
        return None
    state, reason = data.get("state"), data.get("reason")
    stage, tool = data.get("stage"), data.get("tool")
    elapsed, attempt, stamp = data.get("elapsed_ms"), data.get("attempt"), data.get("updated_at")
    stages = RECOVERY_STAGES
    reasons = tuple(SESSION_REASONS.values())
    if history:
        stages += ("game_frame", "tool_slow", "model_timeout", "model_io", "model_invalid",
                   "model_warmup", "model_context")
        reasons += ("frame_wait", "provider", "scope_changed", "turn_cancelled")
    if (state not in ("waiting", "restored") or reason not in reasons
            or stage not in stages or tool not in ("", *RECOVERY_TOOLS)
            or type(stamp) is not int or not 0 < stamp < 2**40
            or type(elapsed) is not int or not 0 <= elapsed <= 86400000
            or type(attempt) is not int or not 1 <= attempt <= 1000000):
        return None
    item = dict(state=state, reason=reason, stage=stage, tool=tool, elapsed_ms=elapsed,
                attempt=attempt, updated_at=stamp)
    if history:
        context = data.get("model_context", "none")
        if context not in ("none", "preserved", "reset"):
            return None
        item["model_context"] = context
    return item


def recovery_history(directory):
    path = directory / HISTORY_FILE
    try:
        if path.is_symlink() or not path.is_file():
            return []
        with path.open("rb") as stream:
            raw = stream.read(16385)
        rows = json.loads(raw) if len(raw) <= 16384 else None
        if not isinstance(rows, list):
            return []
        return [item for row in rows[-HISTORY_LIMIT:] if (item := recovery_item(row, history=True))]
    except (OSError, ValueError, RecursionError):
        return []


def session_exit(reason):
    if reason in ("unavailable", "inactive"):
        reason = "frame_timeout"
    elif reason == "disconnected: unknown_result":
        reason = "unknown_result"
    return next((code for code, name in SESSION_REASONS.items() if name == reason), 1)


def _canonical(path):
    # Resolve Steam library junctions and short names before comparing full paths.
    path = ntpath.normcase(ntpath.realpath(path))
    if path.startswith("\\\\?\\unc\\"):
        return "\\\\" + path[8:]
    return path.removeprefix("\\\\?\\")


class _Process(ct.Structure):
    _fields_ = [("session", w.DWORD), ("pid", w.DWORD),
                ("name", w.LPWSTR), ("sid", w.LPVOID)]


class _Windows:
    def __init__(self):
        k = self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        k.ProcessIdToSessionId.argtypes = (w.DWORD, w.LPDWORD)
        k.OpenProcess.argtypes = (w.DWORD, w.BOOL, w.DWORD)
        k.OpenProcess.restype = w.HANDLE
        k.GetProcessTimes.argtypes = (w.HANDLE, *([w.LPFILETIME] * 4))
        k.QueryFullProcessImageNameW.argtypes = (w.HANDLE, w.DWORD, w.LPWSTR, w.LPDWORD)
        k.WaitForSingleObject.argtypes = (w.HANDLE, w.DWORD)
        k.WaitForSingleObject.restype = w.DWORD
        k.GetExitCodeProcess.argtypes = (w.HANDLE, w.LPDWORD)
        k.CloseHandle.argtypes = (w.HANDLE,)
        session = w.DWORD()
        if not k.ProcessIdToSessionId(os.getpid(), ct.byref(session)):
            raise ct.WinError(ct.get_last_error())
        self.session = session.value
        wts = self.wts = ct.WinDLL("wtsapi32", use_last_error=True)
        wts.WTSEnumerateProcessesW.argtypes = (
            w.HANDLE, w.DWORD, w.DWORD, ct.POINTER(ct.POINTER(_Process)), w.LPDWORD)
        wts.WTSFreeMemory.argtypes = (w.LPVOID,)
        wts.WTSFreeMemory.restype = None
        u = self.user = ct.WinDLL("user32", use_last_error=True)
        u.FindWindowW.argtypes = (w.LPCWSTR, w.LPCWSTR)
        u.FindWindowW.restype = w.HWND
        u.GetWindowThreadProcessId.argtypes = (w.HWND, w.LPDWORD)
        u.GetWindowThreadProcessId.restype = w.DWORD

    def window_pid(self):
        """Some packaged runtimes see an incomplete WTS list. Return a hint only."""
        window = self.user.FindWindowW("ELDEN RING™", None)
        pid, session = w.DWORD(), w.DWORD()
        if (window and self.user.GetWindowThreadProcessId(window, ct.byref(pid))
                and pid.value and self.kernel.ProcessIdToSessionId(pid.value, ct.byref(session))
                and session.value == self.session):
            return pid.value
        return None

    def game_pids(self):
        entries, count = ct.POINTER(_Process)(), w.DWORD()
        if not self.wts.WTSEnumerateProcessesW(None, 0, 1, ct.byref(entries), ct.byref(count)):
            raise ct.WinError(ct.get_last_error())
        try:
            return [p.pid for p in entries[:count.value]
                    if p.session == self.session and (p.name or "").lower() == _GAME]
        finally:
            self.wts.WTSFreeMemory(entries)

    def matches(self, handle, since_ns, expected):
        created, end, kernel, user = (w.FILETIME() for _ in range(4))
        if not self.kernel.GetProcessTimes(handle, ct.byref(created), ct.byref(end),
                                           ct.byref(kernel), ct.byref(user)):
            return False
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        if (ticks - _EPOCH_TICKS) * 100 < since_ns:
            return False
        # Recheck the image on the opened handle in case a snapshot PID was reused.
        path = ct.create_unicode_buffer(32768)
        size = w.DWORD(len(path))
        if not self.kernel.QueryFullProcessImageNameW(handle, 0, path, ct.byref(size)):
            return False
        if ntpath.basename(path.value).lower() != _GAME:
            return False
        return expected is None or _canonical(path.value) == expected

    def exited(self, handle, can_wait):
        if can_wait:
            status = self.kernel.WaitForSingleObject(handle, 0)
            if status in (0, 258):  # WAIT_OBJECT_0, WAIT_TIMEOUT
                return status == 0
        else:
            code = w.DWORD()
            if self.kernel.GetExitCodeProcess(handle, ct.byref(code)):
                return code.value != 259  # STILL_ACTIVE
        raise ct.WinError(ct.get_last_error())


async def wait_game_exit(since_ns: int, game_exe: str | None, *,
                         timeout: float = 120.0, poll: float = .25,
                         started: asyncio.Event | None = None) -> None:
    """Watch one new local game process. Only discovery has a timeout."""
    if since_ns <= 0:
        raise ValueError("expected the game launch time in Unix nanoseconds")
    expected = _canonical(game_exe) if game_exe is not None else None
    api = _Windows()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        candidates = api.game_pids()
        # Only use the window hint with a known installation. The same handle,
        # launch time, executable and full path checks apply to both sources.
        if not candidates and expected is not None:
            pid = api.window_pid()
            if pid:
                candidates.append(pid)
        for pid in candidates:
            handle = api.kernel.OpenProcess(_QUERY_LIMITED | _SYNCHRONIZE, False, pid)
            can_wait = bool(handle)
            if not handle:
                # An elevated game may grant limited queries but deny SYNCHRONIZE.
                handle = api.kernel.OpenProcess(_QUERY_LIMITED, False, pid)
            if not handle:
                continue
            try:
                if not api.matches(handle, since_ns, expected):
                    continue
                # A handle stays tied to this game even after exit and PID reuse.
                while not api.exited(handle, can_wait):
                    if started is not None:
                        started.set()
                        started = None
                    await asyncio.sleep(poll)
                return
            finally:
                api.kernel.CloseHandle(handle)
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError("No matching eldenring.exe started in this Windows session")
        await asyncio.sleep(min(poll, remaining))
