"""Codex app-server account adapter; never opens or copies the login file."""
from __future__ import annotations

import importlib
import json
import os
import platform
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.request import getproxies

from . import VERSION


def codex_executable(explicit=None):
    if explicit:
        candidate = Path(explicit).expanduser().resolve()
        if candidate.suffix.lower() != ".exe" or not candidate.is_file():
            raise ValueError("Select the installed Codex CLI executable (codex.exe).")
        return candidate
    if found := shutil.which("codex.exe"):
        return Path(found)
    wrapper = shutil.which("codex.cmd")
    if wrapper:
        arch = "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x64"
        target = "aarch64" if arch == "arm64" else "x86_64"
        package = Path(wrapper).parent / "node_modules" / "@openai" / "codex"
        exe = f"vendor/{target}-pc-windows-msvc/bin/codex.exe"
        for parent in (package / f"node_modules/@openai/codex-win32-{arch}",
                       package.parent / f"codex-win32-{arch}", package):
            candidate = parent / exe
            if candidate.is_file():
                return candidate
    raise FileNotFoundError("Install the official Codex CLI or supply --codex-exe.")


def active_home(explicit=None):
    return Path(explicit or os.environ.get("CODEX_HOME") or (Path.home() / ".codex")).expanduser().resolve()


def normalize_windows(result):
    limits = (result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits") or {}
    out = {}
    for raw in (limits.get("primary"), limits.get("secondary")):
        if not isinstance(raw, dict):
            continue
        key = {300: "5h", 10080: "7d"}.get(raw.get("windowDurationMins"))
        used, reset = raw.get("usedPercent"), raw.get("resetsAt")
        if key and type(used) in (int, float) and 0 <= used <= 100:
            out[key] = {"used": used, "remaining": 100 - used,
                        "reset": reset if type(reset) is int and reset > 0 else None}
    return out, limits.get("planType")


def _environment(home, runtime):
    env = dict(os.environ, CODEX_HOME=str(home), CODEX_SQLITE_HOME=str(runtime), NO_COLOR="1")
    for scheme, server in getproxies().items():
        if scheme in {"http", "https"} and server:
            env.setdefault(scheme.upper() + "_PROXY", server)
    if not env.get("CODEX_CA_CERTIFICATE") and not env.get("SSL_CERT_FILE"):
        for name in ("certifi", "pip._vendor.certifi"):
            try:
                ca = importlib.import_module(name).where()
            except ImportError:
                continue
            if Path(ca).is_file():
                env["CODEX_CA_CERTIFICATE"] = ca
                break
    return env


def query(home, runtime, executable=None, *, timeout=24):
    """Ask the signed-in native service over stdio and return only public quota fields."""
    runtime.mkdir(parents=True, exist_ok=True)
    args = [str(codex_executable(executable)), "app-server", "--listen", "stdio://",
            "-c", "log_dir=" + json.dumps(str(runtime)),
            "-c", "sqlite_home=" + json.dumps(str(runtime)),
            "-c", "analytics.enabled=false"]
    with subprocess.Popen(args, cwd=runtime, env=_environment(home, runtime), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        messages = queue.Queue()

        def receive():
            for line in proc.stdout:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict) and "id" in item:
                    messages.put(item)
            messages.put(None)

        reader = threading.Thread(target=receive, daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout

        def request(method, ident=None, params=None):
            body = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                body["params"] = params
            if ident is not None:
                body["id"] = ident
            proc.stdin.write(json.dumps(body) + "\n")
            proc.stdin.flush()
            if ident is None:
                return None
            try:
                while True:
                    item = messages.get(timeout=max(0, deadline-time.monotonic()))
                    if item is None:
                        raise RuntimeError(f"Codex app-server stopped during {method}.")
                    if item.get("id") == ident:
                        if "error" in item:
                            raise RuntimeError(f"Codex rejected {method} (RPC {item['error'].get('code', '?')}).")
                        return item.get("result", {})
            except queue.Empty as exc:
                raise TimeoutError(f"Codex did not answer {method}.") from exc

        try:
            request("initialize", 1, {"clientInfo": {
                "name": "gpt-powertool", "title": "GPT PowerTool",
                "version": VERSION}})
            request("initialized")
            account = request("account/read", 2, {"refreshToken": False}).get("account")
            if not isinstance(account, dict) or account.get("type") not in {"chatgpt", "chatgptAuthTokens"}:
                raise RuntimeError("Sign in to ChatGPT in the selected Codex home to read subscription quota.")
            result = request("account/rateLimits/read", 3)
            windows, plan = normalize_windows(result)
            if not windows:
                raise RuntimeError("The current Codex login did not return 5h or 7d quota.")
            return {"observed": time.time(), "plan": plan or account.get("planType"),
                    "windows": windows}, account.get("email")
        finally:
            if proc.poll() is None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
