"""Optional local resource sampling for the lab. Tracks only explicitly supplied PIDs."""
import ctypes as ct
import os
import time

U32 = ct.c_uint32
U64 = ct.c_uint64
SIZE = ct.c_size_t
PTR = ct.c_void_p


class Counters(ct.Structure):
    _fields_ = [("size", U32), ("faults", U32), ("peak", SIZE), ("rss", SIZE),
                ("other", SIZE * 6), ("private", SIZE)]


class GpuMemory(ct.Structure):
    _fields_ = [("total", U64), ("free", U64), ("used", U64)]


class Meter:
    """User + kernel CPU seconds, process working set and whole-device NVIDIA memory."""
    def __init__(self, gpu=False):
        if os.name != "nt":
            raise OSError("Windows counters unavailable")
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        self.kernel.OpenProcess.restype = PTR
        self.memory = ct.WinDLL("psapi").GetProcessMemoryInfo
        self.nvml = None
        if gpu:
            try:
                nv = ct.WinDLL("nvml.dll", winmode=0x800)
                self.device = PTR()
                if nv.nvmlInit_v2() == 0:
                    if nv.nvmlDeviceGetHandleByIndex_v2(0, ct.byref(self.device)) == 0:
                        self.nvml = nv
                    else:
                        nv.nvmlShutdown()
            except (OSError, AttributeError):
                pass

    def close(self):
        if self.nvml:
            self.nvml.nvmlShutdown()
            self.nvml = None

    def sample(self, pids):
        cpu = rss = private = count = 0
        for pid in pids:
            handle = PTR(self.kernel.OpenProcess(0x410, 0, pid))
            if not handle:
                continue
            try:
                mem = Counters(size=ct.sizeof(Counters))
                times = [U64() for _ in range(4)]
                if (self.kernel.GetProcessTimes(handle, *(ct.byref(t) for t in times))
                        and self.memory(handle, ct.byref(mem), mem.size)):
                    cpu += times[2].value + times[3].value
                    rss += mem.rss
                    private += mem.private
                    count += 1
            finally:
                self.kernel.CloseHandle(handle)
        result = dict(t=time.time(), count=count, rss_mib=round(rss/2**20, 2),
                      private_mib=round(private/2**20, 2), cpu_s=round(cpu/1e7, 5))
        if self.nvml:
            g = GpuMemory()
            if self.nvml.nvmlDeviceGetMemoryInfo(self.device, ct.byref(g)) == 0:
                result.update(gpu_used_mib=round(g.used/2**20, 1), gpu_free_mib=round(g.free/2**20, 1))
        return result
