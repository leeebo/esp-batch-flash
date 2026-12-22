import io
import zipfile

import pytest

from esp_batch_flash.station import delivery as d
from esp_batch_flash.station import vision
from esp_batch_flash.station.engine import Station


def edit(raw, change):
    manifest, files = d.read_zip(raw)
    change(manifest, files)
    return d.archive(dict(files, **{"manifest.json": d.encode(manifest)}))


def replace_target(raw, modify):
    def change(m, f):
        old = m["packages"][-1]
        data = edit(f.pop(old["path"]), modify)
        path = f"packages/{d.digest(data)}.zip"
        f[path] = data
        m["packages"][-1] = d.record(path, data)
        m["target"] = d.digest(data)

    return edit(raw, change)


def test_chain():
    a = d.example()
    b = d.example("2.0.0", a)
    assert b == d.example("2.0.0", a)
    for fn in [
        lambda m, f: m["packages"].reverse(),
        lambda m, f: m["packages"].pop(0),
        lambda m, f: f.update({"bonus.py": b"unwanted"}),
        lambda m, f: m.update(target="invalid"),
        lambda m, f: f.update({"../x": b"bad"}),
        lambda m, f: m.update(version="01.0.0"),
    ]:
        with pytest.raises(ValueError):
            d.inspect(edit(b, fn))


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda m, f: m["images"][0].update(offset=1),
        lambda m, f: m.update(flashBytes=2),
        lambda m, f: m["images"].clear(),
        lambda m, f: m.update(plugin="untrusted"),
        lambda m, f: f.update({"images/merged.bin": b"changed"}),
        lambda m, f: m["images"][0].update(path="../merged.bin"),
    ],
)
def test_reject_inner(corrupt):
    with pytest.raises(ValueError):
        d.inspect(replace_target(d.example(), corrupt))


def test_malformed_zip():
    with pytest.raises(ValueError):
        d.inspect(b"damaged")
    with pytest.raises(ValueError):
        d.inspect(d.archive({"manifest.json": b'{"format":1,"format":2}'}))
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        z.writestr("manifest.json", b"{}")
        with pytest.warns(UserWarning):
            z.writestr("manifest.json", b"{}")
    with pytest.raises(ValueError):
        d.inspect(stream.getvalue())


def legacy(v, base=None):
    files = {}
    m = {
        "format": vision.PACKAGES[v - 1],
        "board": "TEST",
        "chip": "esp32c3",
        "revision": [0, 5],
        "flashBytes": 4194304,
        "mode": "app" if base else "new",
        "base": base,
        "firmware": {"version": "demo", "sourceCommit": "a" * 40},
        "images": [],
        "resources": [],
        "tests": {"readback": True},
        "partitions": [],
    }
    if v == 1:
        m["ces"] = {"edition": "Base", "version": "synthetic"}
        files["flash/main.py"] = b"placeholder"
        m["resources"] = [d.record("/flash/main.py", b"placeholder")]
    else:
        m.update(workflow="idf", project="offline")
    for role, addr in [("bootloader", 0), ("partition-table", 32768), ("app", 65536)]:
        path = f"images/{role}.bin"
        files[path] = role.encode()
        m["images"].append(dict(d.record(path, files[path]), role=role, offset=addr))
    files["manifest.json"] = d.encode(m)
    return d.archive(files)


@pytest.mark.parametrize("v", [1, 2])
def test_legacy_delivery(v, tmp_path):
    root = legacy(v)
    target = legacy(v, d.digest(root))
    outer = {
        "format": vision.DELIVERY,
        "version": "1.0.0-rc.1",
        "notes": "offline",
        "board": "TEST",
        "project": "offline" if v == 2 else "esp-vision",
        "target": d.digest(target),
        "packages": [],
    }
    files = {}
    for raw in (root, target):
        m = d.inspect(raw).preview()["manifest"]
        path = f"packages/{d.digest(raw)}.zip"
        files[path] = raw
        entry = dict(
            d.record(path, raw),
            format=m["format"],
            base=m["base"],
            mode=m["mode"],
            workflow=m.get("workflow", "ces"),
            firmware="demo",
            sourceCommit="a" * 40,
            resourceSha256=d.digest(d.encode(m["resources"])),
            testSha256=d.digest(d.encode(m["tests"])),
        )
        if v == 1:
            entry.update(cesEdition="Base", cesVersion="synthetic")
        outer["packages"].append(entry)
    raw = d.archive(dict(files, **{"manifest.json": d.encode(outer)}))
    path = tmp_path / "legacy.zip"
    path.write_bytes(raw)
    s = Station(tmp_path, "key")
    try:
        s.execute("login", key="key")
        info = s.execute("import", path=path, digest=d.digest(raw))
        assert info["target"] == d.digest(target) and not info["supported"]
        with pytest.raises(ValueError, match="ADAPTER_UNAVAILABLE"):
            s.execute("approve", target=info["target"])
        dest = tmp_path / "export.zip"
        s.execute("export_package", path=dest, target=info["target"])
        assert dest.read_bytes() == raw
    finally:
        s.close()


def test_version_conflict_and_unknown_adapter(tmp_path):
    s = Station(tmp_path, "key")
    try:
        s.execute("login", key="key")
        path = tmp_path / "test.zip"
        raw = edit(d.example(), lambda m, f: m.update(notes="different"))
        path.write_bytes(raw)
        with pytest.raises(ValueError, match="TARGET_CONFLICT"):
            s.execute("import", path=path, digest=d.digest(raw))
        other = replace_target(d.example(), lambda m, f: m.update(api=2))
        path.write_bytes(other)
        assert not d.inspect(other).preview()["supported"]
        with pytest.raises(ValueError, match="VERSION_CONFLICT"):
            s.execute("import", path=path, digest=d.digest(other))
        assert len(s.execute("state")["packages"]) == 1
    finally:
        s.close()
