"""A small synthetic IDF layout. No compiled image or board checkout required."""

import hashlib
import json
import os
import struct
import subprocess
import sys
from pathlib import Path
from threading import Event

import jsonschema
import pytest

from esp_batch_flash.station import delivery as d
from esp_batch_flash.station.build import assemble
from esp_batch_flash.station.simulation import simulate


def binary(version, chip=5):
    header = bytearray(32)
    header[0:2] = bytes([233, 1])
    header[12] = chip
    header[17] = 10
    header[23] = 1
    header[28] = 96
    data = bytearray(96)
    data[:4] = bytes.fromhex("3254cdab")
    data[16 : 16 + len(version)] = version.encode()
    data[48:52] = b"demo"
    check = 239
    for n in data:
        check ^= n
    raw = bytes(header + data + bytes(15) + bytes([check]))
    return raw + hashlib.sha256(raw).digest()


def table(address=65536):
    entry = struct.pack("<HBBII16sI", 0x50AA, 0, 0, address, 1048576, b"factory", 0)
    return entry + b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(entry).digest()


@pytest.fixture
def recipe(tmp_path):
    build = tmp_path / "build"
    build.mkdir()
    data = {
        "flash_settings": {"flash_size": "4MB"},
        "extra_esptool_args": {"chip": "esp32c3"},
        "flash_files": {},
    }
    for name, offset, content in [
        ("bootloader", 0, binary("boot")),
        ("partition-table", 32768, table()),
        ("app", 65536, binary("v1")),
    ]:
        path = name + ".bin"
        (build / path).write_bytes(content)
        data[name] = {"offset": hex(offset), "file": path}
        data["flash_files"][hex(offset)] = path
    (build / "flasher_args.json").write_text(json.dumps(data))
    return {
        "mode": "new",
        "build": "build",
        "board": "LAB",
        "chip": "esp32c3",
        "capacity": 4194304,
        "project": "demo",
        "version": "1.0.0",
        "firmware": "v1",
        "source": "b" * 40,
        "notes": "initial",
    }


def next_version(recipe, raw, mode, version):
    args = dict(
        recipe,
        mode=mode,
        baseTarget=d.inspect(raw).preview()["target"],
        version=version,
    )
    args.pop("build")
    return args


def test_all_modes(tmp_path, recipe):
    raw = assemble(recipe, tmp_path)
    app = next_version(recipe, raw, "app", "1.1.0")
    app.update(app="new.bin", firmware="v2")
    (tmp_path / "new.bin").write_bytes(binary("v2"))
    upgraded = assemble(app, tmp_path, raw)
    cfg = next_version(recipe, upgraded, "resources", "1.2.0")
    cfg.update(
        firmware="v2",
        checks="checks.json",
        resources={
            "/flash/main.py": "example.py",
            "/flash/models/demo.dat": "sample.dat",
        },
    )
    (tmp_path / "example.py").write_bytes(b"synthetic script")
    (tmp_path / "sample.dat").write_bytes(b"synthetic model")
    (tmp_path / "checks.json").write_text('{"frames":5,"changes":3,"maxBytes":49152}')
    new = assemble(cfg, tmp_path, upgraded)
    bundle = d.inspect(new)
    assert simulate(bundle, "synthetic", "none", Event(), 0)[1]["resources"] == 2
    assert bundle.chain[-1][1]["checks"]["frames"] == 5
    repair = next_version(recipe, new, "repair", "1.2.1")
    repair.update(build="build")
    complete = d.inspect(assemble(repair, tmp_path, new))
    assert [m["mode"] for _, m in complete.chain] == [
        "new",
        "app",
        "resources",
        "repair",
    ]
    assert simulate(complete, "synthetic", "none", Event(), 0)[0] == "PASS"


@pytest.mark.parametrize(
    "change",
    [
        {"board": "wrong"},
        {"baseTarget": "0" * 64},
        {"chip": "esp32s3"},
        {"capacity": 2097152},
        {"project": "other"},
        {"firmware": "incorrect"},
        {"resources": {"/flash/main.py": "app.bin"}},
    ],
)
def test_reject_increment(tmp_path, recipe, change):
    raw = assemble(recipe, tmp_path)
    cfg = next_version(recipe, raw, "app", "1.1.0")
    cfg.update(app="build/app.bin")
    cfg.update(change)
    with pytest.raises(ValueError):
        assemble(cfg, tmp_path, raw)


@pytest.mark.parametrize(
    "file,data",
    [
        ("app", binary("v1", 9)),
        ("app", b"bad"),
        ("bootloader", binary("boot")[:-1] + b"!"),
        ("partition-table", table(131072)),
        ("partition-table", table(4194304)),
        ("partition-table", table()[:-1] + b"!"),
    ],
)
def test_image_preflight(tmp_path, recipe, file, data):
    (tmp_path / "build" / (file + ".bin")).write_bytes(data)
    with pytest.raises(ValueError):
        assemble(recipe, tmp_path)


def test_idf_cli_and_schemas(tmp_path, recipe):
    src = tmp_path / "recipe.json"
    src.write_text(json.dumps(recipe))
    path = tmp_path / "result.zip"
    subprocess.run(
        [sys.executable, "-m", "esp_batch_flash.station", "pack", str(src), str(path)],
        check=True,
    )
    bundle = d.inspect(path.read_bytes())
    folder = Path(d.__file__).parent / "formats"
    for name, data in [
        ("recipe", recipe),
        ("package", bundle.chain[-1][1]),
        ("delivery", bundle.release),
        ("checks", json.loads((folder / "checks.example.json").read_text())),
    ]:
        schema = json.loads((folder / (name + ".schema.json")).read_text())
        jsonschema.validate(data, schema)
    example = json.loads((folder / "recipe.example.json").read_text())
    (tmp_path / "sample.bin").write_bytes(b"offline")
    assert d.inspect(assemble(example, tmp_path)).preview()["supported"]


@pytest.mark.skipif(
    not os.environ.get("ESP_BATCH_TEST_UI"), reason="requires an isolated Tk display"
)
def test_wizard_idf_and_updates(recipe, tmp_path, monkeypatch):
    import tkinter as tk
    from unittest.mock import patch

    from esp_batch_flash.station.ui import Client, Desktop

    monkeypatch.setenv("ESP_BATCH_ADMIN_KEY", "synthetic")
    window = tk.Tk()
    app = Desktop(window, Client(tmp_path, 8))
    app.call("login", key="synthetic")
    app.update()
    window.report_callback_exception = lambda typ, err, tb: pytest.fail(str(err))
    sample = tmp_path / "sample.dat"
    sample.write_bytes(b"model")
    mapping = tmp_path / "map.json"
    mapping.write_text('{"/flash/models/sample.dat":"sample.dat"}')
    new = tmp_path / "app.bin"
    new.write_bytes(binary("v2"))
    old = None
    try:
        for n, (mode, title) in enumerate(
            [
                ("new", "IDF 构建目录"),
                ("app", "应用或资源更新"),
                ("resources", "应用或资源更新"),
                ("repair", "IDF 构建目录"),
            ]
        ):
            app.wizard()
            window.update()
            wizard = next(
                w for w in window.winfo_children() if isinstance(w, tk.Toplevel)
            )
            entries = [
                w
                for row in wizard.winfo_children()
                for w in row.winfo_children()
                if w.winfo_class() == "TEntry"
            ]
            values = [
                "LAB",
                "demo",
                "esp32c3",
                "4194304",
                f"1.{n}.0",
                "v2" if mode == "app" else "v1",
                "b" * 40,
                "offline",
            ]
            if old:
                values.append(d.inspect(old.read_bytes()).preview()["target"])
            if mode == "resources":
                values.append(str(mapping))
            for entry, value in zip(entries, values):
                entry.delete(0, "end")
                entry.insert(0, value)
            next(
                w for w in wizard.winfo_children() if w.winfo_class() == "TCombobox"
            ).set(mode)
            dest = tmp_path / f"{mode}.zip"
            with patch(
                "tkinter.filedialog.askdirectory", return_value=str(tmp_path / "build")
            ), patch(
                "tkinter.filedialog.askopenfilename", side_effect=[str(old), str(new)]
            ), patch(
                "tkinter.filedialog.asksaveasfilename", return_value=str(dest)
            ), patch("tkinter.messagebox.showinfo"):
                next(
                    w
                    for w in wizard.winfo_children()
                    if w.winfo_class() == "Button" and w["text"] == title
                ).invoke()
            assert d.inspect(dest.read_bytes()).preview()["manifest"]["mode"] == mode
            old = dest
    finally:
        app.close()
