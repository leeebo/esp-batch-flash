"""Tk client. Device and production state live exclusively in the child service."""

import json
import socket
import subprocess
import sys
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from . import delivery

INK = "#142d36"
MUTED = "#536f78"
ACCENT = "#007764"
BG = "#f1f5f5"
FONT = "Noto Sans CJK SC" if sys.platform == "linux" else "TkDefaultFont"
FAULTS = {
    "正常": "none",
    "回读失败": "verify",
    "超时": "timeout",
    "身份变化": "identity",
    "拓扑变化": "moved",
    "多重枚举": "ambiguous",
    "非空片": "occupied",
    "安全保护": "protected",
    "传感器": "sensor",
    "EV-MUX": "mux",
    "启动失败": "mikan",
    "应用重启": "restart",
    "静止画面": "static",
    "JPEG 回退": "jpeg",
    "资源损坏": "resource",
}


STAGES = {
    "reserved": "预留",
    "rom": "定位 ROM",
    "preflight": "身份核对",
    "write": "模拟写入",
    "check_resources": "固件锁定",
    "readback": "回读",
    "enumerate": "应用重枚举",
    "resources": "资源核验",
    "runtime": "运行自检",
    "uvc": "合成画面",
    "done": "完成",
}


class Client:
    def __init__(self, root, parallel, connect=False):
        self.connection = None
        self.closed = False
        if connect:
            self.connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.connection.settimeout(30)
            self.connection.connect(str(root / "control.sock"))
            self.reader = self.writer = self.connection.makefile("rwb")
            return
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "esp_batch_flash.station",
                "--root",
                str(root),
                "--parallel",
                str(parallel),
                "serve",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

        self.reader, self.writer = self.process.stdout, self.process.stdin

    def call(self, op, **args):
        self.writer.write(delivery.encode(dict(v=1, op=op, **args)))
        self.writer.flush()
        line = self.reader.readline()
        if not line:
            raise RuntimeError("服务已停止，请检查工作目录是否被占用。")
        result = json.loads(line)
        if not result["ok"]:
            raise ValueError(result["error"])
        return result["data"]

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.writer.close()
        if self.connection:
            self.connection.close()
        else:
            self.process.wait()
            self.reader.close()


def label(parent, text="", size=10, color=INK, bold=False, **kwargs):
    return tk.Label(
        parent,
        text=text,
        bg=parent["bg"],
        fg=color,
        font=(FONT, size, "bold" if bold else "normal"),
        **kwargs,
    )


def button(parent, title, action, primary=False):
    return tk.Button(
        parent,
        text=title,
        command=action,
        relief="flat",
        bd=0,
        padx=13,
        pady=6,
        font=(FONT, 10, "bold"),
        fg="white" if primary else INK,
        bg=ACCENT if primary else "#e3eded",
        cursor="hand2",
    )


def bar(parent):
    row = tk.Frame(parent, bg=parent["bg"])
    row.pack(fill="x", pady=8)
    return row


def field(parent, title, initial="", width=12):
    label(parent, title, color=MUTED).pack(side="left", padx=(0, 6))
    entry = ttk.Entry(parent, width=width)
    entry.insert(0, initial)
    entry.pack(side="left", padx=(0, 14), ipady=4)
    return entry


def table(parent, columns):
    tree = ttk.Treeview(
        parent, columns=list(columns), show="headings", selectmode="browse"
    )
    for key, title in columns.items():
        tree.heading(key, text=title)
        tree.column(key, width=80, anchor="w")
    scroll = ttk.Scrollbar(parent, command=tree.yview)
    tree["yscrollcommand"] = scroll.set
    scroll.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    return tree


def populate(tree, rows):
    selected = tree.selection()
    tree.delete(*tree.get_children())
    for i, row in enumerate(rows):
        tree.insert(
            "",
            "end",
            iid=str(i),
            values=[
                row.get(k) if row.get(k) is not None else "—" for k in tree["columns"]
            ],
        )
    if selected and tree.exists(selected[0]):
        tree.selection_set(selected[0])


def selected(tree, rows):
    if not tree.selection():
        raise ValueError("请先选择一行")
    return rows[int(tree.selection()[0])]


class Desktop:
    def __init__(self, root, client):
        self.root = root
        self.client = client
        self.call = client.call
        root.title("ESP Batch Flash  ·  离线工位")
        root.geometry("1152x764")
        root.minsize(1010, 680)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.report_callback_exception = lambda typ, error, tb: messagebox.showerror(
            "操作未完成", str(error)
        )
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", font=(FONT, 10))
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure(
            "TNotebook.Tab", padding=(18, 9), background=BG, foreground=MUTED
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", INK)],
            foreground=[("selected", "white")],
        )
        style.configure(
            "Treeview", rowheight=32, fieldbackground="white", borderwidth=0
        )
        head = tk.Frame(root, bg=INK, padx=26, pady=15)
        head.pack(fill="x")
        label(head, "ESP  /  Batch Flash", 16, "white", True).pack(side="left")
        label(head, "   离线仿真   •   无硬件连接", 10, "#8de6c9").pack(
            side="left", padx=14
        )
        self.access = button(head, "管理员登录", self.login)
        self.access.pack(side="right")
        self.status = label(root, color=MUTED, anchor="w")
        self.status.pack(side="bottom", fill="x", padx=28, pady=9)
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=24, pady=(18, 0))
        self.panels = []
        for name in ("工位看板", "生产包与批次", "流水与异常", "事件追溯"):
            panel = tk.Frame(self.tabs, bg=BG, pady=6)
            self.tabs.add(panel, text=name)
            self.panels.append(panel)
        self.dashboard(self.panels[0])
        self.library(self.panels[1])
        self.archive(self.panels[2], self.panels[3])
        self.tabs.bind(
            "<<NotebookTabChanged>>",
            lambda e: self.history() if self.tabs.index("current") >= 2 else None,
        )
        self.data = {}
        self.refresh()

    def dashboard(self, parent):
        row = bar(parent)
        label(row, "批次", color=MUTED).pack(side="left", padx=(0, 6))
        self.lot = ttk.Combobox(row, state="readonly", width=16)
        self.lot.pack(side="left", ipady=3, padx=(0, 16))
        self.operator = field(row, "操作员", "operator")
        self.arm = button(row, "开始接入", self.toggle, True)
        self.arm.pack(side="left")
        button(row, "全部拔出", lambda: self.all_slots(False)).pack(side="right")
        button(row, "填满空位", lambda: self.all_slots(True)).pack(side="right", padx=8)
        self.counts = {}
        row = bar(parent)
        for key, title in [
            ("passed", "合格 / 目标"),
            ("attempts", "启动 / 上限"),
            ("active", "执行中"),
            ("failed", "失败次数"),
            ("shippable", "可交付"),
            ("unresolved", "待核查"),
            ("rework", "返修"),
            ("scrap", "报废"),
        ]:
            cell = tk.Frame(row, bg="white", pady=7)
            cell.pack(side="left", fill="both", expand=True, padx=(0, 4))
            label(cell, title, 9, MUTED).pack()
            self.counts[key] = label(
                cell, "—", 16, ACCENT if key == "passed" else INK, True
            )
            self.counts[key].pack()
        row = bar(parent)
        self.mac = field(row, "模拟 MAC", "", 16)
        self.sn = field(row, "扫码 SN", "", 14)
        label(row, "故障注入", color=MUTED).pack(side="left", padx=(0, 5))
        self.fault = ttk.Combobox(row, state="readonly", values=list(FAULTS), width=11)
        self.fault.current(0)
        self.fault.pack(side="left", ipady=3)
        label(row, "留空自动生成身份 · 点击空位插入", 9, MUTED).pack(side="right")
        grid = tk.Frame(parent, bg=BG)
        grid.pack(fill="both", expand=True)
        self.cards = {}
        self.observations = {}
        for i in range(8):
            key = f"S{i + 1}"
            grid.grid_columnconfigure(i % 4, weight=1, uniform="slot")
            grid.grid_rowconfigure(i // 4, weight=1, uniform="row")
            frame = tk.Frame(grid, bg="white", padx=15, pady=10)
            frame.grid(row=i // 4, column=i % 4, sticky="nsew", padx=(0, 8), pady=5)
            top = tk.Frame(frame, bg="white")
            top.pack(fill="x")
            label(top, key, 15, INK, True).pack(side="left")
            code = label(top, "空闲", 10, MUTED, True)
            code.pack(side="right")
            middle = tk.Frame(frame, bg="white")
            middle.pack(fill="both", expand=True)
            desc = label(middle, "", 9, MUTED, anchor="w", justify="left")
            desc.pack(side="left", fill="both", expand=True)
            image = label(middle)
            image.pack(side="right")
            step = label(frame, "", 9, ACCENT, anchor="w")
            step.pack(fill="x")
            meter = ttk.Progressbar(frame, maximum=100, length=150)
            meter.pack(fill="x", pady=(2, 6))
            self.observations[key] = (meter, step, image)
            action = button(frame, "插入", lambda k=key: self.slot(k))
            action.pack(side="left")
            retry = button(frame, "重试", lambda k=key: self.retry(k), True)
            retry.pack(side="right")
            self.cards[key] = (code, desc, action, retry)

    def library(self, parent):
        row = bar(parent)
        for title, fn in [
            ("工程组包", self.wizard),
            ("预览与导入", self.import_file),
            ("版本差异", self.compare),
            ("旧包试运行", self.legacy_check),
            ("原样导出", self.save),
            ("单台试产", self.pilot),
            ("审批候选", lambda: self.change("approve")),
            ("选择 / 回退", lambda: self.change("select")),
        ]:
            button(row, title, fn).pack(side="left", padx=(0, 8))
        row = bar(parent)
        self.batch = field(row, "新批次", "", 15)
        self.goal = field(row, "目标", "8", 5)
        self.cap = field(row, "上限", "16", 5)
        button(row, "用所选版本建批", self.create, True).pack(side="left")
        button(row, "结束当前批次", self.end).pack(side="right")
        self.packages = table(
            parent,
            {
                "board": "板型",
                "project": "工程",
                "version": "版本",
                "approved": "已审批",
                "current": "当前",
                "target": "目标 SHA-256",
                "digest": "交付 SHA-256",
            },
        )
        self.packages.bind("<Double-1>", lambda e: self.compare())

    def archive(self, history, events):
        row = bar(history)
        self.search = field(row, "检索", "", 13)
        button(row, "查询全部批次", self.history).pack(side="left")
        for title, action in [
            ("登记备注", lambda: self.resolve(None)),
            ("返修", lambda: self.resolve("REWORK")),
            ("报废", lambda: self.resolve("SCRAP")),
            ("隔离", lambda: self.resolve("HOLD")),
            ("解除", lambda: self.resolve("RELEASED")),
            ("Excel", self.report),
            ("CSV", lambda: self.report("csv")),
        ]:
            button(row, title, action).pack(side="left", padx=(6, 0))
        self.runs = table(
            history,
            {
                "id": "流水",
                "lot": "批次",
                "slot": "工位",
                "mac": "MAC",
                "sn": "SN",
                "code": "结果",
                "state": "处置",
                "retry_of": "原流水",
                "operator": "操作员",
            },
        )
        self.runs.bind(
            "<Double-1>",
            lambda e: self.detail(selected(self.runs, self.records["runs"])),
        )
        button(bar(events), "刷新记录", self.history).pack(side="left")
        self.events = table(
            events,
            {
                "id": "序号",
                "time": "UTC",
                "lot": "批次",
                "slot": "工位",
                "mac": "MAC",
                "code": "事件",
                "run": "流水",
                "detail": "详情",
            },
        )
        self.events.bind(
            "<Double-1>",
            lambda e: self.detail(selected(self.events, self.records["events"])),
        )

    def detail(self, row):
        dialog = tk.Toplevel(self.root)
        dialog.title("详细记录")
        text = ScrolledText(
            dialog, width=82, height=26, font=(FONT, 10), wrap="word", padx=14, pady=12
        )
        text.pack(fill="both", expand=True)
        text.insert("end", json.dumps(row, indent=2, ensure_ascii=False))
        text.configure(state="disabled")

    def history(self):
        self.records = self.call("history", query=self.search.get())
        for name in ("runs", "events"):
            populate(getattr(self, name), self.records[name])

    def refresh(self):
        state = self.call("state")
        order = state["lot"] or {}
        open_lots = [r["lot"] for r in state["lots"] if not r["closed"]]
        self.lot["values"] = open_lots
        if self.lot.get() not in open_lots:
            self.lot.set(next(iter(open_lots), ""))
        self.lot["state"] = "disabled" if state["armed"] else "readonly"
        self.access["text"] = "退出管理" if state["admin"] else "管理员登录"
        self.arm["text"] = "暂停接入" if state["armed"] else "开始接入"
        for k, widget in self.counts.items():
            total = order.get({"passed": "goal", "attempts": "cap"}.get(k))
            widget["text"] = str(state["stats"].get(k, 0)) + (
                f" / {total}" if total else ""
            )
        for key, (code, desc, action, retry) in self.cards.items():
            item = state["slots"][key] or {}
            status = item.get("code", "空闲")
            code.configure(
                text=status,
                fg=ACCENT
                if status == "PASS"
                else MUTED
                if status in ("空闲", "QUEUED", "RUNNING")
                else "#ad461c",
            )
            desc["text"] = (
                f"{item['mac']}\nSN  {item['sn'] or '—'}" if item else "等待模拟设备"
            )
            meter, step, image = self.observations[key]
            percent = item.get("percent", 0)
            meter["value"] = percent
            step["text"] = f"{STAGES.get(item.get('stage'), '等待')}   {percent}%"
            png = item.get("preview")
            if png != getattr(image, "data", None):
                image.data = png
                image.thumbnail = tk.PhotoImage(data=png, format="png") if png else None
                image.configure(image=image.thumbnail or "")
            action["text"] = "拔出" if item else "插入"
            retry["state"] = (
                "normal"
                if item and status not in ("PASS", "RUNNING", "QUEUED")
                else "disabled"
            )
        if self.data.get("packages") != state["packages"]:
            populate(self.packages, state["packages"])
        self.data = state
        self.status["text"] = (
            f"已锁定    {order['lot']}    /    {order['board']}    /    v{order['version']}    /    {order['target'][:20]}    •    {state['operator']}"
            if order
            else "选择批次并开始接入。默认 DEMO 使用合成数据。"
        )
        self.timer = self.root.after(350, self.refresh)

    def update(self):
        self.root.after_cancel(self.timer)
        self.refresh()

    def login(self):
        if self.data["admin"]:
            self.call("logout")
        else:
            key = simpledialog.askstring("管理员", "输入服务端管理密钥", show="*")
            if key:
                self.call("login", key=key)
        self.update()

    def toggle(self):
        if self.data["armed"]:
            self.call("pause")
        else:
            self.call("arm", lot=self.lot.get(), operator=self.operator.get())
        self.update()

    def slot(self, key, bulk=False):
        if self.data["slots"][key]:
            self.call("remove", slot=key)
        else:
            if not self.data["armed"]:
                raise ValueError("请先开始接入")
            self.call(
                "insert",
                slot=key,
                mac=(not bulk and self.mac.get()) or "02" + uuid.uuid4().hex[:10],
                sn="" if bulk else self.sn.get(),
                board=self.data["lot"]["board"],
                fault=FAULTS[self.fault.get()],
            )
        if not bulk:
            self.update()

    def all_slots(self, fill):
        for key, value in self.data["slots"].items():
            if bool(value) != fill:
                self.slot(key, True)
        self.update()

    def retry(self, key):
        item = self.data["slots"][key]
        history = self.call("history", query=item["mac"])
        run = next((r for r in history["runs"] if r["mac"] == item["mac"]), None)
        if not run:
            raise ValueError("该身份没有重试记录")
        self.call("retry", slot=key, mac=item["mac"], run=run["id"])
        self.update()

    def package(self):
        return selected(self.packages, self.data["packages"])

    def change(self, op):
        row = self.package()
        if messagebox.askokcancel("确认版本", f"{row['version']}\n{row['target']}"):
            self.call(op, target=row["target"])
            self.update()

    def create(self):
        self.call(
            "create",
            lot=self.batch.get(),
            target=self.package()["target"],
            goal=int(self.goal.get()),
            cap=int(self.cap.get()),
        )
        self.update()
        self.lot.set(self.batch.get())
        self.tabs.select(0)

    def end(self):
        lot = self.data["lot"]
        if lot and messagebox.askokcancel("结束批次", lot["lot"]):
            self.detail(self.call("close_lot", lot=lot["lot"]))
            self.update()

    def pilot(self):
        mac = simpledialog.askstring(
            "单台试产", "输入 12 位模拟 MAC 和上方新批次名匹配"
        )
        if mac:
            self.call(
                "pilot", lot=self.batch.get(), target=self.package()["target"], mac=mac
            )
            self.update()
            self.lot.set(self.batch.get())
            self.mac.delete(0, "end")
            self.mac.insert(0, mac)
            self.tabs.select(0)

    def report(self, format="report"):
        lot = selected(self.runs, self.records["runs"])["lot"]
        messagebox.showinfo(
            "导出完成", self.call(format, lot=lot, query=self.search.get())
        )

    def resolve(self, state):
        row = selected(self.runs, self.records["runs"])
        note = simpledialog.askstring("异常登记", "请记录原因与处置措施")
        if note:
            if state == "HOLD":
                self.call("hold", run=row["id"], note=note)
            elif state:
                self.call("resolve", run=row["id"], state=state, note=note)
            else:
                self.call("flag", run=row["id"], note=note)
            self.history()

    def save(self):
        path = filedialog.asksaveasfilename(defaultextension=".zip")
        if path:
            self.call("export_package", target=self.package()["target"], path=path)

    def compare(self):
        info = self.call("compare", target=self.package()["target"])
        self.review_dialog(info)

    def legacy_check(self):
        row = self.package()
        expected = simpledialog.askstring(
            "旧包离线试运行", "从独立发布记录输入完整交付 SHA-256"
        )
        if not expected:
            return
        if messagebox.askokcancel(
            "仅内存回读，禁止工位执行",
            f"核对板型 {row['board']} 和目标摘要\n{row['target']}",
        ):
            result = self.call(
                "legacy_check",
                target=row["target"],
                digest=expected,
                board=row["board"],
            )
            self.detail(result)

    def review_dialog(self, info, confirm=False):
        diff = info["diff"]
        dialog = tk.Toplevel(self.root, bg=BG, padx=16, pady=16)
        dialog.title("版本核对")
        status = (
            "旧包 · 仅归档"
            if info["legacy"]
            else ("允许仿真审批" if info["supported"] else "缺少适配能力 · 仅归档")
        )
        label(
            dialog, info["manifest"]["board"] + "    /    " + status, 14, INK, True
        ).pack(anchor="w")
        body = ScrolledText(
            dialog,
            width=88,
            height=23,
            wrap="word",
            font=(FONT, 10),
            relief="flat",
            padx=12,
            pady=8,
        )
        body.pack(fill="both", expand=True, pady=10)
        body.tag_configure("title", foreground=ACCENT, font=(FONT, 11, "bold"))

        def section(name, content):
            body.insert("end", name + "\n", "title")
            body.insert("end", content + "\n\n")

        def fmt(value):
            return json.dumps(value, ensure_ascii=False) if value is not None else "—"

        for key, title in (("candidate", "候选版本"), ("current", "当前版本")):
            item = diff[key]
            section(
                title,
                (
                    "交付版本  "
                    + str(item["version"])
                    + "    固件  "
                    + fmt(item["firmware"])
                    + "\n交付  "
                    + item["digest"]
                    + "\n目标  "
                    + item["target"]
                    + "\n基础  "
                    + str(item["base"] or "—")
                    + "\n流程  "
                    + item["mode"]
                    + "  /  "
                    + item["adapter"]
                    + "  /  API "
                    + str(item["api"])
                    + "\nCES  "
                    + fmt(item["ces"])
                )
                if item
                else "未选择当前版本",
            )
        for key, title in (("images", "镜像"), ("resources", "资源")):
            section(
                title + "差异 · " + str(len(diff[key])),
                "\n".join(
                    f"{pair['name']}\n原  {fmt(pair['before'])}\n新  {fmt(pair['after'])}"
                    for pair in diff[key]
                )
                or "无变化",
            )
        section(
            "测试配置 · " + ("已变化" if diff["tests_changed"] else "无变化"),
            "原  "
            + fmt(diff["current"].get("tests"))
            + "\n新  "
            + fmt(diff["candidate"]["tests"]),
        )
        section("变更说明", info["notes"])
        body.configure(state="disabled")
        accepted = tk.BooleanVar(value=False)

        def accept():
            accepted.set(True)
            dialog.destroy()

        if confirm:
            button(dialog, "已核对独立发布记录，导入候选", accept, True).pack(
                side="right"
            )
        button(dialog, "关闭", dialog.destroy).pack(side="left")
        dialog.grab_set()
        self.root.wait_window(dialog)
        return accepted.get()

    def import_file(self):
        path = filedialog.askopenfilename(filetypes=[("ZIP", "*.zip")])
        if path:
            info = self.call("preview", path=path)
            if self.review_dialog(info, True):
                self.call("import", path=path, digest=info["digest"])
                self.update()

    def wizard(self):
        if not self.data["admin"]:
            raise ValueError("需要管理员权限")
        dialog = tk.Toplevel(self.root)
        dialog.title("工程组包 · 离线仿真")
        fields = {}
        for key, title, value in [
            ("board", "板型", "DEMO"),
            ("project", "工程", "offline"),
            ("chip", "芯片", "esp32c3"),
            ("capacity", "Flash 字节", "4194304"),
            ("version", "交付版本", "1.0.0"),
            ("firmware", "固件版本", "1.0.0"),
            ("source", "源码提交", ""),
            ("notes", "变更说明", ""),
        ]:
            fields[key] = field(bar(dialog), title, value, 46)
        ces = tk.BooleanVar()
        tk.Checkbutton(dialog, text="启用 CES 合成验收", variable=ces).pack()

        mode = ttk.Combobox(
            dialog, state="readonly", values=("new", "app", "resources", "repair")
        )
        mode.current(0)
        mode.pack(pady=5)
        for key, title in (
            ("baseTarget", "基础目标 SHA-256"),
            ("resources", "资源映射 JSON"),
            ("checks", "测试配置 JSON"),
        ):
            fields[key] = field(bar(dialog), title, "", 44)

        def choose(key):
            path = filedialog.askopenfilename(title=key, filetypes=[("JSON", "*.json")])
            if path:
                fields[key].delete(0, "end")
                fields[key].insert(0, path)

        def build(kind):
            cfg = {k: w.get() for k, w in fields.items()}
            cfg["capacity"] = int(cfg["capacity"])
            from .build import assemble

            cfg["mode"] = mode.get()
            cfg["ces"] = ces.get()
            previous = None
            if cfg["mode"] != "new":
                base = filedialog.askopenfilename(title="选择已核对的基础 ZIP")
                if not base:
                    return
                previous = delivery.read(base)
            else:
                cfg.pop("baseTarget")
            mapping = cfg.pop("resources")
            paths = {}
            if mapping:
                file = Path(mapping)
                for name, relative in json.loads(
                    file.read_text(encoding="utf-8"), object_pairs_hook=delivery.unique
                ).items():
                    from .build import local

                    local(file.parent, relative)
                    paths[name] = file.parent / relative
            if not cfg["checks"]:
                cfg.pop("checks")
            if cfg["mode"] == "resources":
                cfg.pop("firmware")
                cfg.pop("source")
                if kind != "update":
                    raise ValueError("请选择应用或资源更新")
            elif cfg["mode"] == "app":
                if kind != "update":
                    raise ValueError("请选择应用或资源更新")
                cfg["app"] = filedialog.askopenfilename(title="选择 app.bin")
                if not cfg["app"]:
                    return
            elif kind == "idf":
                cfg["build"] = filedialog.askdirectory(
                    title="选择包含 flasher_args.json 的构建目录"
                )
                if not cfg["build"]:
                    return
            elif kind == "update":
                raise ValueError("请先选择 app 或 resources 模式")
            else:
                cfg["images"] = {}
                for role, offset in (
                    [("merged", 0)]
                    if kind == "merged"
                    else [("bootloader", 0), ("partition-table", 32768), ("app", 65536)]
                ):
                    path = filedialog.askopenfilename(title=role)
                    if not path:
                        return
                    if role == "bootloader":
                        offset = simpledialog.askinteger(
                            "起始地址", "bootloader 偏移（十进制）", initialvalue=0
                        )
                    cfg["images"][role] = (offset, path)
            raw = assemble(cfg, Path.cwd(), previous, selected_files=paths)
            path = filedialog.asksaveasfilename(defaultextension=".zip")
            if path:
                with open(path, "xb") as stream:
                    stream.write(raw)
                messagebox.showinfo("交付 SHA-256", delivery.digest(raw))
                dialog.destroy()

        tools = bar(dialog)
        button(tools, "资源映射", lambda: choose("resources")).pack(side="left")
        button(tools, "测试配置", lambda: choose("checks")).pack(side="left")

        button(dialog, "单个合并镜像", lambda: build("merged")).pack(side="left")
        button(dialog, "选择三段镜像", lambda: build("three"), True).pack(side="right")

        button(dialog, "IDF 构建目录", lambda: build("idf")).pack(side="left")
        button(dialog, "应用或资源更新", lambda: build("update")).pack(side="left")

    def close(self):
        self.root.after_cancel(self.timer)
        self.client.close()
        self.root.destroy()


def launch(root, parallel, connect=False):
    window = tk.Tk()
    client = Client(root, parallel, connect)
    try:
        Desktop(window, client)
        window.mainloop()
    finally:
        client.close()
