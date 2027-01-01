"""Build isolated stdio launches. Only fixed local settings go on the command line."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile


IDENTITY = "Play an offline game teammate. Return only a single JSON intent. No tools."
# An empty allow list is distinct from an omitted one in DSH's native tool registry.
DSH_PATCH = [
    {"id": "acp", "config": {"provider": "deepseek-account", "model": "deepseek-flash"}},
    {"id": "tool-registry-native", "config": {"allow": []}},
    {"id": "tool-registry-ptc", "disabled": True},
    {"id": "system-prompt", "config": {"includeRuntimeContext": False,
                                      "includeHarnessIdentity": False, "personaPrefix": IDENTITY}},
    {"id": "session-log-deepseek", "config": {"enabled": False}},
    *({"id": name, "disabled": True} for name in (
        "agent-instructions", "working-directory-context", "upstream-skills", "skill-filesystem",
        "session-telemetry-otel", "tool-pwsh", "tool-bash", "tool-fs", "tool-fs-search",
        "tool-web", "tool-skill", "tool-workflow", "tool-subagent", "tool-subagent-fork",
        "tool-agent-team", "tool-subagent-control", "tool-jobs", "tool-todo", "tool-goal",
    )),
]
MCODE_CONFIG = {
    "permissionMode": "default",
    "sessionTitle": {"enabled": False},
    "agents": {"default": {"persona": {"enabled": False}, "tools": [], "builtinTools": [],
                           "skills": [], "features": {"mavis": False, "delegation": False,
                                                      "webSearch": False}}},
    "beta": dict.fromkeys(("autoMemory", "skillEvolve", "browserBridge", "browserUseTooling",
                           "mcodeTools", "pluginMarketplaces", "ptc", "ptcScripts", "ptcStore",
                           "advisor", "promptOverride", "threadGoal"), False),
    "memory": {"enabled": False, "v2_enabled": False, "proactive": False},
    "skills": {"external": {"enabled": False}},
    "askUser": {"enabled": False},
    "skillEvolve": {"enabled": False},
    "dataContribution": {"enabled": False},
}


def command(kind, argv):
    if kind not in ("dsh", "mcode", "stdio"):
        raise ValueError("unknown voice provider")
    if argv is not None:
        if not isinstance(argv, (list, tuple)) or not argv or not all(
                isinstance(arg, str) and arg and "\0" not in arg for arg in argv):
            raise ValueError("expected a nonempty argument list")
        return tuple(argv)
    if kind == "stdio":
        raise ValueError("stdio requires argv")
    exe = shutil.which(kind)
    if not exe and kind == "dsh" and os.name == "nt":
        desktop = (Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
                   / "Programs/DeepSeek Harness/resources/runtime/cli/bin/dsh.cmd")
        if desktop.is_file():
            exe = str(desktop)
    if not exe and kind == "mcode" and os.name == "nt":
        desktop = Path.home() / ".minimax-code/mcode.cmd"
        if desktop.is_file():
            exe = str(desktop)
    return (exe or kind, "acp")


def prepare(kind, argv, root):
    cwd = root / "work"
    cwd.mkdir()
    keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG", "LC_ALL",
            "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PROGRAMDATA", "SYSTEMDRIVE"}
    if kind != "stdio":
        keep.update(("USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH",
                     "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR"))
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update(TMP=str(root), TEMP=str(root), TMPDIR=str(root), PYTHONUTF8="1",
               PYTHONIOENCODING="utf-8", DO_NOT_TRACK="1")
    args = list(argv)
    if kind == "stdio":
        env.update(HOME=str(root), USERPROFILE=str(root))
    elif kind == "dsh":
        path = root / "voice.yaml"
        patch = DSH_PATCH + [{"id": "session-persistence-jsonl",
                              "config": {"root": str(root / "sessions")}}]
        path.write_text(json.dumps(patch), "utf-8")
        args.extend(("--patch", str(path)))
        env["DSH_PERMISSION_MODE"] = "read-only"
        # Execute the bundled desktop CLI directly, without a cmd.exe intermediary.
        exe = Path(shutil.which(args[0]) or args[0])
        if exe.name.lower() == "dsh.cmd" and len(exe.parents) >= 5:
            base = exe.parents[4]
            app = base / "DeepSeek Harness.exe"
            script = base / "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
            if app.is_file() and (base / "resources/app.asar").is_file():
                env["ELECTRON_RUN_AS_NODE"] = "1"
                args[:1] = [str(app), "--expose-internals", str(script)]
    else:
        path = root / "config.yaml"
        path.write_text(json.dumps(MCODE_CONFIG), "utf-8")
        env["MCODE_DISABLE_TELEMETRY"] = "1"
        args.extend(("--config", str(path), "--no-ptc", "--system-prompt", IDENTITY))
    return args, cwd, env


def _job(pid):
    """Keep any Windows wrapper and its descendants in one disposable job."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    process = kernel.OpenProcess(0x0101, False, pid)  # SET_QUOTA | TERMINATE
    try:
        if not process or not kernel.AssignProcessToJobObject(job, process):
            error = ctypes.get_last_error()
            kernel.CloseHandle(job)
            raise ctypes.WinError(error)
    finally:
        if process:
            kernel.CloseHandle(process)

    def kill():
        try:
            if not kernel.TerminateJobObject(job, 1):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(job)
    return kill


# On Windows CreateProcess runs synchronously even in create_subprocess_exec.
# Starting desktop DSH can take longer than an entire Bridge read deadline.
# Start our small bundled interpreter on the event loop and let that process
# launch ACP. It shares the original pipes, without buffering any ACP bytes.
# Wait for the parent to install its Job before starting any descendants.
_WINDOWS_ACP = """
import os, subprocess, sys
if os.read(0, 1) != b'1':
    sys.exit(1)
sys.exit(subprocess.call(sys.argv[1:], stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr,
                         creationflags=subprocess.CREATE_NO_WINDOW))
"""


class Child:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="echo-", ignore_cleanup_errors=True)
        self.proc = None
        self.kill_job = None

    async def start(self, kind, argv, limit):
        args, self.cwd, env = prepare(kind, argv, Path(self.tmp.name))
        delegated = os.name == "nt" and kind in ("dsh", "mcode")
        if delegated:
            args = [sys.executable, "-I", "-B", "-S", "-c", _WINDOWS_ACP, *args]
        flags = (dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == "nt"
                 else dict(start_new_session=True))
        self.proc = await asyncio.create_subprocess_exec(
            *args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=self.cwd, env=env, limit=limit, **flags)
        if os.name == "nt":
            self.kill_job = _job(self.proc.pid)
        if delegated:
            self.proc.stdin.write(b"1")
            await self.proc.stdin.drain()

    async def close(self):
        try:
            if self.proc:
                if self.kill_job:
                    try:
                        self.kill_job()
                    except OSError:
                        if self.proc.returncode is None:
                            self.proc.kill()
                elif os.name != "nt":
                    try:
                        os.killpg(self.proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif self.proc.returncode is None:
                    self.proc.kill()
                self.proc.stdin.close()
                # Overlong/noisy output can leave a StreamReader paused. Resume it
                # after termination so wait() can observe the pipe closing.
                while await self.proc.stdout.read(65536):
                    pass
                await self.proc.wait()
        finally:
            await asyncio.to_thread(self.tmp.cleanup)
