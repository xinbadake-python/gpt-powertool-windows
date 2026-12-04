"""Start and decorate only the companion's dedicated Windows desktop profile."""
from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from . import capture, windows as win
from .reply_labels import BADGES, PANEL, PanelHost

ROOT = Path(__file__).resolve().parents[1]
CLEAN_SKIN = "window.__CODEX_DREAM_SKIN_STATE__?.cleanup()"
CLEAN_PANEL = PANEL + "?.close(); " + BADGES + "?.close()"


def launch_args(profile, port):
    return [f"--user-data-dir={profile}", "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={port}"]


def find_owned(profile, executable):
    matches = []
    for pid, (name, _) in win.process_snapshot().items():
        if name.lower() != "chatgpt.exe":
            continue
        try:
            cmd = win.process_command_line(pid)
            location = win.user_data_argument(cmd)
            if not location or Path(location).resolve() != profile:
                continue
            if "--type=" in cmd:
                continue
            if not win.is_codex_executable(win.process_image(pid), executable):
                continue
            started = win.process_started(pid)
            flag = re.search(r'(?:\s|")--remote-debugging-port=(\d+)(?=\s|\"|$)', cmd)
            if started and flag:
                matches.append((pid, started, int(flag[1])))
            elif started:
                raise RuntimeError("Close the companion's existing Codex window before reopening it.")
        except ProcessLookupError:
            continue
        except OSError:
            continue
    if len(matches) > 1:
        raise RuntimeError("More than one companion Codex window matched; close the duplicates.")
    return matches[0] if matches else None


class Desktop:
    def __init__(self, home, data, account, notify):
        self.home, self.data, self.account, self.notify = home, data, account, notify
        self.profile = (data / "desktop-profile").resolve()
        self.payload = None
        self.panel = True
        self.closed = threading.Event()
        self.thread = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.closed.clear()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def stop(self):
        self.closed.set()

    def run(self):
        clients = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            host = PanelHost({"home": str(self.home), "data": self.data, "account": self.account}, pool)
            try:
                self.notify("正在连接 GPT PowerTool 专用 Codex 窗口…")
                exe = win.installed_executable()
                root = find_owned(self.profile,exe)
                if root is None:
                    with socket.socket() as sock:
                        sock.bind(("127.0.0.1",0))
                        port = sock.getsockname()[1]
                    self.profile.mkdir(parents=True, exist_ok=True)
                    env = dict(os.environ,CODEX_HOME=str(self.home),CODEX_SQLITE_HOME=str(self.home))
                    capture.configure(env,self.data,exe,self.home)
                    subprocess.Popen([str(win.desktop_execution_alias()),*launch_args(self.profile,port)],
                                     env=env,cwd=self.data, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    until=time.monotonic()+30
                    while root is None and time.monotonic()<until and not self.closed.wait(.35):
                        root=find_owned(self.profile,exe)
                    if self.closed.is_set():
                        return
                    if root is None or root[2]!=port:
                        raise RuntimeError("专用窗口未完成启动；没有连接其他 Codex 窗口。")
                pid,birth,port=root
                until=time.monotonic()+20
                while not self.closed.is_set():
                    try:
                        win.assert_owner(port,pid,birth,exe)
                        break
                    except ConnectionError:
                        if time.monotonic()>=until:
                            raise
                        self.closed.wait(.35)
                sys.path.insert(0,str(ROOT/"vendor/python"))
                try:
                    import websocket
                finally:
                    sys.path.remove(str(ROOT/"vendor/python"))
                files=[(Path(__file__).parent/name).read_text(encoding="utf-8")
                       for name in ("reply_badges.js","panel.js")]
                self.notify("专用窗口已启动，等待 Codex 登录或打开聊天…")
                renderer_seen = False
                seed = not self.account.state.get("quota")
                while not self.closed.is_set() and win.process_started(pid)==birth:
                    win.assert_owner(port,pid,birth,exe)
                    targets={t["id"]:t for t in win.http_json(port,"/json/list") if t.get("type")=="page"
                             and urlsplit(t.get("url",""))[:3]==("app","-","/index.html")}
                    for key in clients.keys()-targets.keys():
                        clients.pop(key)[0].close()
                    if targets:
                        if not renderer_seen:
                            self.notify("专用 Codex 页面已连接")
                            renderer_seen = True
                        host.finish_jobs()
                        if seed and self.panel:
                            host.schedule_account(time.monotonic(), initial=True)
                            seed = False
                    for key,target in targets.items():
                        try:
                            if key not in clients:
                                connection=win.Cdp(websocket,win.websocket_url(target["webSocketDebuggerUrl"],port,"page"))
                                clients[key]=[connection,object(),0,None]
                            saved=clients[key]
                            client=saved[0]
                            revision=self.payload
                            if revision is not saved[1]:
                                client.evaluate(revision or CLEAN_SKIN)
                                saved[1]=revision
                            if not self.panel:
                                if saved[3] is not None:
                                    client.evaluate(CLEAN_PANEL)
                                    saved[2:]=[0,None]
                                continue
                            value=client.evaluate(PANEL+"?.read()")
                            if not isinstance(value,dict):
                                for script in files:
                                    client.evaluate(script)
                                saved[2:]=[0,{}]
                                value=client.evaluate(PANEL+"?.read()")
                            if not isinstance(value,dict):
                                continue
                            nonce=value.get("refresh",0)
                            refresh=type(nonce) is int and nonce>saved[2]
                            if refresh:
                                saved[2]=nonce
                            change=value.get("captureChange")
                            receipt=saved[3]
                            if isinstance(change,dict) and type(change.get("id")) is int and type(change.get("enabled")) is bool:
                                if not receipt or change["id"]>receipt.get("ack",0):
                                    receipt={"ack":change["id"]}
                                    try:
                                        capture.set_enabled(self.data,change["enabled"])
                                    except OSError:
                                        receipt["error"]="无法更改持续计时设置。"
                            saved[3]=receipt or {}
                            host.render(client,value,refresh,receipt)
                        except (OSError,ValueError,websocket.WebSocketException):
                            if key in clients:
                                clients.pop(key)[0].close()
                    self.closed.wait(.95)
                self.notify("已停止加载。若要关闭调试端口，请退出专用 Codex 窗口。")
            except (OSError,ValueError,RuntimeError) as exc:
                self.notify(f"专用窗口未连接：{exc}")
            finally:
                for client,*_ in clients.values():
                    try:
                        client.evaluate(CLEAN_SKIN+"; "+CLEAN_PANEL)
                    except Exception:
                        pass  # The owned window may have closed already.
                    client.close()
