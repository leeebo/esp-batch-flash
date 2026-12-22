"""Process integration tests using only synthetic slots."""

import json
import os
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

import pytest


def test_crash_and_restart(tmp_path):
    from esp_batch_flash.station.engine import Station

    child = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "esp_batch_flash.station",
            "--root",
            str(tmp_path),
            "serve",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        for request in [
            {"op": "arm", "lot": "DEMO", "operator": "qa"},
            {"op": "insert", "slot": "S1", "board": "DEMO", "mac": "020000000001"},
        ]:
            print(json.dumps(dict(v=1, **request)), file=child.stdin, flush=True)
            assert json.loads(child.stdout.readline())["ok"]
        child.kill()
        child.wait(timeout=5)
    finally:
        child.stdin.close()
        child.stdout.close()
        if child.poll() is None:
            child.kill()
            child.wait()
    s = Station(tmp_path)
    try:
        assert s.execute("history")["runs"][0]["code"] == "INTERRUPTED"
        s.execute("arm", lot="DEMO", operator="qa")
        s.execute("insert", slot="S7", board="DEMO", mac="020000000001")
        state = s.execute("state")
        assert state["slots"]["S7"]["code"] == "QUARANTINE"
        assert state["stats"]["attempts"] == 1
    finally:
        s.close()


@pytest.mark.skipif(
    not os.environ.get("ESP_BATCH_TEST_UI"), reason="requires an isolated Tk display"
)
def test_desktop_roundtrip(tmp_path, monkeypatch):
    import tkinter as tk

    from esp_batch_flash.station.ui import Client, Desktop

    monkeypatch.setenv("ESP_BATCH_ADMIN_KEY", "offline-test")
    root = tk.Tk()
    app = Desktop(root, Client(tmp_path, 8))

    def wait_for(expected):
        end = monotonic() + 12
        while monotonic() < end:
            root.update()
            if (
                app.data["stats"]["attempts"] == expected
                and not app.data["stats"]["active"]
            ):
                return
            sleep(0.05)
        pytest.fail("UI did not settle")

    try:
        root.update()
        app.toggle()
        app.fault.set("回读失败")
        app.slot("S1")
        app.fault.set("正常")
        app.all_slots(True)
        wait_for(8)
        assert app.data["stats"]["passed"] == 7
        root.update()
        with patch("tkinter.simpledialog.askstring", return_value="offline-test"):
            app.login()
        app.tabs.select(2)
        root.update()
        app.history()
        failed = next(
            i for i, r in enumerate(app.records["runs"]) if r["code"] == "VERIFY_FAILED"
        )
        app.runs.selection_set(str(failed))
        with patch("tkinter.simpledialog.askstring", return_value="fixture inspected"):
            app.resolve("REWORK")
        app.tabs.select(0)
        app.retry("S1")
        wait_for(9)
        assert app.data["stats"]["passed"] == 8
        app.history()
        with patch("tkinter.messagebox.showinfo"):
            app.report()
        assert list(tmp_path.glob("*.xlsx"))
        app.all_slots(False)
        app.toggle()
        app.tabs.select(1)
        root.update()
        app.wizard()
        root.update()
        wizard = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        entries = [
            w
            for row in wizard.winfo_children()
            for w in row.winfo_children()
            if w.winfo_class() == "TEntry"
        ]
        entries[4].delete(0, "end")
        entries[4].insert(0, "3.0.0")
        entries[6].insert(0, "a" * 40)
        entries[7].insert(0, "synthetic")
        image = tmp_path / "sample.bin"
        image.write_bytes(b"offline test")
        out = str(tmp_path / "kit.zip")
        with patch(
            "tkinter.filedialog.askopenfilename", return_value=str(image)
        ), patch("tkinter.filedialog.asksaveasfilename", return_value=out), patch(
            "tkinter.messagebox.askyesno", return_value=False
        ), patch("tkinter.messagebox.showinfo"):
            next(
                w for w in wizard.winfo_children() if w.winfo_class() == "Button"
            ).invoke()

        def accept_candidate():
            dialog = next(
                w for w in root.winfo_children() if isinstance(w, tk.Toplevel)
            )
            next(
                w
                for w in dialog.winfo_children()
                if w.winfo_class() == "Button" and "导入候选" in w["text"]
            ).invoke()

        root.after(250, accept_candidate)
        with patch("tkinter.filedialog.askopenfilename", return_value=out):
            app.import_file()
        assert app.data["packages"][0]["version"] == "3.0.0"
    finally:
        app.close()
    again = Client(tmp_path, 8)
    try:
        assert not again.call("state")["armed"]
        assert len(again.call("history")["runs"]) == 9
    finally:
        again.close()


@pytest.mark.skipif(os.name != "posix", reason="local Unix socket")
def test_socket_disconnect(tmp_path, monkeypatch):
    import signal
    import socket

    # Use a short private path within the test directory.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    root = Path("s")
    child = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "esp_batch_flash.station",
            "--root",
            str(root),
            "--parallel",
            "1",
            "serve",
            "--socket",
        ],
        env=dict(os.environ, ESP_BATCH_ADMIN_KEY="offline-test"),
    )
    path = root / "control.sock"

    def connect():
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.settimeout(10)
        conn.connect(str(path))
        return conn

    def command(conn, **args):
        conn.sendall(json.dumps(dict(v=1, **args)).encode() + b"\n")
        with conn.makefile("rb") as f:
            return json.loads(f.readline())["data"]

    try:
        deadline = monotonic() + 8
        while not path.exists() and monotonic() < deadline:
            sleep(0.05)
        with connect() as c:
            command(c, op="login", key="offline-test")
            command(c, op="arm", lot="DEMO", operator="qa")
            for i in (1, 2):
                command(
                    c, op="insert", slot=f"S{i}", mac=f"02000000000{i}", board="DEMO"
                )
        with connect() as c:
            state = command(c, op="state")
            assert not state["armed"] and not state["admin"]
            assert state["slots"]["S2"]["code"] == "QUEUED"
    finally:
        child.send_signal(signal.SIGINT)
        child.wait(timeout=10)
    assert not path.exists()
