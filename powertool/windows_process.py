"""Windows process ownership, without PowerShell or third-party dependencies."""

import ctypes
import subprocess
import time
from ctypes import wintypes as w


class _Limits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                ("flags", w.DWORD), ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t),
                ("active", w.DWORD), ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("basic", _Limits), ("io", ctypes.c_ulonglong * 6),
                ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t)]


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
                ("heap", ctypes.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
                ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD), ("name", w.WCHAR * 260)]


class _ThreadEntry(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("tid", w.DWORD),
                ("owner", w.DWORD), ("priority", w.LONG), ("delta", w.LONG), ("flags", w.DWORD)]


def _kernel():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([ctypes.c_void_p, w.LPCWSTR], w.HANDLE),
        "SetInformationJobObject": ([w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL),
        "AssignProcessToJobObject": ([w.HANDLE, w.HANDLE], w.BOOL),
        "OpenProcess": ([w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
        "CloseHandle": ([w.HANDLE], w.BOOL),
        "CreateToolhelp32Snapshot": ([w.DWORD, w.DWORD], w.HANDLE),
        "Process32FirstW": ([w.HANDLE, ctypes.POINTER(_ProcessEntry)], w.BOOL),
        "Process32NextW": ([w.HANDLE, ctypes.POINTER(_ProcessEntry)], w.BOOL),
        "Thread32First": ([w.HANDLE, ctypes.POINTER(_ThreadEntry)], w.BOOL),
        "Thread32Next": ([w.HANDLE, ctypes.POINTER(_ThreadEntry)], w.BOOL),
        "OpenThread": ([w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
        "ResumeThread": ([w.HANDLE], w.DWORD),
    }
    for name, (args, result) in signatures.items():
        fn = getattr(api, name)
        fn.argtypes, fn.restype = args, result
    return api


class ProcessJob:
    """Closing this non-inherited handle kills only our query process tree."""

    def __init__(self):
        self.api = _kernel()
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def attach(self, proc):
        process = self.api.OpenProcess(0x0101, False, proc.pid)  # SET_QUOTA | TERMINATE
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self.api.AssignProcessToJobObject(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self.api.CloseHandle(process)

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None

    def resume(self, proc):
        """Resume the primary thread after assigning a newly suspended process."""
        snapshot = self.api.CreateToolhelp32Snapshot(4, 0)  # TH32CS_SNAPTHREAD
        if snapshot == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        entry = _ThreadEntry()
        entry.size = ctypes.sizeof(entry)
        try:
            ok = self.api.Thread32First(snapshot, ctypes.byref(entry))
            while ok:
                if entry.owner == proc.pid:
                    thread = self.api.OpenThread(0x0002, False, entry.tid)  # THREAD_SUSPEND_RESUME
                    if not thread:
                        raise ctypes.WinError(ctypes.get_last_error())
                    try:
                        if self.api.ResumeThread(thread) == 0xFFFFFFFF:
                            raise ctypes.WinError(ctypes.get_last_error())
                        return
                    finally:
                        self.api.CloseHandle(thread)
                ok = self.api.Thread32Next(snapshot, ctypes.byref(entry))
            raise OSError("The suspended query process has no resumable primary thread")
        finally:
            self.api.CloseHandle(snapshot)


def process_snapshot() -> dict[int, tuple[str, int]]:
    api = _kernel()
    handle = api.CreateToolhelp32Snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    result = {}
    entry = _ProcessEntry()
    entry.size = ctypes.sizeof(entry)
    try:
        ok = api.Process32FirstW(handle, ctypes.byref(entry))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        while ok:
            result[entry.pid] = (entry.name, entry.parent)
            ok = api.Process32NextW(handle, ctypes.byref(entry))
    finally:
        api.CloseHandle(handle)
    return result


def desktop_process_ids(snapshot: dict[int, tuple[str, int]]) -> set[int]:
    # The installed OpenAI.Codex desktop app is ChatGPT.exe. Unrelated codex.exe
    # CLI/app-server processes must not be selected by image name.
    selected = {pid for pid, (name, _) in snapshot.items() if name.lower() == "chatgpt.exe"}
    while True:
        children = {pid for pid, (_, parent) in snapshot.items() if parent in selected}
        if children <= selected:
            return selected
        selected.update(children)


def terminate_desktop_tree(pids: set[int], verify, *, protected_pids: set[int] | None = None,
                           timeout: float = 8.0) -> bool:
    """End only the verified instance tree, without window messages or focus.

    Pin every selected process with a handle, validate parent creation times to
    reject reused PIDs, and exclude other instance roots and their descendants.
    """
    protected = set(protected_pids or ())
    if pids & protected:
        raise OSError("目标实例与受保护实例重叠，未关闭任何进程。")
    kernel = _kernel()
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = w.BOOL
    kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel.WaitForSingleObject.restype = w.DWORD
    kernel.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
    kernel.GetProcessTimes.restype = w.BOOL
    kernel.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
    kernel.TerminateProcess.restype = w.BOOL
    handles, births = {}, {}

    def acquire(pid):
        handle = kernel.OpenProcess(0x101001, False, pid)  # TERMINATE | SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        if not handle:
            if ctypes.get_last_error() == 87:
                return None  # already exited
            raise OSError("无法访问目标实例的进程，未关闭任何进程。")
        if kernel.WaitForSingleObject(handle, 0) == 0:
            kernel.CloseHandle(handle)
            return None
        times = [w.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            kernel.CloseHandle(handle)
            raise OSError("无法核对进程创建时间，未关闭任何进程。")
        return handle, (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    try:
        for pid in sorted(pids):
            acquired = acquire(pid)
            if acquired is None:
                continue
            handles[pid], births[pid] = acquired
            path, size = ctypes.create_unicode_buffer(32768), w.DWORD(32768)
            if not kernel.QueryFullProcessImageNameW(handles[pid], 0, path, ctypes.byref(size)) or not verify(pid, path.value):
                raise OSError("目标实例身份无法确认，未关闭任何进程。")
        snapshot = process_snapshot()
        # Adding only children of an already pinned parent preserves boundaries.
        while True:
            added = False
            for pid, (_, parent) in snapshot.items():
                if pid in handles or pid in protected or parent not in handles:
                    continue
                acquired = acquire(pid)
                if acquired is None:
                    continue
                handle, born = acquired
                if born < births[parent]:  # stale parent PID now belongs to our app
                    kernel.CloseHandle(handle)
                    continue
                handles[pid], births[pid] = handle, born
                added = True
            if not added:
                break
        # Roots first: stop the desktop from recreating its renderer/app-server.
        # All permissions and identities were checked before any termination.
        for handle in handles.values():
            if kernel.WaitForSingleObject(handle, 0) != 0:
                if not kernel.TerminateProcess(handle, 1) and kernel.WaitForSingleObject(handle, 0) != 0:
                    raise OSError("部分实例进程未能关闭，请稍后重试。")
        deadline = time.monotonic() + timeout
        while any(kernel.WaitForSingleObject(handle, 0) != 0 for handle in handles.values()):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        return True
    finally:
        for handle in handles.values():
            kernel.CloseHandle(handle)


def stop_desktop_processes(timeout: float = 8.0) -> bool:
    snapshot = process_snapshot()
    selected = desktop_process_ids(snapshot)
    if not selected:
        return True
    # Target only the desktop root(s), not every Codex CLI on the computer.
    roots = sorted(pid for pid in selected if snapshot[pid][1] not in selected)
    for pid in roots:
        subprocess.run(["taskkill", "/F", "/PID", str(pid), "/T"], capture_output=True,
                       timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.monotonic() + timeout
    while True:
        latest = process_snapshot()
        remaining = selected.intersection(latest) | desktop_process_ids(latest)
        if not remaining:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
