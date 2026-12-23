"""Tk client. Device and production state live exclusively in the child service."""

import json
import os
import socket
import subprocess
import sys
import time
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from .. import __version__
from . import credentials, delivery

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


LIVE_STAGES = {
    "FLASH_FAILED": "写入或校验失败，检查日志",
    "CURRENT_TABLE": "分区表不匹配",
    "HARDWARE_ERROR": "设备或工具异常",
    "WRONG_FIRMWARE": "复位后版本不匹配",
    "APP_TIMEOUT": "应用重启超时",
    "ROM_TIMEOUT": "下载口未出现",
    "UNMOUNT_FAILED": "卸载失败，检查磁盘占用",
    "IDENTITY": "核对设备",
    "RESOURCES": "核对资源",
    "UNMOUNT": "卸载磁盘",
    "DOWNLOAD": "进入下载模式",
    "ROM": "连接 ROM",
    "PREFLIGHT": "烧录前检查",
    "WRITE": "写入三段",
    "READBACK": "逐段回读",
    "PROTECTED_OK": "保护区一致",
    "RESET": "复位",
    "APP": "等待应用",
    "UVC": "抓图解码",
    "EV_MUX": "确认固件",
    "PASS": "通过",
    "CAMERA_OK": "抓图通过",
    "RESOURCE_MISMATCH": "资源不匹配",
    "MOUNT_FLASH_ONLY": "请仅挂载板载 Flash",
    "NO_VIDEO": "未找到相机",
    "STATIC_VIDEO": "画面无变化",
    "PORT_BUSY": "设备被占用",
    "GROUP_STOPPED": "同批预检或校验未通过",
}
ERRORS = {
    "PENDING_ISSUES": "请先处理本批次待处置和返修设备",
    "HARD_LIMIT": "已超过批次启动上限",
    "GOAL_REACHED": "所选设备数量超出本批次剩余目标",
    "SLOT_COUNT": "设备数量超过并行工位数",
    "AMBIGUOUS": "设备身份或端口不唯一",
    "INVALID_NAME": "批次名和操作员请使用英文、数字、点、下划线或短横线",
    "UNKNOWN_LOT": "未找到该批次，请先启动实机任务",
    "FORBIDDEN": "管理员口令错误或未登录",
    "QUARANTINE": "设备待处置，请查看流水与异常",
    "NEED_USJ": "请同时连接 P4X-EYE 的应用口和 USJ 下载口",
    "DEVICE_CHANGED": "设备已变化或身份不唯一，请重新识别",
    "WRONG_BOARD": "所选板型和生产包不一致",
    "LOT_LOCKED": "批次已锁定，请检查生产包、目标与上限",
    "LOT_PREFIX": "实机批次名必须以 HW- 开头",
    "BAD_LIMIT": "请检查目标、上限与设备数量",
    "ALREADY_PASSED": "所选设备已在本批次通过",
    "BUSY": "请等待任务完成或暂停仿真",
    "MISSING_TOOLS": "实机工具不完整，请检查硬件配置",
    "PLAN_EXPIRED": "确认已超时，请重新核对设备",
    "RETRY_REQUIRED": "请在原批次内返修",
}


class Client:
    def __init__(self, root, parallel, connect=False):
        self.workspace = Path(root)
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
            raise ValueError(ERRORS.get(result["error"], result["error"]))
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
        root.title(f"ESP Batch Flash {__version__}  ·  批量烧录工位")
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
        self.mode = label(head, "", 10, "#8de6c9")
        self.mode.pack(side="left", padx=14)
        self.access = button(head, "管理员登录", self.login)
        self.access.pack(side="right")
        self.status = label(root, color=MUTED, anchor="w")
        self.status.pack(side="bottom", fill="x", padx=28, pady=9)
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=24, pady=(18, 0))
        self.panels = []
        for name in ("仿真看板", "生产包与批次", "流水与异常", "事件追溯", "实机烧录"):
            panel = tk.Frame(self.tabs, bg=BG, pady=6)
            self.tabs.add(panel, text=name)
            self.panels.append(panel)
        self.dashboard(self.panels[0])
        self.library(self.panels[1])
        self.archive(self.panels[2], self.panels[3])
        self.hardware_panel(self.panels[4])
        if (client.workspace / "hardware.json").exists():
            self.tabs.select(4)
        self.tabs.bind(
            "<<NotebookTabChanged>>",
            lambda e: self.history() if self.tabs.index("current") in (2, 3) else None,
        )
        self.data = {}
        self.refresh()

    def hardware_panel(self, parent):
        self.found = []
        self.products = {}
        self.next_scan = 0
        self.scanning = False
        self.latest = {}
        self.scan_text = label(
            parent, "请先登录管理员，再开启 USB 识别。", 11, INK, True, anchor="w"
        )
        self.scan_text.pack(fill="x", pady=(4, 6))
        top = bar(parent)
        label(top, "生产包", color=MUTED).pack(side="left")
        self.product = ttk.Combobox(top, state="readonly", width=44)
        self.product.pack(side="left", ipady=4, padx=8)
        self.product.bind("<<ComboboxSelected>>", lambda e: self.new_order())
        self.scan_button = button(top, "开启 USB 识别", self.toggle_scan, True)
        self.scan_button.pack(side="left")
        self.capture_button = button(top, "单台抓图", self.grab)
        self.capture_button.pack(side="left", padx=8)
        self.program_button = button(top, "核对并烧录…", self.flash, True)
        self.program_button.pack(side="right")
        entry = bar(parent)
        label(entry, "实机批次", color=MUTED).pack(side="left")
        self.order = ttk.Combobox(entry, width=21)
        self.order.pack(side="left", ipady=4, padx=6)
        self.order.bind("<<ComboboxSelected>>", self.pick_order)
        self.new_button = button(entry, "新批次", self.new_order)
        self.new_button.pack(side="left", padx=(0, 12))
        self.live_operator = field(entry, "操作员", "operator", 10)
        self.live_goal = field(entry, "目标", "8", 4)
        self.live_cap = field(entry, "上限", "16", 4)
        self.close_button = button(entry, "结批", self.close_live)
        self.close_button.pack(side="right")
        button(entry, "Excel", self.live_report).pack(side="right", padx=6)
        label(
            parent,
            "点击选择设备，Ctrl 可多选。P4X-EYE 同时接应用口和 USJ，EQ5M 只接应用口。请先关闭占用串口和相机的程序。",
            color=MUTED,
            anchor="w",
        ).pack(fill="x", pady=(8, 5))
        box = tk.Frame(parent, bg=BG)
        box.pack(fill="x")
        self.usb = table(
            box,
            {
                "name": "板型",
                "mac": "MAC",
                "port": "应用端口",
                "link": "下载接口",
                "topology": "USB 路径",
                "video": "相机",
                "hint": "状态",
            },
        )
        self.usb.configure(selectmode="extended", height=3)
        self.usb.column("mac", width=128)
        self.usb.column("hint", width=140)
        self.usb.bind("<<TreeviewSelect>>", lambda e: self.show_frame())
        bottom = tk.Frame(parent, bg=BG)
        bottom.pack(fill="both", expand=True, pady=(12, 0))
        screen = tk.Frame(bottom, width=320, height=240, bg=INK)
        screen.pack(side="right", fill="y", padx=(14, 0))
        screen.pack_propagate(False)
        self.frame = tk.Label(
            screen, bg=INK, fg="white", text="实机画面  /  等待抓图", font=(FONT, 11)
        )
        self.frame.pack(fill="both", expand=True)
        left = tk.Frame(bottom, bg=BG)
        left.pack(fill="both", expand=True)
        self.work = table(
            left,
            {
                "port": "设备",
                "stage": "当前步骤 / 结果",
                "percent": "进度",
                "frames": "解码 / 变化",
            },
        )
        self.work.configure(height=5)
        self.work.column("stage", width=210)
        self.work.bind("<<TreeviewSelect>>", lambda e: self.show_frame(True))
        self.new_order()

    def new_order(self):
        self.order.set("HW-" + time.strftime("%y%m%d-%H%M%S"))
        for widget, value in ((self.live_goal, "8"), (self.live_cap, "16")):
            widget.delete(0, "end")
            widget.insert(0, value)

    def pick_order(self, event=None):
        for lot in self.data.get("live_lots", []):
            if lot["lot"] == self.order.get():
                for name, item in self.products.items():
                    if item["target"] == lot["target"]:
                        self.product.set(name)
                for widget, key in ((self.live_goal, "goal"), (self.live_cap, "cap")):
                    widget.delete(0, "end")
                    widget.insert(0, str(lot[key]))

    def close_live(self):
        lot = self.order.get()
        if lot not in self.order["values"]:
            raise ValueError("请先选择已有的实机批次")
        if messagebox.askokcancel("结束实机批次", lot):
            self.detail(self.call("close_lot", lot=lot))
            self.new_order()
            self.update()

    def live_report(self):
        messagebox.showinfo("已导出", self.call("report", lot=self.order.get()))

    def toggle_scan(self):
        if self.scanning:
            self.call("clear_preview")
        self.scanning = not self.scanning
        self.next_scan = 0
        self.update()

    def selection(self):
        rows = [self.found[int(i)] for i in self.usb.selection()]
        if not rows or not self.scanning:
            raise ValueError("请开启 USB 识别并选择设备")
        return rows

    def grab(self):
        rows = self.selection()
        if len(rows) != 1:
            raise ValueError("请只选一台设备抓图")
        self.call("camera", rows=rows)
        self.update()

    def flash(self):
        item = self.products.get(self.product.get())
        if not item:
            raise ValueError("请先选择受信任的实机生产包")
        plan = self.call(
            "live_plan",
            rows=self.selection(),
            target=item["target"],
            lot=self.order.get().strip(),
            operator=self.live_operator.get().strip(),
            goal=int(self.live_goal.get()),
            cap=int(self.live_cap.get()),
        )
        lines = [
            f"{r['mac']}    {r['port']} → {r['link']}    USB {r['topology']}"
            for r in plan["rows"]
        ]
        content = "\n".join(
            [
                plan["lot"] + "   /   " + plan["board"],
                plan["firmware"],
                f"操作员 {plan['operator']}    本次 {len(lines)} 台    目标 {plan['goal']}    上限 {plan['cap']}",
                "交付 SHA-256",
                plan["digest"],
                "目标 SHA-256",
                plan["target"],
                "",
                *lines,
                "",
                "将卸载所选设备的 Flash 磁盘，写入引导程序、分区表和应用，复位后抓图。",
                "不整片擦除，不安装资源。中途断开可能导致设备无法启动。",
            ]
        )
        if messagebox.askyesno(
            "确认对所选设备执行真实烧录", content, default="no", icon="warning"
        ):
            self.call("live_start", token=plan["token"])
            self.update()

    def show_frame(self, work=False):
        mac = None
        if work and self.work.selection():
            mac = self.work.selection()[0]
        elif self.usb.selection():
            mac = self.found[int(self.usb.selection()[0])]["mac"]
        if mac is None:
            mac = next(iter(self.latest), None)
        png = self.latest.get(mac, {}).get("preview")
        if png != getattr(self.frame, "data", None):
            self.frame.data = png
            self.frame.photo = tk.PhotoImage(data=png, format="png") if png else None
            self.frame.configure(
                image=self.frame.photo or "",
                text="实机画面  /  等待抓图" if not png else "",
            )

    def live_refresh(self, state):
        live = state["live"]
        enabled = (
            state["admin"] and not state["armed"] and not state["stats"].get("active")
        )
        active = self.tabs.index("current") == 4
        busy = live["busy"]
        if not enabled or not active:
            if self.scanning and enabled and not busy:
                self.call("clear_preview")
            self.scanning = False
        if not busy:
            if self.scanning and time.monotonic() >= self.next_scan:
                self.next_scan = time.monotonic() + 1.5
                rows = self.call("usb_scan")
                if rows != self.found:
                    self.usb.delete(*self.usb.get_children())
                    self.found = rows
                    for i, r in enumerate(rows):
                        eye = r["board"] == "ESP32_P4X_EYE"
                        hint = {"AMBIGUOUS": "身份冲突", "NO_VIDEO": "缺少相机"}.get(
                            r["issue"]
                        ) or (
                            "缺少 USJ" if eye and r["link"] == r["port"] else "已识别"
                        )
                        self.usb.insert(
                            "",
                            "end",
                            iid=str(i),
                            values=[
                                "P4X-EYE" if eye else "EQ5M",
                                r["mac"],
                                r["port"],
                                r["link"] if eye else "OTG",
                                r["topology"],
                                r["video"],
                                hint,
                            ],
                        )
            if not self.scanning and self.found:
                self.usb.delete(*self.usb.get_children())
                self.found = []
        self.products = {
            ("P4X-EYE" if p["board"] == "ESP32_P4X_EYE" else "EQ5M")
            + "   /   v"
            + p["version"]
            + "   /   "
            + p["target"][:12]: p
            for p in state["packages"]
            if p["target"] in live["profiles"]
        }
        self.product["values"] = list(self.products)
        if self.products and not self.product.get():
            self.product.set(f"请选择生产包（已载入 {len(self.products)} 个）")
        self.order["values"] = [r["lot"] for r in state["live_lots"]]
        self.scan_button["text"] = "停止识别" if self.scanning else "开启 USB 识别"
        for w in (
            self.scan_button,
            self.program_button,
            self.capture_button,
            self.close_button,
            self.new_button,
        ):
            w["state"] = (
                "normal" if enabled and not busy and self.products else "disabled"
            )
        self.access["state"] = "disabled" if busy else "normal"
        for widget in (self.live_goal, self.live_cap, self.live_operator):
            widget["state"] = "disabled" if busy else "normal"
        self.product["state"] = "disabled" if busy else "readonly"
        self.order["state"] = "disabled" if busy else "normal"
        self.scan_text["text"] = (
            "实机任务执行中，请勿拔线或关闭软件。"
            if busy
            else "当前目录未配置实机包。请使用已配置的启动器或选择仿真看板。"
            if not self.products
            else "点击右上角登录管理员，登录后可开启 USB 识别。"
            if not state["admin"]
            else "请暂停仿真并等待任务结束。"
            if not enabled
            else "选择生产包和设备。仅支持已安装匹配 Base 或 Standard 的板卡，插入不会自动写入。"
        )
        self.latest = live["rows"] if active else {}
        for key in self.work.get_children():
            if key not in self.latest:
                self.work.delete(key)
        for mac, r in self.latest.items():
            metrics = r.get("metrics", {})
            values = [
                r["port"],
                LIVE_STAGES.get(r["stage"], r["stage"]),
                str(r["percent"]) + "%",
                f"{metrics['frames']} / {metrics['changes']}" if metrics else "—",
            ]
            if self.work.exists(mac):
                self.work.item(mac, values=values)
            else:
                self.work.insert("", "end", iid=mac, values=values)
        self.show_frame(bool(self.work.selection()))
        if active:
            self.status["text"] = (
                "实机模式  •  "
                + (
                    "运行中"
                    if busy
                    else f"已识别 {len(self.found)} 台"
                    if self.scanning
                    else "USB 识别已关闭"
                )
                + "    /    图像仅在内存预览，抓图验收检查画面变化，不判断方向或人脸叠加。"
            )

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
                "usb": "实机包",
                "approved": "仿真审批",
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
                "mode": "来源",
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
            populate(
                self.packages,
                [
                    dict(
                        p,
                        usb="可选" if p["target"] in state["live"]["profiles"] else "—",
                    )
                    for p in state["packages"]
                ],
            )
        self.data = state
        self.status["text"] = (
            f"已锁定    {order['lot']}    /    {order['board']}    /    v{order['version']}    /    {order['target'][:20]}    •    {state['operator']}"
            if order
            else "选择批次并开始接入。默认 DEMO 使用合成数据。"
        )
        self.mode["text"] = (
            "实机烧录  •  需确认"
            if self.tabs.index("current") == 4
            else "仿真看板仅模拟  •  真实写入请使用实机烧录页"
        )
        try:
            self.live_refresh(state)
        finally:
            self.timer = self.root.after(350, self.refresh)

    def update(self):
        self.root.after_cancel(self.timer)
        self.refresh()

    def login(self):
        if self.data["admin"]:
            self.call("logout")
        else:
            if (
                not self.client.connection
                and not os.environ.get("ESP_BATCH_ADMIN_KEY")
                and not (self.client.workspace / "admin.key").exists()
            ):
                key = simpledialog.askstring(
                    "首次设置",
                    "请设置管理员密码（8 至 256 个字符）",
                    show="*",
                    parent=self.root,
                )
                if not key:
                    return
                confirm = simpledialog.askstring(
                    "再次确认", "再次输入管理员密码", show="*", parent=self.root
                )
                if key != confirm or not 8 <= len(key) <= 256 or not key.strip():
                    raise ValueError("两次密码必须一致，长度至少为 8 个字符")
                credentials.initialize(self.client.workspace, key)
            else:
                key = simpledialog.askstring("管理员", "输入管理员密码", show="*")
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
        if self.call("state")["live"]["busy"]:
            messagebox.showwarning("实机任务运行中", "请等待烧录和校验完成，切勿拔线。")
            return
        self.root.after_cancel(self.timer)
        self.client.close()
        self.root.destroy()


def launch(root, parallel, connect=False):
    window = tk.Tk()
    client = Client(root, parallel, connect)
    try:
        app = Desktop(window, client)
        if (
            not connect
            and not os.environ.get("ESP_BATCH_ADMIN_KEY")
            and not (client.workspace / "admin.key").exists()
        ):
            window.after(250, app.login)
        window.mainloop()
    finally:
        client.close()
