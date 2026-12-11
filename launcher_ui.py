"""本机测试管理界面。所有 Tk 操作均留在主线程。"""
from __future__ import annotations

import ast
import json
import queue
import threading
import tkinter as tk
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

from launcher import ROOT, Processes, service_commands
from launcher_settings import setting_description
from launcher_support import (AdminClient, EnvFile, Redactor, SECRET_NAME, MAX_PERSONA_CHARS,
                              api_addresses, atomic_write, configuration_warnings, prepare_tk)


class Tooltip:
    def __init__(self, widget, text: str):
        self.widget, self.text, self.window, self.timer = widget, text, None, None
        widget.bind("<Enter>", self.enter, add=True)
        widget.bind("<Leave>", self.leave, add=True)
        widget.bind("<ButtonPress>", self.leave, add=True)
        widget.bind("<Destroy>", self.leave, add=True)

    def enter(self, _=None):
        self.timer = self.widget.after(550, self.show)

    def show(self):
        self.timer = None
        self.window = tk.Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.geometry(f"+{self.widget.winfo_rootx()+15}+{self.widget.winfo_rooty()+25}")
        ttk.Label(self.window, text=self.text, wraplength=520, padding=9,
                  relief="solid").pack()

    def leave(self, _=None):
        if self.timer:
            self.widget.after_cancel(self.timer)
            self.timer = None
        if self.window:
            self.window.destroy()
            self.window = None


class Launcher:
    def __init__(self, root=None, project: Path = ROOT):
        self.project = project
        if root is None:
            prepare_tk(project)
        self.root = root or tk.Tk()
        self.root.title("MineMate · 测试控制台")
        self.root.geometry("1180x850")
        self.root.minsize(900, 660)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        self.envs = {"Node": EnvFile(project / "minecraft-bot"), "Python": EnvFile(project / "agent")}
        self.redactor = Redactor(*(env.values for env in self.envs.values()))
        self.queue = queue.Queue(maxsize=2000)
        self.overflow = threading.Event()
        self.processes = Processes(self.log)
        self.lifecycle = ThreadPoolExecutor(max_workers=1, thread_name_prefix="launcher-process")
        self.network = ThreadPoolExecutor(max_workers=4, thread_name_prefix="launcher-http")
        self.process_jobs, self.http_jobs = [], []
        self.closing = self.command_pending = False
        self.client = None
        self.active_addresses = None
        self.fields: dict[str, dict[str, tk.StringVar]] = {}
        self.views, self.frames = {}, {}
        self.tooltips = []
        self.status = tk.StringVar(value="未启动")
        toolbar = ttk.Frame(self.root, padding=10)
        toolbar.grid(row=0, column=0, sticky="ew")
        self.start_button = self.button(toolbar, "一键启动", self.start, "使用已保存配置启动 Node 和 Python；不会安装依赖或自动寻找 LAN 端口。")
        self.stop_button = self.button(toolbar, "停止全部", self.stop, "停止本窗口创建的服务进程。测试版使用进程终止，不等待游戏任务完成。")
        self.button(toolbar, "清空显示", self.clear_logs, "只清空日志和接口结果显示，不删除记忆，也不停止服务。")
        ttk.Label(toolbar, textvariable=self.status).pack(side="right")
        self.tabs = ttk.Notebook(self.root)
        self.tabs.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.admin = ttk.Frame(self.tabs, padding=8)
        self.config_tab = ttk.Frame(self.tabs, padding=8)
        self.persona_tab = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(self.admin, text="管理控制台")
        self.tabs.add(self.config_tab, text="环境配置")
        self.tabs.add(self.persona_tab, text="人格提示词")
        self.build_admin()
        self.build_configuration()
        self.build_persona()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.timer = self.root.after(100, self.tick)

    def tip(self, widget, text):
        self.tooltips.append(Tooltip(widget, text))

    def button(self, parent, text, callback, hint):
        button = ttk.Button(parent, text=text, command=callback)
        button.pack(side="left", padx=(0, 7), pady=2)
        self.tip(button, hint)
        return button

    def log(self, service, text):
        try:
            self.queue.put_nowait((service, self.redactor.text(text)))
        except queue.Full:
            self.overflow.set()

    def build_admin(self):
        self.admin.columnconfigure(0, weight=1)
        self.admin.rowconfigure(3, weight=1)
        addresses = ttk.Frame(self.admin)
        addresses.grid(row=0, column=0, sticky="ew")
        self.address_text = tk.StringVar()
        ttk.Label(addresses, textvariable=self.address_text).pack(side="left")
        self.button(addresses, "复制地址", self.copy_addresses, "复制 Node/Python 地址与常用 API。运行时使用本次启动保存的地址。")
        self.button(addresses, "API 文档", self.open_docs, "打开 Python FastAPI 的 /docs；服务需要已启动。")
        controls = ttk.Frame(self.admin)
        controls.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        owner = self.envs["Node"].values.get("OWNER_USERNAME", "")
        self.player = tk.StringVar(value=owner)
        ttk.Label(controls, text="玩家").pack(side="left")
        player = ttk.Entry(controls, textvariable=self.player, width=18)
        player.pack(side="left", padx=6)
        self.tip(player, "填写真实玩家游戏名，用于跟随目标、权限检查和该玩家的会话记忆；不要填写 Bot 昵称。")
        self.button(controls, "健康检查", self.health, "分别请求两端 /health；进程存在不代表 Bot 已进入游戏。不会调用模型。")
        self.button(controls, "世界快照", lambda: self.request("快照", lambda c: c.request("Node", "GET", "/api/world")), "读取 Node /api/world 的真实快照，包含 availability；不会调用模型。")
        self.button(controls, "停止动作", self.stop_action, "断开本窗口正在等待的任务请求，并直接调用 Node 停止接口；不关闭服务。其它来源的 Agent 任务仍需在原入口取消。")
        self.button(controls, "记忆概况", self.memory_stats, "查看当前玩家的会话、轮次和摘要等信息，不调用模型。")
        self.button(controls, "重置记忆", self.reset_memory, "删除当前玩家当前会话及摘要，无法撤销；不删除其它玩家、旧归档会话或容器登记记忆。需先结束任务。")
        command = ttk.Frame(self.admin)
        command.grid(row=2, column=0, sticky="ew", pady=8)
        command.columnconfigure(0, weight=1)
        self.command = tk.StringVar()
        entry = ttk.Entry(command, textvariable=self.command)
        entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        entry.bind("<Return>", lambda _: self.send_command())
        self.tip(entry, "例如：查询背包、制作一把木斧。这里通过 Python Agent 执行自然语言任务，可能调用云端模型；不是 PowerShell。结果在控制台显示，不冒充游戏内玩家聊天。")
        self.send_button = ttk.Button(command, text="发送指令", command=self.send_command)
        self.send_button.grid(row=0, column=1)
        steer = ttk.Button(command, text="运行中插话", command=lambda: self.send_command(steer=True))
        steer.grid(row=0, column=2, padx=7)
        self.tip(steer, "通过 /api/agent/steer 将内容交给已有任务；没有活动任务时 accepted=false，不会自动新建任务。接收物品时可输入“结束”。")
        panes = ttk.Panedwindow(self.admin, orient="vertical")
        panes.grid(row=3, column=0, sticky="nsew")
        for key, label in (("Node", "Node.js / Minecraft"), ("Python", "Python / Agent"), ("Console", "指令与接口结果")):
            frame = ttk.Labelframe(panes, text=label, padding=4)
            view = scrolledtext.ScrolledText(frame, wrap="word", height=8, state="disabled",
                                            font=("Consolas", 10), background="#171b22", foreground="#e5e9f0")
            view.pack(fill="both", expand=True)
            panes.add(frame, weight=1)
            self.views[key], self.frames[key] = view, (frame, label)
        ttk.Label(self.admin, text="管理控制台无需 Windows 提权。悬停按钮查看说明；配置保存后重启服务生效。", foreground="#666666").grid(row=4, column=0, sticky="w", pady=(5, 0))
        self.update_addresses()

    def build_configuration(self):
        actions = ttk.Frame(self.config_tab)
        actions.pack(fill="x")
        self.button(actions, "保存配置", self.save_configuration, "保存两端 .env，保留注释及其它变量；密钥仅写本地配置，不打印。服务运行中不会热加载。")
        self.button(actions, "重新加载", self.reload_configuration, "重新读取文件；放弃尚未保存的环境变量编辑。")
        self.button(actions, "对齐本机 API 地址", self.align_addresses, "根据两端监听地址填入 NODE_API_URL 和 AGENT_API_URL；尚需保存。0.0.0.0/:: 自动转成本机访问地址。")
        self.show_secrets = tk.BooleanVar(value=False)
        ttk.Checkbutton(actions, text="显示密钥", variable=self.show_secrets, command=self.toggle_secrets).pack(side="right")
        ttk.Label(self.config_tab, text="每次开放局域网后请核对游戏端口。悬停中文参数名或输入框可查看用途、单位和原始变量名。", foreground="#666666").pack(anchor="w", pady=6)
        book = ttk.Notebook(self.config_tab)
        book.pack(fill="both", expand=True)
        self.secret_entries = []
        for name, env in self.envs.items():
            outer = ttk.Frame(book)
            book.add(outer, text="Node / 游戏连接" if name == "Node" else "Python / Agent 与模型")
            canvas = tk.Canvas(outer, highlightthickness=0)
            scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
            canvas.configure(yscrollcommand=scrollbar.set)
            scrollbar.pack(side="right", fill="y")
            canvas.pack(side="left", fill="both", expand=True)
            inner = ttk.Frame(canvas, padding=8)
            window = canvas.create_window((0, 0), window=inner, anchor="nw")
            inner.bind("<Configure>", lambda _, c=canvas: c.configure(scrollregion=c.bbox("all")))
            canvas.bind("<Configure>", lambda event, c=canvas, w=window: c.itemconfigure(w, width=event.width))
            def scroll(event, c=canvas):
                c.yview_scroll(-int(event.delta / 120), "units")
                return "break"
            canvas.bind("<MouseWheel>", scroll)
            inner.bind("<MouseWheel>", scroll)
            inner.columnconfigure(1, weight=1)
            self.fields[name] = {}
            for row, (key, value) in enumerate(env.values.items()):
                variable = tk.StringVar(value=value)
                self.fields[name][key] = variable
                title, explanation = setting_description(key, env.hints.get(key, ""))
                label = ttk.Label(inner, text=title)
                label.grid(row=row, column=0, sticky="w", padx=(0, 15), pady=4)
                self.tip(label, explanation)
                entry = ttk.Entry(inner, textvariable=variable)
                if SECRET_NAME.search(key):
                    entry.configure(show="●")
                    self.secret_entries.append(entry)
                entry.grid(row=row, column=1, sticky="ew", pady=4)
                self.tip(entry, explanation)
                label.bind("<MouseWheel>", scroll)
                entry.bind("<MouseWheel>", scroll)
        # 人格变量已在模板中，供编辑器及启动器共用。

    def toggle_secrets(self):
        for entry in self.secret_entries:
            entry.configure(show="" if self.show_secrets.get() else "●")

    def values(self):
        return {name: {key: variable.get() for key, variable in fields.items()} for name, fields in self.fields.items()}

    def dirty(self):
        return any(values != self.envs[name].values for name, values in self.values().items())

    def save_configuration(self, notify=True):
        try:
            values = self.values()
            warnings = configuration_warnings(values["Node"], values["Python"])
            for name, env in self.envs.items():
                if values[name] != env.values or not env.path.exists():
                    env.save(values[name])
            self.redactor = Redactor(*(env.values for env in self.envs.values()))
            if not self.active_addresses and not self.http_jobs:
                self.client = None
            self.update_addresses()
            self.log("Console", "配置已保存。停止并重新启动后生效。\n" + "\n".join(warnings) + "\n")
            if notify:
                messagebox.showinfo("配置已保存", "请重启服务使配置生效。" + ("\n" + "\n".join(warnings) if warnings else ""), parent=self.root)
            return True
        except (OSError, ValueError):
            messagebox.showerror("无法保存", "请核对端口、API 地址和单行值；若文件被编辑器修改，请重新加载。两份配置分别保存，请核对已保存结果。", parent=self.root)
            return False

    def reload_configuration(self):
        if self.dirty() and not messagebox.askyesno("重新加载", "放弃尚未保存的环境配置？", parent=self.root):
            return
        try:
            for name, env in self.envs.items():
                env.reload()
            for child in self.config_tab.winfo_children():
                child.destroy()
            self.build_configuration()
            self.redactor = Redactor(*(env.values for env in self.envs.values()))
            if not self.active_addresses and not self.http_jobs:
                self.client = None
            self.update_addresses()
        except (OSError, ValueError):
            messagebox.showerror("读取失败", "无法读取配置，请检查文件权限和 UTF-8 编码。", parent=self.root)

    def align_addresses(self):
        try:
            values = self.values()
            urls = api_addresses(values["Node"], values["Python"])
            self.fields["Node"]["AGENT_API_URL"].set(urls["Python"])
            self.fields["Python"]["NODE_API_URL"].set(urls["Node"])
        except ValueError as error:
            messagebox.showerror("地址无效", str(error), parent=self.root)

    def build_persona(self):
        bar = ttk.Frame(self.persona_tab)
        bar.pack(fill="x")
        self.button(bar, "保存人格", self.save_persona, "将文本保存为 data/launcher-persona.txt 并设置 PERSONA_PROMPT_FILE；Python 重启后生效。不会编辑源码。")
        self.button(bar, "载入已保存人格", self.load_persona, "放弃当前人格编辑，重新读取已保存的文件。")
        self.button(bar, "填入默认人格", self.default_persona, "只填入项目默认文本，点击保存人格才写入本地文件。")
        ttk.Label(self.persona_tab, text="用于性格、语气和说话方式；不会改变工具权限及结果核验。最多 12000 字，保存后重启 Python。", foreground="#666666").pack(anchor="w", pady=8)
        self.persona = scrolledtext.ScrolledText(self.persona_tab, wrap="word", font=("Microsoft YaHei UI", 10), undo=True)
        self.persona.pack(fill="both", expand=True)
        self.load_persona()

    def default_persona(self):
        # 只解析常量，不导入/启动 Agent，不读取对话数据库。
        tree = ast.parse((self.project / "agent/app/persona.py").read_text(encoding="utf-8-sig"))
        value = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == "DEFAULT_PERSONA_PROMPT" for target in node.targets))
        self.persona.delete("1.0", "end")
        self.persona.insert("1.0", value)

    def load_persona(self):
        filename = self.envs["Python"].values.get("PERSONA_PROMPT_FILE", "")
        try:
            if filename:
                path = Path(filename)
                if not path.is_absolute():
                    path = self.project / "agent" / path
                with path.open(encoding="utf-8-sig") as stream:
                    text = stream.read(MAX_PERSONA_CHARS + 1)
                if len(text) > MAX_PERSONA_CHARS:
                    raise ValueError()
                self.persona.delete("1.0", "end")
                self.persona.insert("1.0", text)
            else:
                self.default_persona()
        except (OSError, UnicodeError, ValueError):
            self.default_persona()
            self.log("Console", "人格文件不可读取，编辑器已载入默认文本。\n")
        self.persona_saved = self.persona.get("1.0", "end-1c")

    def save_persona(self):
        text = self.persona.get("1.0", "end-1c")
        if not text.strip() or len(text) > MAX_PERSONA_CHARS or "\x00" in text:
            messagebox.showerror("人格无效", "请填写 1～12000 字的非空人格文本。", parent=self.root)
            return
        try:
            atomic_write(self.project / "data/launcher-persona.txt", text)
            self.fields["Python"]["PERSONA_PROMPT_FILE"].set("../data/launcher-persona.txt")
            if self.save_configuration():
                self.persona_saved = text
        except OSError:
            messagebox.showerror("保存失败", "无法写入本地人格文件，请检查目录权限。", parent=self.root)

    def get_addresses(self):
        return self.active_addresses or api_addresses(self.envs["Node"].values, self.envs["Python"].values)

    def update_addresses(self):
        try:
            urls = self.get_addresses()
            self.address_text.set(f"Node {urls['Node']}    Python {urls['Python']}    ")
        except ValueError:
            self.address_text.set("请在环境配置中填写有效的 HTTP 地址与端口。")

    def get_client(self):
        if self.client is None:
            self.client = AdminClient(self.get_addresses())
        return self.client

    def copy_addresses(self):
        try:
            urls = self.get_addresses()
            text = (f"Node: {urls['Node']}\nGET {urls['Node']}/health\nGET {urls['Node']}/api/world\n"
                    f"Python: {urls['Python']}\nGET {urls['Python']}/health\n{urls['Python']}/docs\n"
                    f"POST {urls['Python']}/api/agent/message")
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.log("Console", "API 地址已复制。\n")
        except ValueError as error:
            self.log("Console", str(error) + "\n")

    def open_docs(self):
        try:
            webbrowser.open(self.get_addresses()["Python"] + "/docs")
        except (ValueError, OSError):
            self.log("Console", "无法打开浏览器，请复制 API 地址手动访问 /docs。\n")

    def request(self, label, operation, *, command=False, priority=False):
        if self.closing or len(self.http_jobs) >= (4 if priority else 3):
            self.log("Console", "控制台正忙，请等待已有请求完成。\n")
            return False
        try:
            client = self.get_client()
        except ValueError as error:
            self.log("Console", str(error) + "\n")
            return False
        self.log("Console", f"[{label}] 正在请求…\n")
        self.http_jobs.append((self.network.submit(operation, client), label, command))
        return True

    def health(self):
        self.request("Node 健康", lambda c: c.request("Node", "GET", "/health"))
        self.request("Python 健康", lambda c: c.request("Python", "GET", "/health"))

    def selected_player(self):
        return AdminClient.player(self.player.get().strip())

    def send_command(self, steer=False):
        try:
            player, text = self.selected_player(), self.command.get()
            if not steer and self.command_pending:
                raise ValueError("已有指令处理中，可使用运行中插话或停止动作。")
            if not text.strip() or len(text) > 500 or any(ord(c) < 32 for c in text):
                raise ValueError("请输入 1～500 字的单行指令。")
            timeout = max(30, min(900, float(self.envs["Python"].values.get("TASK_TIMEOUT", "120")) + 30))
            ticket = self.get_client().message_ticket()
            if self.request("插话" if steer else "指令", lambda c: c.command(player, text, steer=steer, timeout=timeout, ticket=ticket), command=not steer):
                self.command.set("")
                if not steer:
                    self.command_pending = True
                    self.send_button.configure(state="disabled")
        except ValueError as error:
            self.log("Console", str(error) + "\n")

    def stop_action(self):
        try:
            player = self.selected_player()
            # 先断开长请求，不等待工作线程空闲。
            client = self.get_client()
            client.cancel_message()
            self.request("停止动作", lambda c: c.stop(player), priority=True)
        except ValueError as error:
            self.log("Console", str(error) + "\n")

    def memory_stats(self):
        try:
            player = self.selected_player()
            self.request("记忆概况", lambda c: c.memory(player))
        except ValueError as error:
            self.log("Console", str(error) + "\n")

    def reset_memory(self):
        try:
            player = self.selected_player()
            if self.command_pending:
                raise ValueError("请先结束正在执行的指令，再重置记忆。")
            if messagebox.askyesno("重置当前会话", f"删除 {player} 当前会话及摘要？\n无法撤销；保留其它玩家、归档会话及容器登记记忆。", parent=self.root):
                self.request("重置记忆", lambda c: c.memory(player, reset=True))
        except ValueError as error:
            self.log("Console", str(error) + "\n")

    def start(self):
        if self.process_jobs or self.closing:
            return
        if self.dirty():
            choice = messagebox.askyesnocancel("未保存配置", "保存配置后启动？\n选择“否”将使用之前已保存的配置。", parent=self.root)
            if choice is None or (choice and not self.save_configuration(notify=False)):
                return
        try:
            values = {name: dict(env.values) for name, env in self.envs.items()}
            port = values["Node"].get("MC_PORT", "")
            if not port.isdigit() or not 1 <= int(port) <= 65535:
                raise ValueError("请先在环境配置中保存本次 LAN 的 MC_PORT（1～65535）。")
            self.active_addresses = api_addresses(values["Node"], values["Python"])
            self.client = AdminClient(self.active_addresses)
            self.redactor = Redactor(*values.values())
            services = [replace(service, environment=values[service.name]) for service in service_commands(self.project)]
            for name in ("Node", "Python"):
                self.log(name, "\n========== 本次启动 ==========\n")
            self.process_jobs.append(self.lifecycle.submit(self.processes.start, services))
            self.update_addresses()
        except (RuntimeError, ValueError) as error:
            self.active_addresses = None
            messagebox.showerror("无法启动", str(error), parent=self.root)

    def stop(self):
        if self.client:
            self.client.cancel_message()
        if not self.process_jobs or not getattr(self, "stopping", False):
            self.stopping = True
            self.process_jobs.append(self.lifecycle.submit(self.processes.stop))

    def close(self):
        if self.closing:
            return
        if (self.dirty() or self.persona.get("1.0", "end-1c") != self.persona_saved) and not messagebox.askyesno("未保存设置", "存在未保存的配置或人格，放弃编辑并关闭？", parent=self.root):
            return
        self.closing = True
        self.stop()

    def clear_logs(self):
        for view in self.views.values():
            view.configure(state="normal")
            view.delete("1.0", "end")
            view.configure(state="disabled")

    def tick(self):
        batches = {name: [] for name in self.views}
        for _ in range(200):
            try:
                name, text = self.queue.get_nowait()
                batches[name].append(text)
            except queue.Empty:
                break
        if self.overflow.is_set():
            self.overflow.clear()
            batches["Console"].append("日志输出过快，已省略部分内容。\n")
        for name, texts in batches.items():
            if not texts:
                continue
            view = self.views[name]
            follow = view.yview()[1] >= .99
            view.configure(state="normal")
            view.insert("end", "".join(texts))
            size = view.count("1.0", "end-1c", "chars")[0]
            if size > 200000:
                view.delete("1.0", f"1.0+{size-200000}c")
            if follow:
                view.see("end")
            view.configure(state="disabled")
        for job in self.process_jobs[:]:
            if job.done():
                self.process_jobs.remove(job)
                if error := job.exception():
                    self.log("Console", f"[进程] {error}\n")
        for job, label, command in self.http_jobs[:]:
            if job.done():
                self.http_jobs.remove((job, label, command))
                try:
                    result = self.redactor.data(job.result())
                    self.log("Console", f"[{label}] " + json.dumps(result, ensure_ascii=False, indent=2)[:60000] + "\n")
                except Exception as error:
                    self.log("Console", f"[{label}] {error if isinstance(error, (RuntimeError, ValueError)) else '请求失败，请检查服务日志。'}\n")
                if command:
                    self.command_pending = False
        self.send_button.configure(state="disabled" if self.command_pending or self.closing or any(label == "停止动作" for _, label, _ in self.http_jobs) else "normal")
        states = self.processes.snapshot()
        active = any(code is None for code in states.values())
        for name in ("Node", "Python"):
            frame, label = self.frames[name]
            detail = "未启动" if name not in states else "运行中（进程）" if states[name] is None else f"已退出 {states[name]}"
            frame.configure(text=f"{label} — {detail}")
        self.start_button.configure(state="disabled" if active or self.process_jobs or self.closing else "normal")
        self.stop_button.configure(state="normal" if active and not self.closing else "disabled")
        self.status.set("正在关闭…" if self.closing else "正在启动/停止…" if self.process_jobs else "服务进程运行中" if active else "未运行")
        if not self.process_jobs:
            self.stopping = False
            if not active and self.active_addresses:
                self.active_addresses = None
                self.client = None
                self.update_addresses()
            if self.closing:
                if active:
                    self.closing = False
                    messagebox.showerror("停止失败", "仍有服务进程，请再次点击停止。", parent=self.root)
                elif not self.http_jobs:
                    self.lifecycle.shutdown(wait=False)
                    self.network.shutdown(wait=False, cancel_futures=True)
                    self.root.destroy()
                    return
        self.timer = self.root.after(100, self.tick)

    def run(self):
        try:
            self.root.mainloop()
        finally:
            if self.client:
                self.client.cancel_message()
            self.lifecycle.shutdown(wait=True)
            self.processes.stop()
            self.network.shutdown(wait=True, cancel_futures=True)
