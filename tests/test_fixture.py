"""Synthetic topology, visual feedback and persisted evidence."""

import json
import os
import subprocess
import sys
import time
from dataclasses import replace

import pytest
from openpyxl import load_workbook

from esp_batch_flash.station import delivery as d
from esp_batch_flash.station import review
from esp_batch_flash.station.engine import Station
from esp_batch_flash.station.fixture import Endpoint, Fixture
from tests.test_build import binary, table


def snapshots(binding, phase):
    yield []
    yield [
        Endpoint(
            binding.topology,
            binding.mac,
            phase,
            "node-" + phase,
            binding.board,
            binding.firmware,
        )
    ]


def finish(s):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        current = s.execute("state")["slots"]["S1"]
        if current["code"] != "RUNNING":
            return current
        time.sleep(0.01)
    pytest.fail("worker stuck")


@pytest.mark.parametrize(
    "change,expected",
    [
        ("ok", "PASS"),
        ("mac", "IDENTITY_CHANGED"),
        ("board", "WRONG_BOARD"),
        ("topology", "TOPOLOGY_CHANGED"),
        ("ambiguous", "AMBIGUOUS_TOPOLOGY"),
        ("port", "AMBIGUOUS_PORT"),
        ("firmware", "FIRMWARE_MISMATCH"),
        ("phase", "WRONG_PHASE"),
        ("missing", "ENUMERATION_TIMEOUT"),
    ],
)
def test_rebind(tmp_path, change, expected):
    calls = []

    def source(binding, phase):
        calls.append(phase)
        yield []
        e = list(snapshots(binding, phase))[-1][0]
        if phase == "rom" or change == "ok":
            yield [e]
        elif change == "missing":
            yield []
        elif change == "ambiguous":
            yield [e, replace(e, port="extra")]
        elif change == "port":
            yield [e, replace(e, mac="other", topology="elsewhere")]
        else:
            yield [replace(e, **{change: "other"})]

    s = Station(tmp_path, fixture=Fixture({"S1": "hub/02"}, source), delay=0)
    try:
        s.execute("arm", operator="qa", lot="DEMO")
        s.execute("insert", slot="S1", board="DEMO", mac="020000000001")
        slot = finish(s)
        assert slot["code"] == expected and calls == ["rom", "app"]
        row = s.execute("history")["runs"][0]
        assert row["topology"] == "hub/02" and row["rom_port"] == "node-rom"
        assert row["firmware_before"] == "blank" and row["firmware_target"] == "1.0.0"
        if change == "ok":
            assert row["app_port"] == "node-app" and row["firmware_after"] == "1.0.0"
            assert (
                row["chip"] == "esp32c3"
                and row["flash_bytes"] == 4194304
                and row["revision"] == 0
            )
            assert "write > readback > enumerate" in row["stages"]
        else:
            assert row["firmware_after"] is None and row["state"] == "HOLD"
        s.execute("insert", slot="S2", board="DEMO", mac="020000000002")
        assert s.execute("state")["slots"]["S2"]["code"] == "UNKNOWN_TOPOLOGY"
    finally:
        s.close()


def test_fixture_mapping():
    with pytest.raises(ValueError, match="AMBIGUOUS_TOPOLOGY"):
        Fixture({"S1": "port", "S2": "port"})


def test_diff(tmp_path):
    raw = d.example()
    replacement = d.pack(
        "DEMO",
        "offline",
        "esp32c3",
        4194304,
        "2.0.0",
        "a" * 40,
        {"merged": (0, b"new")},
        "2.0.0",
        "revision",
        previous=raw,
        resources={"/flash/main.py": b"synthetic"},
        checks={"frames": 5, "changes": 3, "maxBytes": 49152},
    )
    candidate = tmp_path / "candidate.zip"
    candidate.write_bytes(replacement)
    s = Station(tmp_path, "test")
    try:
        s.execute("login", key="test")
        diff = s.execute("preview", path=candidate)["diff"]
        assert diff["tests_changed"] and diff["resources"][0]["before"] is None
        assert diff["images"][0]["after"]["sha256"] == d.digest(b"new")
        assert diff["current"]["digest"] == d.digest(raw)
        assert diff["candidate"]["digest"] == d.digest(replacement)
        assert len(s.execute("state")["packages"]) == 1
    finally:
        s.close()


def legacy():
    files = {}
    images = []
    for key, offset, data in [
        ("app", 65536, binary("v1")),
        ("partition-table", 32768, table()),
        ("bootloader", 0, binary("boot")),
    ]:
        path = f"images/{key}.bin"
        files[path] = data
        images.append(dict(d.record(path, data), role=key, offset=offset))
    files["manifest.json"] = d.encode(
        {
            "format": "esp-vision.factory/2",
            "board": "LAB",
            "project": "demo",
            "workflow": "idf",
            "mode": "new",
            "base": None,
            "flashBytes": 4194304,
            "chip": "esp32c3",
            "revision": [0, 10],
            "partitions": [["factory", 65536, 1048576]],
            "resources": [],
            "firmware": {"version": "v1", "sourceCommit": "a" * 40},
            "tests": {"readback": True},
            "images": images,
        }
    )
    return d.archive(files)


def test_legacy_rehearsal(tmp_path):
    raw = legacy()
    sha = d.digest(raw)
    path = tmp_path / "archive.zip"
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="SOURCE_DIGEST"):
        review.legacy_check(raw, "0" * 64, sha, "LAB")
    with pytest.raises(ValueError, match="SOURCE_TARGET"):
        review.legacy_check(raw, sha, sha, "OTHER")
    result = subprocess.check_output(
        [
            sys.executable,
            "-m",
            "esp_batch_flash.station",
            "legacy-check",
            str(path),
            "--digest",
            sha,
            "--target",
            sha,
            "--board",
            "LAB",
        ]
    )
    assert json.loads(result)["chain"][0]["verified_images"] == 3
    s = Station(tmp_path, "offline")
    try:
        s.execute("login", key="offline")
        s.execute("import", path=path, digest=sha)
        report = s.execute("legacy_check", digest=sha, target=sha, board="LAB")
        assert report["archive_only"] and not report["approved"]
        assert s.execute("state")["packages"][0]["approved"] == 0
        assert not s.execute("history")["runs"]
        with pytest.raises(ValueError, match="ADAPTER_UNAVAILABLE"):
            s.execute("approve", target=sha)
    finally:
        s.close()
    manifest, files = d.read_zip(raw)
    manifest["partitions"][0][1] += 4096
    files["manifest.json"] = d.encode(manifest)
    bad = d.archive(files)
    with pytest.raises(ValueError, match="PARTITION_MISMATCH"):
        review.legacy_check(bad, d.digest(bad), d.digest(bad), "LAB")


@pytest.mark.skipif(
    not os.getenv("ESP_BATCH_TEST_UI"), reason="requires a virtual display"
)
def test_memory_preview(tmp_path, monkeypatch):
    import tkinter as tk

    from esp_batch_flash.station.ui import Client, Desktop

    monkeypatch.setenv("ESP_BATCH_ADMIN_KEY", "offline")
    raw = d.example(ces=True)
    path = tmp_path / "camera.zip"
    path.write_bytes(raw)
    root = tk.Tk()
    app = Desktop(root, Client(tmp_path, 8))
    try:
        app.call("login", key="offline")
        info = app.call("import", path=str(path), digest=d.digest(raw))
        app.call("pilot", lot="P", target=info["target"], mac="020000000001")
        app.call("arm", operator="qa", lot="P")
        app.call("insert", slot="S1", board="CAM-DEMO", mac="020000000001")
        steps = set()
        end = time.monotonic() + 15
        while time.monotonic() < end:
            root.update()
            item = app.data["slots"]["S1"]
            if item:
                steps.add(item["stage"])
                if item["code"] == "PASS":
                    break
            time.sleep(0.04)
        meter, _, image = app.observations["S1"]
        assert (
            len(steps) >= 3 and meter["value"] == 100 and image.thumbnail.width() == 96
        )
        assert image.thumbnail.get(10, 10) != image.thumbnail.get(60, 10)
        history = app.call("history")
        assert "iVBOR" not in json.dumps(history)
        row = history["runs"][0]
        assert row["psram_bytes"] == 8388608 and "MJPEG" in row["tests"]
        book = load_workbook(app.call("report", lot="P"))
        columns = list(book["生产流水"].values)
        assert dict(zip(*columns))["psram_bytes"] == 8388608
        assert not any(ws._images for ws in book.worksheets)
        book.close()
        app.slot("S1")
        assert image.thumbnail is None
        assert not any(
            p.suffix in (".jpg", ".png", ".mjpeg") for p in tmp_path.iterdir()
        )
    finally:
        app.close()


def test_rom_ambiguity_prevents_simulated_write(tmp_path, monkeypatch):
    from esp_batch_flash.station.adapter import Synthetic

    writes = []
    monkeypatch.setattr(Synthetic, "write", lambda *args: writes.append(args))
    s = Station(tmp_path, delay=0)
    try:
        s.execute("arm", operator="qa", lot="DEMO")
        s.execute(
            "insert", slot="S1", board="DEMO", mac="020000000001", fault="ambiguous"
        )
        assert finish(s)["code"] == "AMBIGUOUS_TOPOLOGY"
        assert not writes
        assert s.execute("history")["runs"][0]["stages"] == "rom > AMBIGUOUS_TOPOLOGY"
    finally:
        s.close()


def test_isolated_legacy_ces_chain():
    from esp_batch_flash.station import vision

    m, files = d.read_zip(legacy())
    m.pop("workflow")
    m.pop("project")
    m["format"] = vision.PACKAGES[0]
    m["ces"] = {
        "protocol": "CES1",
        "evMuxVersion": 4,
        "firmware": "v1",
        "edition": "Base",
        "version": "v1",
    }
    m["tests"] = {"frames": 4, "changes": 2, "maxBytes": 49152}
    outer = {
        "format": vision.DELIVERY,
        "board": "LAB",
        "project": "esp-vision",
        "version": "2.0.0",
        "notes": "synthetic",
        "packages": [],
    }
    content = {}
    for i in range(2):
        if i:
            m.update(mode="resources", base=outer["target"])
            files["flash/main.py"] = b"synthetic resource"
            m["resources"] = [d.record("/flash/main.py", files["flash/main.py"])]
        files["manifest.json"] = d.encode(m)
        raw = d.archive(files)
        outer["target"] = d.digest(raw)
        name = "packages/" + d.digest(raw) + ".zip"
        content[name] = raw
        outer["packages"].append(
            dict(
                d.record(name, raw),
                **vision.index(m, lambda obj: d.digest(d.encode(obj))),
            )
        )
    content["manifest.json"] = d.encode(outer)
    raw = d.archive(content)
    info = review.legacy_check(raw, d.digest(raw), outer["target"], "LAB")
    assert info["chain"][1]["base"] == info["chain"][0]["target"]
    assert info["chain"][1]["verified_resources"] == 1
    assert not info["approved"] and info["archive_only"]
