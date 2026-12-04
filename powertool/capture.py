"""Optional native diagnostics bridge; writes only filtered timing metadata."""
import ctypes
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from .storage import atomic_write

BINARY = Path(__file__).resolve().parents[1] / "bin" / "PowerToolTiming.exe"
PREFIX = "GPTPT_TIMING_"


def capture_directory(data):
    return data / "timing"


def set_enabled(data, enabled):
    if enabled and not BINARY.is_file():
        raise OSError("Request timing helper is not installed.")
    atomic_write(capture_directory(data) / "continuous.enabled", b"on\n" if enabled else b"off\n")


def status(data):
    control = capture_directory(data) / "continuous.enabled"
    try:
        enabled = control.read_bytes() == b"on\n"
    except FileNotFoundError:
        enabled = False
    if not enabled:
        return {"enabled": False, "active": False, "phase": "off"}
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    flags = {}
    for name in ("Failed","Collected"):
        handle = kernel.OpenEventW(0x100000, False, rf"Local\Codex.{PREFIX}Health.v2.{name}")
        if handle:
            try:
                flags[name] = kernel.WaitForSingleObject(handle,0)==0
            finally:
                kernel.CloseHandle(handle)
    phase = "writeFailed" if flags.get("Failed") else "collecting" if flags.get("Collected") else "waiting" if flags else "restart"
    return {"enabled": True, "active": bool(flags), "phase": phase}


def configure(env, data, executable, home):
    for key in tuple(env):
        if key == "CODEX_CLI_PATH" or key.startswith(PREFIX) or (key.startswith("CODEX_") and "_TIMING_" in key):
            del env[key]
    env.pop("CODEX_ROLLOUT_TRACE_ROOT", None)
    if not status(data)["enabled"]:
        return
    native = executable.parent / "resources" / "codex.exe"
    if not native.is_file() or not BINARY.is_file():
        raise FileNotFoundError("Disable optional request timing or install the timing helper.")
    directory = capture_directory(data)
    name = f"capture-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.jsonl"
    env.update(CODEX_CLI_PATH=str(BINARY))
    env.update({PREFIX + key:str(value) for key,value in {
        "NATIVE": native,"CAPTURE":directory / name,"CONTROL":directory / "continuous.enabled",
        "HOME":home,"DIR":directory}.items()})
