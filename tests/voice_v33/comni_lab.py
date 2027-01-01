"""Optional Windows-only lab for an existing Comni C++ installation.

Use from a separate terminal. Starts one loopback-only worker, no desktop or gateway.
No port cleanup by name/number, no changes to the vendor installation.
"""
import ctypes as ct
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler


def worker_main(resources, port, cpp):
    sys.path.insert(0, str(resources / "apps/server"))
    import config
    import worker
    from core.processors.cpp_backend import CppBackendWorker
    cfg = config.get_config()
    if cfg.backend != "cpp" or not Path(cfg.cpp_backend.model_dir, cfg.cpp_backend.llm_model).is_file():
        raise RuntimeError("requires preinstalled local C++ model")
    cfg.recording.enabled = False
    cfg.service.data_dir = str(Path.cwd() / "data")
    cfg.cpp_backend.cpp_server_port = cpp
    cfg.cpp_backend.llamacpp_root = str(Path.cwd())

    def require_unused(candidate):
        if candidate != cpp:
            raise RuntimeError("unexpected C++ port")
        with socket.socket() as probe:
            probe.settimeout(.2)
            if probe.connect_ex(("127.0.0.1", cpp)) == 0:
                raise RuntimeError("refusing to use occupied port")

    CppBackendWorker._kill_stale_server_on_port = staticmethod(require_unused)
    sys.argv = ["worker.py", "--host", "127.0.0.1", "--port", str(port),
                "--gpu-id", "0", "--worker-index", "0"]
    worker.main()


class Job:
    """Own just this test process tree, including native model restarts."""
    def __init__(self):
        if struct.calcsize("P") != 8:
            raise RuntimeError("64-bit Windows required")
        k = self.k = ct.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = ct.c_void_p
        self.h = ct.c_void_p(k.CreateJobObjectW(None, None))
        limits = ct.create_string_buffer(144)
        struct.pack_into("I", limits, 16, 0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.h or not k.SetInformationJobObject(self.h, 9, limits, len(limits)):
            raise ct.WinError(ct.get_last_error())

    def assign(self, process):
        if not self.k.AssignProcessToJobObject(self.h, ct.c_void_p(int(process._handle))):
            code = ct.get_last_error()
            process.terminate()
            raise ct.WinError(code)

    def pids(self):
        buf = ct.create_string_buffer(8 + 8*128)
        if not self.k.QueryInformationJobObject(self.h, 3, buf, len(buf), None):
            raise ct.WinError(ct.get_last_error())
        count = struct.unpack_from("I", buf, 4)[0]
        return struct.unpack_from(f"{count}Q", buf, 8)

    def close(self):
        self.k.CloseHandle(self.h)


def supervise(folder):
    from win_meter import Meter
    resources = Path(os.environ["LOCALAPPDATA"]) / "Comni/_internal/resources"
    exe = resources / "python-embed/python.exe"
    if not exe.is_file():
        raise RuntimeError("Comni Python not installed")
    meter = Meter(gpu=True)
    before = meter.sample([])
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "data").mkdir()
    with socket.socket() as a, socket.socket() as b:
        for s in (a, b):
            s.bind(("127.0.0.1", 0))
        port, cpp = (s.getsockname()[1] for s in (a, b))
    env = {key: val for key, val in os.environ.items() if key.upper() in {
        "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "PATH", "PATHEXT",
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "TEMP", "TMP", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "CUDA_PATH"}}
    env.update(PATH=str(exe.parent) + os.pathsep + os.environ["PATH"], COMNI_HOME=str(folder),
               COMNI_MODELS=str(Path(os.environ["LOCALAPPDATA"]) / "MiniCPMO45/models"),
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", NO_PROXY="*", PYTHONUTF8="1")
    job = Job()
    proc = None
    try:
        with (folder / "worker.log").open("wb") as log, (folder / "usage.jsonl").open("w") as stats:
            proc = subprocess.Popen([str(exe), "-B", "-X", "utf8", "-u", str(Path(__file__).resolve()),
                                     "--worker", str(resources), str(port), str(cpp)],
                                    cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
            job.assign(proc)
            observer = build_opener(ProxyHandler({}))
            meta = dict(port=port, cpp=cpp, pid=proc.pid, before=before)
            (folder / "startup.json").write_text(json.dumps(meta))
            ready = False
            check = 0
            while not (folder / "stop").exists():
                if proc.poll() is not None:
                    raise RuntimeError("Comni worker stopped. Check the isolated worker.log")
                now = time.time()
                if now - before["t"] > (2700 if ready else 180):
                    raise TimeoutError("lab time limit")
                pids = job.pids()
                print(json.dumps(dict(pids=pids, **meter.sample(pids))), file=stats, flush=True)
                if not ready and now >= check:
                    check = now + 1
                    try:
                        with observer.open(f"http://127.0.0.1:{port}/health", timeout=.5) as http:
                            ready = json.load(http).get("model_loaded") is True
                    except (OSError, ValueError):
                        pass
                    if ready:
                        meta["ready"] = meter.sample(pids)
                        (folder / "ready.json").write_text(json.dumps(meta))
                        print(f"Ready, port {port}. Create {folder / 'stop'} to stop.", flush=True)
                time.sleep(.2)
    finally:
        job.close()
        if proc is not None:
            proc.wait(timeout=20)
        meter.close()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker_main(Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]))
    elif len(sys.argv) == 2:
        supervise(Path(sys.argv[1]).resolve())
    else:
        raise SystemExit("provide a new temporary lab folder")
