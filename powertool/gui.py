"""Small Windows control window; actual quota/turn details stay inside Codex."""
from __future__ import annotations

import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

from . import capture, theme
from .desktop import Desktop
from .storage import read_json, write_json

BG="#10192b"; CARD="#1b2940"; TEXT="#edf4ff"; DIM="#b4c4dc"; ACCENT="#a4d7ed"; DARK="#14273b"
FONT="Segoe UI"


class Control:
    def __init__(self, root, account):
        self.root, self.account = root, account
        self.messages=queue.Queue()
        self.worker=Desktop(account.home,account.data,account,self.messages.put)
        self.settings_path=account.data/"settings.json"
        self.settings=read_json(self.settings_path,{})
        self.current=tk.StringVar(value=self._name())
        self.server=tk.StringVar(value="未连接 · 打开专用 Codex 窗口后使用")
        self.panel=tk.BooleanVar(value=self.settings.get("panel",True))
        self.worker.panel=self.panel.get()
        self.want_timing=tk.BooleanVar(value=capture.status(account.data)["enabled"])
        self.root.title("GPT PowerTool")
        self.root.configure(bg=BG)
        self.root.geometry("630x420")
        self.root.minsize(610,410)
        self.theme_request=0
        self.root.protocol("WM_DELETE_WINDOW",self.close)
        body=tk.Frame(root,bg=BG)
        body.pack(fill="both",expand=True,padx=26,pady=20)
        self._label(body,"GPT PowerTool",24,bold=True).pack(anchor="w")
        self._label(body,"Windows  ·  Codex 聊天额度、测速与背景",11,color=DIM).pack(anchor="w",pady=(4,15))

        card=tk.Frame(body,bg=CARD,padx=15,pady=12)
        card.pack(fill="x",pady=(0,8))
        self._label(card,"背景",12,bold=True,bg=CARD).pack(anchor="w")
        self._label(card,"",10,bg=CARD,color=DIM,textvariable=self.current).pack(anchor="w",pady=(1,7))
        row=tk.Frame(card,bg=CARD)
        row.pack(fill="x")
        self._button(row,"选择图片…",self.choose).pack(side="left",padx=(0,8))
        self._button(row,"内置背景",lambda:self.apply(None)).pack(side="left",padx=(0,8))
        self._button(row,"恢复默认外观",self.restore).pack(side="left")

        card=tk.Frame(body,bg=CARD,padx=15,pady=9)
        card.pack(fill="x")
        row=tk.Frame(card,bg=CARD)
        row.pack(fill="x")
        self._check(row,"聊天用量面板",self.panel,self.panel_changed).pack(side="left",padx=(0,18))
        self._check(row,"持续请求测速",self.want_timing,self.timing_changed).pack(side="left")
        self._label(card,"持续测速可选；首次打开后需重开专用窗口。",10,bg=CARD,color=DIM).pack(anchor="w",pady=(3,0))

        foot=tk.Frame(body,bg=BG)
        foot.pack(fill="x",pady=(13,4))
        self.start_action=self._button(foot,"打开专用 Codex",self.start,primary=True)
        self.start_action.pack(side="left",padx=(0,8))
        self._button(foot,"停止加载",self.worker.stop).pack(side="left")
        self._label(body,"",10,color=DIM,textvariable=self.server,wraplength=555,justify="left").pack(anchor="w")
        self.root.after(150,self.poll)

    @staticmethod
    def _label(parent,text,size,*,bold=False,color=TEXT,bg=BG,**kwargs):
        return tk.Label(parent,text=text,fg=color,bg=bg,font=(FONT,size,"bold" if bold else "normal"),**kwargs)

    @staticmethod
    def _button(parent,text,fn,primary=False):
        return tk.Button(parent,text=text,command=fn,fg=DARK if primary else TEXT,bg=ACCENT if primary else "#314768",
                         activeforeground=TEXT,activebackground="#516789",font=(FONT,10,"bold"),
                         relief="flat",borderwidth=0,padx=10,pady=5)

    @staticmethod
    def _check(parent,text,var,fn):
        return tk.Checkbutton(parent,text=text,variable=var,command=fn,fg=TEXT,bg=CARD,
                              selectcolor=DARK,activebackground=CARD,activeforeground=TEXT,font=(FONT,10))

    def _name(self):
        if self.settings.get("skin")=="original":
            return "官方默认外观"
        return Path(self.settings["image"]).name if self.settings.get("image") else "Dusk Current · 内置玻璃主题"

    def save(self):
        write_json(self.settings_path,self.settings)
        self.current.set(self._name())

    def choose(self):
        selected=filedialog.askopenfilename(title="选择背景图片",filetypes=[("图片","*.png *.jpg *.jpeg *.webp")])
        if selected:
            self.apply(selected)

    def apply(self,selected):
        # Keep the currently applied background if the new file does not validate.
        self.server.set("正在验证和加载背景图片…")
        self.theme_request += 1
        revision = self.theme_request
        def build():
            try:
                payload=theme.build(self.account.data,selected)
                self.messages.put(("theme",revision,selected,payload))
            except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
                self.messages.put(("error",revision,str(exc)))
        threading.Thread(target=build,daemon=True).start()

    def restore(self):
        self.theme_request += 1
        self.worker.payload=None
        self.settings.update(skin="original",image=None)
        self.save()
        self.server.set("已选官方默认外观；如需关闭调试端口，请退出专用窗口。")

    def panel_changed(self):
        self.worker.panel=self.panel.get()
        self.settings["panel"]=self.panel.get()
        self.save()

    def timing_changed(self):
        try:
            capture.set_enabled(self.account.data,self.want_timing.get())
            self.server.set("设置已保存；首次开启时，请重开专用 Codex 窗口。")
        except OSError as exc:
            self.want_timing.set(False)
            self.server.set(str(exc))

    def start(self):
        if self.worker.thread and self.worker.thread.is_alive():
            self.server.set("已经在连接或运行专用 Codex。")
            return
        if self.settings.get("skin")!="original" and self.worker.payload is None:
            self.apply(self.settings.get("image"))
        self.worker.start()

    def poll(self):
        while True:
            try:
                item=self.messages.get_nowait()
            except queue.Empty:
                break
            if isinstance(item,str):
                self.server.set(item)
            elif item[1] != self.theme_request:
                continue
            elif item[0]=="theme":
                _,_,selected,payload=item
                self.worker.payload=payload
                self.settings.update(skin="custom",image=selected)
                self.save()
                self.server.set("背景已验证；专用 Codex 窗口打开后应用。")
            else:
                self.server.set(item[2])
        self.root.after(150,self.poll)

    def close(self):
        self.worker.stop()
        self.server.set("正在恢复专用窗口并停止加载…")
        def check():
            if self.worker.thread and self.worker.thread.is_alive():
                self.root.after(150,check)
            else:
                self.root.destroy()
        check()


def run(account):
    root=tk.Tk()
    Control(root,account)
    root.mainloop()
