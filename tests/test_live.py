"""Real desktop and engine, with synthetic Linux USB inventory and no device I/O."""

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from openpyxl import load_workbook

from esp_batch_flash.station import credentials, usj, vision
from esp_batch_flash.station import delivery as d
from esp_batch_flash.station import hardware as hw
from esp_batch_flash.station.engine import Station
from tests import test_usj

plan_fixture = test_usj.plan


@pytest.fixture
def sample(request, monkeypatch):
    plan_file = request.getfixturevalue("plan_fixture")
    plan = json.loads(plan_file.read_bytes())
    root = plan_file.parent
    raw = Path(plan["delivery"]).read_bytes()
    config = {
        "profiles": {
            plan["target"]: {
                "digest": plan["sha256"],
                "board": hw.EYE,
                "firmware": "v1",
                "standard": [],
            }
        }
    }
    (root / "hardware.json").write_bytes(d.encode(config))
    s = Station(root, "local-test")
    s.execute("login", key="local-test")
    s.execute("import", path=plan["delivery"], digest=d.digest(raw))
    inventory = []
    for n in (1, 2):
        r = {
            "pid": "4023",
            "mac": f"02000000000{n}",
            "board": hw.EYE,
            "video": f"/dev/video{n}",
            "port": f"/dev/ttyACM{n}",
            "topology": f"2-{n}",
        }
        inventory.extend(
            [
                r,
                dict(
                    r,
                    pid="1001",
                    video="",
                    port=f"/dev/ttyACM{n + 2}",
                    topology=f"3-{n}",
                ),
            ]
        )
    ops = []
    monkeypatch.setattr(hw, "inventory", lambda: inventory)
    monkeypatch.setattr(hw, "requirements", lambda cfg: None)
    monkeypatch.setattr(hw, "check", lambda *a: None)
    monkeypatch.setattr(hw, "inspect", lambda cfg, row: "v1")
    monkeypatch.setattr(hw, "resources", lambda *a: "test")
    monkeypatch.setattr(hw, "unmount", lambda *a: ops.append("unmount"))
    monkeypatch.setattr(hw, "volumes", lambda row: [])
    monkeypatch.setattr(usj, "check_usb", lambda s: None)
    monkeypatch.setattr(hw, "stream", lambda row, n: vision.frames((640, 480), n - 8))

    def run(job, path, notify):
        assert len(job.images) == 3 and job.reset
        ops.append("write")
        for idx, _ in enumerate(job.slots, 1):
            notify(idx, "ready", {"revision": 3})
            notify(idx, "begin", {})
            notify(idx, "matched", {"offset": 65536})
            notify(idx, "verified", {})
        return True

    monkeypatch.setattr(usj, "execute", run)
    args = {
        "target": plan["target"],
        "rows": s.execute("usb_scan"),
        "lot": "HW-demo",
        "goal": 4,
        "cap": 6,
        "operator": "tester",
    }
    yield s, args, inventory, ops
    s.close()


def settle(s):
    end = time.monotonic() + 15
    while time.monotonic() < end:
        state = s.execute("state")["live"]
        if not state["busy"]:
            return state["rows"]
        time.sleep(0.02)
    pytest.fail("live worker stuck")


def start(s, args):
    plan = s.execute("live_plan", **args)
    s.execute("live_start", token=plan["token"])
    return settle(s)


def test_password(tmp_path):
    credentials.initialize(tmp_path, "example-key")
    assert b"example-key" not in (tmp_path / "admin.key").read_bytes()
    with pytest.raises(FileExistsError):
        credentials.initialize(tmp_path, "not-allowed")
    s = Station(tmp_path)
    try:
        with pytest.raises(ValueError, match="FORBIDDEN"):
            s.execute("login", key="wrong-key")
        s.execute("login", key="example-key")
        assert s.execute("state")["admin"]
        assert "example-key" not in json.dumps(s.execute("history"))
    finally:
        s.close()


def test_dry_and_usb_permissions(sample):
    s, args, devices, ops = sample
    preview = s.execute("live_plan", **args)
    assert not ops and not s.execute("history")["runs"]
    s.execute("logout")
    for op in ("usb_scan", "live_plan", "live_start", "camera"):
        with pytest.raises(ValueError, match="FORBIDDEN"):
            s.execute(op)
    s.execute("login", key="local-test")
    with pytest.raises(ValueError, match="PLAN_EXPIRED"):
        s.execute("live_start", token=preview["token"])
    p = s.execute("live_plan", **args)
    devices[0]["port"] = "/dev/ttyACM20"
    with pytest.raises(ValueError, match="DEVICE_CHANGED"):
        s.execute("live_start", token=p["token"])
    assert not ops


def test_end_to_end(sample):
    s, args, _, ops = sample
    rows = start(s, args)
    assert len(rows) == 2 and all(
        v["stage"] == "PASS" and v["metrics"]["changes"] > 2 for v in rows.values()
    )
    assert ops == ["unmount", "unmount", "write"]
    assert all(
        r["mode"] == "USB" and r["firmware_after"] == "v1" and r["revision"] == 3
        for r in s.execute("history")["runs"]
    )
    assert "iVBOR" not in json.dumps(s.execute("history"))
    book = load_workbook(s.execute("report", lot="HW-demo"))
    assert book["生产流水"].max_row == 3
    book.close()
    with pytest.raises(ValueError, match="ALREADY_PASSED"):
        s.execute("live_plan", **args)
    with pytest.raises(ValueError, match="LIVE_ONLY"):
        s.execute("arm", lot="HW-demo", operator="qa")
    assert all(r["lot"] != "HW-demo" for r in s.execute("state")["lots"])


def test_camera_only(sample):
    s, args, _, ops = sample
    s.execute("camera", rows=args["rows"][:1])
    result = next(iter(settle(s).values()))
    assert result["stage"] == "CAMERA_OK" and result["preview"].startswith("iVBOR")
    assert not ops and not s.execute("history")["runs"]


def test_group_abort(sample, monkeypatch):
    s, args, _, ops = sample

    def fail(row, *unused):
        if row["mac"].endswith("2"):
            raise ValueError("RESOURCE_MISMATCH")

    monkeypatch.setattr(hw, "resources", fail)
    assert {r["stage"] for r in start(s, args).values()} == {
        "RESOURCE_MISMATCH",
        "GROUP_STOPPED",
    }
    assert not ops
    with pytest.raises(ValueError, match="QUARANTINE"):
        s.execute("live_plan", **args)
    for row in s.execute("history")["runs"]:
        s.execute("resolve", run=row["id"], state="REWORK", note="checked")
    monkeypatch.setattr(hw, "resources", lambda *a: "test")
    assert all(r["stage"] == "PASS" for r in start(s, args).values())


def test_static_and_version(sample, monkeypatch):
    s, args, _, _ = sample
    monkeypatch.setattr(
        hw,
        "stream",
        lambda row, n: vision.frames((640, 480), 32, static=row["mac"].endswith("2")),
    )
    monkeypatch.setattr(hw, "inspect", lambda *a: "wrong")
    assert {r["stage"] for r in start(s, args).values()} == {
        "WRONG_FIRMWARE",
        "STATIC_VIDEO",
    }


def test_mount_and_files(tmp_path, monkeypatch):
    (tmp_path / ".esp_vision_disk").touch()
    (tmp_path / "ces").mkdir()
    file = tmp_path / "ces/caps.json"
    file.write_bytes(b"{}")
    rows = [d.record("/flash/ces/caps.json", b"{}")]
    monkeypatch.setattr(hw, "volumes", lambda row: [("dev", tmp_path)])
    assert hw.resources({}, rows, []) == "dev"
    assert hw.resources({}, [], rows) == "dev"
    file.write_bytes(b"[]")
    with pytest.raises(ValueError, match="RESOURCE_MISMATCH"):
        hw.resources({}, rows, [])
    monkeypatch.setattr(
        hw, "volumes", lambda row: [("dev", tmp_path), ("sd", tmp_path)]
    )
    with pytest.raises(ValueError, match="MOUNT_FLASH_ONLY"):
        hw.resources({}, rows, [])


@pytest.mark.skipif(os.name != "posix", reason="synthetic Linux sysfs symlinks")
def test_sysfs(tmp_path, monkeypatch):
    for group in ["tty", "video4linux"]:
        (tmp_path / group).mkdir()
    for i, pid in enumerate(["4023", "1001"]):
        usb = tmp_path / f"1-1.{i}"
        usb.mkdir()
        iface = usb / "iface"
        iface.mkdir()
        for key, value in {
            "serial": bytes([2, 0, 0, 0, 0, 1]).hex(":"),
            "idVendor": "303a",
            "idProduct": pid,
            "product": "ESP-VISION ESP32-P4X-EYE",
        }.items():
            (usb / key).write_text(value)
        tty = tmp_path / "tty" / f"ttyACM{i}"
        tty.mkdir()
        (tty / "device").symlink_to(iface)
        if i == 0:
            (iface / "index").write_text("0")
            (tmp_path / "video4linux" / "video0").symlink_to(iface)
    rows = hw.inventory(tmp_path)
    app = hw.devices(rows)[0]
    assert not app["issue"] and app["link"] == "/dev/ttyACM1"
    assert hw.devices(rows + [rows[1]])[0]["issue"] == "AMBIGUOUS"
    assert hw.devices(rows[:1])[0]["link"] == app["port"]
    monkeypatch.setattr(
        hw, "inventory", lambda: [dict(rows[0], pid="0012", topology="9-9")]
    )
    with pytest.raises(ValueError, match="TOPOLOGY_CHANGED"):
        hw.wait_for(app, True)


@pytest.mark.skipif(
    not os.environ.get("ESP_BATCH_TEST_UI"), reason="requires an isolated Tk display"
)
def test_desktop_live(sample):
    import tkinter as tk

    from esp_batch_flash.station.ui import Desktop

    s, _, _, ops = sample
    root = tk.Tk()
    app = Desktop(
        root,
        SimpleNamespace(call=s.execute, workspace=s.store.root, close=lambda: None),
    )
    try:
        root.update()
        app.product.current(0)
        app.toggle_scan()
        assert len(app.found) == 2
        app.usb.selection_set("0", "1")
        with patch("tkinter.messagebox.askyesno", return_value=False):
            app.flash()
        assert not ops
        with patch("tkinter.messagebox.askyesno", return_value=True):
            app.flash()
        settle(s)
        app.update()
        root.update()
        assert app.frame.photo.width() > 0 and len(app.work.get_children()) == 2
    finally:
        app.close()


def test_yikang_transition(sample, monkeypatch):
    s, args, inventory, ops = sample
    app = dict(inventory[0], board=hw.EQ)
    rom = dict(app, pid="0012", board="", video="", port="/dev/ttyACM9")
    inventory[:] = [app]
    row = s.execute("usb_scan")[0]
    with pytest.raises(ValueError, match="WRONG_BOARD"):
        s.execute("live_plan", **dict(args, rows=[row]))

    def change(cfg, device, *command):
        assert device == row and command == ("control", "--action", "bootloader")
        inventory[:] = [rom]

    monkeypatch.setattr(hw, "command", change)
    actual = hw.prepare_slot({}, row)
    assert actual.otg and actual.port == rom["port"] and actual.mac == row["mac"]
    inventory[:] = [dict(app, port="/dev/ttyACM10")]
    assert hw.wait_for(row)["port"] == "/dev/ttyACM10"
    assert not ops


def test_expiry_and_quota(sample):
    s, args, _, ops = sample
    plan = s.execute("live_plan", **args)
    with patch(
        "esp_batch_flash.station.live.time.monotonic",
        return_value=time.monotonic() + 200,
    ), pytest.raises(ValueError, match="PLAN_EXPIRED"):
        s.execute("live_start", token=plan["token"])
    assert not ops
    args.update(goal=2, cap=2)
    start(s, args)
    with pytest.raises(ValueError, match="HARD_LIMIT"):
        s.execute("live_plan", **args)
    with pytest.raises(ValueError, match="LOT_LOCKED"):
        s.execute("live_plan", **dict(args, cap=10))
    assert ops.count("write") == 1


@pytest.mark.skipif(
    not os.environ.get("ESP_BATCH_TEST_UI"), reason="requires an isolated Tk display"
)
def test_desktop_first_launch(tmp_path, monkeypatch):
    import tkinter as tk

    from esp_batch_flash.station.ui import Client, Desktop

    monkeypatch.delenv("ESP_BATCH_ADMIN_KEY", raising=False)
    for n in range(2):
        root = tk.Tk()
        app = Desktop(root, Client(tmp_path, 8))
        try:
            with patch(
                "tkinter.simpledialog.askstring", return_value="test-key-123"
            ) as ask:
                app.login()
            assert ask.call_count == (2 if n == 0 else 1)
            assert app.data["admin"]
        finally:
            app.close()
