"""Verified same-user, loopback transport for the companion's own Codex window."""
import ctypes
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import re
import socket
import struct
import time
import urllib.parse
import urllib.request

from .windows_process import process_snapshot

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise OSError("CDP redirects are not allowed")

HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

def installed_executable() -> Path:
    # WindowsApps cannot normally be enumerated. Resolve the registered package
    # instead, so a desktop update does not leave stale versioned shortcuts.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    find = kernel.FindPackagesByPackageFamily
    find.argtypes = [w.LPCWSTR, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.POINTER(w.LPWSTR),
                     ctypes.POINTER(w.DWORD), w.LPWSTR, ctypes.POINTER(w.DWORD)]
    find.restype = w.LONG
    count, size = w.DWORD(), w.DWORD()
    family = "OpenAI.Codex_2p2nqsd0c76g0"
    if find(family, 0x10, ctypes.byref(count), None, ctypes.byref(size), None, None) != 122:
        raise RuntimeError("没有找到已登记的 Codex 桌面应用。")
    if not 0 < count.value < 1024 or not 0 < size.value < 1024 * 1024:
        raise RuntimeError("Codex 应用登记信息不可用。")
    names = (w.LPWSTR * count.value)()
    buffer = ctypes.create_unicode_buffer(size.value)
    properties = (w.DWORD * count.value)()
    if find(family, 0x10, ctypes.byref(count), names, ctypes.byref(size), buffer, properties) != 0:
        raise RuntimeError("无法读取 Codex 应用登记信息。")
    get = kernel.GetPackagePathByFullName
    get.argtypes, get.restype = [w.LPCWSTR, ctypes.POINTER(w.DWORD), w.LPWSTR], w.LONG
    candidates = []
    for name in names[:count.value]:
        length = w.DWORD()
        if get(name, ctypes.byref(length), None) != 122:
            continue
        path = ctypes.create_unicode_buffer(length.value)
        if get(name, ctypes.byref(length), path) == 0:
            candidate = Path(path.value) / "app" / "ChatGPT.exe"
            if candidate.is_file():
                candidates.append(candidate)
    def version(path):
        return tuple(map(int, re.search(r"OpenAI\.Codex_([\d.]+)_", str(path))[1].split(".")))
    if not candidates:
        raise RuntimeError("没有找到已安装的 Codex 桌面应用。")
    return max(candidates, key=version)


def desktop_execution_alias() -> Path:
    """Keep the MSIX identity while CreateProcess passes the instance's env.

    Running the versioned WindowsApps EXE directly loses package identity and
    prevents the Windows updater from reading the current package publisher.
    """
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    alias = local / "Microsoft" / "WindowsApps" / "chatgpt-desktop.exe"
    if not alias.is_file():
        raise RuntimeError("ChatGPT 的 Windows 应用执行别名不可用。请在 Windows 设置的“应用执行别名”中启用 chatgpt-desktop.exe。")
    return alias


def is_codex_executable(image_path: str, executable: Path) -> bool:
    """Accept the installed app or an older version of the same package that is still running after an update."""
    path = Path(image_path).resolve()
    if path == executable:
        return True
    package = path.parent.parent
    return (path.name.lower() == "chatgpt.exe" and path.parent.name.lower() == "app"
            and re.fullmatch(r"OpenAI\.Codex_[\d.]+_x64__2p2nqsd0c76g0", package.name, re.I) is not None
            and os.path.normcase(str(package.parent)) == os.path.normcase(str(executable.parent.parent.parent)))


def process_command_line(pid: int) -> str:
    """Read same-user command line without WMI or a PowerShell dependency."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    nt = ctypes.WinDLL("ntdll")
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    kernel.GetExitCodeProcess.restype = w.BOOL
    nt.NtQueryInformationProcess.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                            w.ULONG, ctypes.POINTER(w.ULONG)]
    nt.NtQueryInformationProcess.restype = w.LONG
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER: PID no longer exists.
            raise ProcessLookupError(f"桌面进程 {pid} 已退出。")
        raise OSError(f"无法核对桌面进程 {pid} 的数据目录（WinError {error}）。")

    def read_error(message):
        # A snapshot can outlive its process, including after termination.
        # Ignore only a confirmed exit; inaccessible live processes still block.
        code = w.DWORD()
        if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:
            raise ProcessLookupError(f"桌面进程 {pid} 已退出。")
        raise OSError(message)

    try:
        needed = w.ULONG()
        nt.NtQueryInformationProcess(handle, 60, None, 0, ctypes.byref(needed))
        if not needed.value or needed.value > 1024 * 1024:
            read_error("无法读取桌面进程的启动路径。")
        buffer = ctypes.create_string_buffer(needed.value)
        result = nt.NtQueryInformationProcess(handle, 60, buffer, needed.value, ctypes.byref(needed))
        if result < 0:
            read_error("无法核对桌面进程的启动路径。")
        class UnicodeString(ctypes.Structure):
            _fields_ = [("length", w.USHORT), ("maximum", w.USHORT), ("data", ctypes.c_void_p)]
        value = UnicodeString.from_buffer(buffer)
        return ctypes.wstring_at(value.data, value.length // 2) if value.data else ""
    finally:
        kernel.CloseHandle(handle)


def process_started(pid: int) -> int | None:
    """Creation time of a live process, so a reused PID is never mistaken for it."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        times = (w.FILETIME * 4)()
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        code = w.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
            return None  # not STILL_ACTIVE
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def user_data_argument(command: str) -> str | None:
    match = re.search(r'"--user-data-dir=([^"]+)"|--user-data-dir="([^"]+)"|--user-data-dir=([^\s"]+)', command)
    return next(value for value in match.groups() if value is not None) if match else None


def process_image(pid: int) -> str:
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        raise OSError('process identity unavailable')
    try:
        value, count = ctypes.create_unicode_buffer(32768), w.DWORD(32768)
        if not kernel.QueryFullProcessImageNameW(handle, 0, value, ctypes.byref(count)):
            raise OSError('process image unavailable')
        return value.value
    finally:
        kernel.CloseHandle(handle)


def tcp_listeners(port: int) -> list[tuple[str, int]]:
    api = ctypes.WinDLL('iphlpapi', use_last_error=True).GetExtendedTcpTable
    api.argtypes, api.restype = [ctypes.c_void_p, ctypes.POINTER(w.DWORD), w.BOOL, w.ULONG, ctypes.c_int, w.ULONG], w.DWORD
    result = []
    for family, row_size in ((2, 24), (23, 56)):
        size = w.DWORD()
        error = api(None, ctypes.byref(size), False, family, 5, 0)
        if error not in (0, 122) or not 4 <= size.value <= 4 * 1024 * 1024:
            raise OSError('listener inventory unavailable')
        buffer = ctypes.create_string_buffer(size.value)
        if api(buffer, ctypes.byref(size), False, family, 5, 0):
            raise OSError('listener inventory failed')
        raw = buffer.raw[:size.value]
        count = struct.unpack_from('<I', raw)[0]
        if 4 + row_size * count > len(raw):
            raise OSError('listener table was truncated')
        for index in range(count):
            offset = 4 + index * row_size
            if family == 2:
                state, addr, local_port, _, _, pid = struct.unpack_from('<6I', raw, offset)
                address = socket.inet_ntop(socket.AF_INET, struct.pack('<I', addr))
            else:
                local_port, state, pid = (struct.unpack_from('<I', raw, offset + place)[0] for place in (20, 48, 52))
                address = socket.inet_ntop(socket.AF_INET6, raw[offset:offset+16])
            if state == 2 and socket.ntohs(local_port & 0xffff) == port:
                result.append((address, pid))
    return result


def assert_owner(port: int, root_pid: int, started: int, executable: Path):
    if process_started(root_pid) != started or not is_codex_executable(process_image(root_pid), executable):
        raise OSError('the selected app instance changed')
    snapshot = process_snapshot()
    listeners = tcp_listeners(port)
    if not listeners:
        raise ConnectionError('the selected instance has no debugging listener')
    for address, pid in listeners:
        if address not in ('127.0.0.1', '::1'):
            raise OSError('debugging listener is not loopback-only')
        current, seen = pid, set()
        while current != root_pid and current not in seen and current in snapshot:
            seen.add(current)
            current = snapshot[current][1]
        if current != root_pid or not is_codex_executable(process_image(pid), executable):
            raise OSError('debugging port belongs to another process')


def http_json(port: int, route: str):
    with HTTP.open(f'http://127.0.0.1:{port}{route}', timeout=2) as response:
        if response.geturl() != f'http://127.0.0.1:{port}{route}':
            raise OSError('CDP redirect rejected')
        data = response.read(1048577)
    if len(data) > 1048576:
        raise OSError('CDP response is oversized')
    return json.loads(data)


def websocket_url(value: str, port: int, kind: str) -> str:
    url = urllib.parse.urlsplit(value)
    if (url.scheme != 'ws' or url.hostname != '127.0.0.1' or url.port != port
            or url.username or url.password or url.query or url.fragment
            or not re.fullmatch(r'/devtools/' + kind + r'/[A-Za-z0-9._-]{1,200}', url.path)):
        raise OSError('CDP websocket outside the verified loopback endpoint')
    return value


class Cdp:
    def __init__(self, websocket, url):
        self.timeout_errors = (TimeoutError, getattr(websocket, 'WebSocketTimeoutException', TimeoutError))
        try:
            self.ws = websocket.create_connection(url, timeout=3, suppress_origin=True,
                http_no_proxy=['127.0.0.1'], redirect_limit=0)
        except self.timeout_errors as error:
            raise TimeoutError('CDP connection timed out') from error
        self.next_id = 0

    def call(self, method: str, params: dict):
        self.next_id += 1
        self.ws.send(json.dumps({'id': self.next_id, 'method': method, 'params': params}))
        deadline = time.monotonic() + 4
        for _ in range(256):
            if time.monotonic() > deadline:
                break
            try:
                raw = self.ws.recv()
            except self.timeout_errors as error:
                raise TimeoutError('CDP response timed out') from error
            if len(raw) > 1048576:
                raise OSError('oversized CDP message')
            data = json.loads(raw)
            if data.get('id') != self.next_id:
                continue
            if 'error' in data:
                raise OSError('CDP method unavailable')
            return data.get('result', {})
        raise TimeoutError('CDP response timed out')

    def evaluate(self, expression):
        result = self.call('Runtime.evaluate', {'expression': expression, 'returnByValue': True, 'awaitPromise': True})
        if result.get('exceptionDetails'):
            raise OSError('theme renderer rejected the payload')
        return result.get('result', {}).get('value')

    def close(self):
        self.ws.close()
