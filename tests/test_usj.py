"""All I/O here is synthetic, including the two USB identities."""

import hashlib
import json
import struct
from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from esp_batch_flash.station import usj
from esp_batch_flash.station.build import assemble
from tests.test_build import binary


@pytest.fixture
def plan(tmp_path):
    raw = b"".join(
        struct.pack("<HBBII16sI", 0x50AA, *row, 0)
        for row in [
            (1, 2, 0x9000, 0x6000, b"nvs"),
            (0, 0, 65536, 1048576, b"factory"),
            (1, 129, 0x110000, 0x10000, b"ffat"),
        ]
    )
    table = raw + b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(raw).digest()
    for name, data in zip(usj.OFFSETS, [binary("boot", 18), table, binary("v1", 18)]):
        (tmp_path / name).write_bytes(data)
    (tmp_path / "asset").write_bytes(b"never written")
    recipe = {
        "mode": "new",
        "board": "ESP32_P4X_EYE",
        "chip": "esp32p4",
        "capacity": 16 << 20,
        "project": "demo",
        "firmware": "v1",
        "source": "a" * 40,
        "version": "1.0.0",
        "notes": "test",
        "images": {k: [v, k] for k, v in usj.OFFSETS.items()},
        "resources": {"/flash/demo.dat": "asset"},
    }
    payload = assemble(recipe, tmp_path)
    (tmp_path / "recipe.json").write_text(json.dumps(recipe))
    (tmp_path / "test.zip").write_bytes(payload)
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {
                "slots": [
                    {
                        "port": f"/dev/ttyACM{i}",
                        "topology": f"2-1.{i}",
                        "mac": f"02:00:00:00:00:0{i}",
                    }
                    for i in (7, 8)
                ],
                "delivery": str(tmp_path / "test.zip"),
                "recipe": str(tmp_path / "recipe.json"),
                "reset": True,
                "sha256": usj.d.digest(payload),
                "target": usj.d.inspect(payload).preview()["target"],
            }
        )
    )
    return plan


def test_dry(plan, monkeypatch):
    monkeypatch.setattr(usj, "check_usb", lambda slot: pytest.fail("device access"))
    assert usj.main([str(plan)]) == 0
    with pytest.raises(ValueError, match="PLAN_PIN"):
        usj.main([str(plan), "--execute", "wrong", "--logs", str(plan.parent)])
    (plan.parent / "asset").write_bytes(b"different")
    with pytest.raises(ValueError, match="SOURCE_MISMATCH"):
        usj.prepare(plan)


@pytest.mark.parametrize("field", ["port", "mac", "topology", "sha256", "target"])
def test_pins(plan, field):
    data = json.loads(plan.read_bytes())
    if field in data:
        data[field] = "0" * 64
    else:
        data["slots"][0][field] = data["slots"][1][field]
    plan.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="PIN|DUPLICATE"):
        usj.prepare(plan)


@pytest.mark.parametrize(
    "fault", ["revision", "mac", "table", "disconnect", "readback", "changed", None]
)
@pytest.mark.parametrize("otg", [False, True])
def test_slots(plan, fault, otg):
    if otg:
        data = json.loads(plan.read_bytes())
        data["profile"] = "eq5m-otg-rom"
        data["slots"].pop()
        plan.write_text(json.dumps(data))
        with pytest.raises(ValueError, match="PILOT_BOARD"):
            usj.prepare(plan)
        recipe = json.loads((plan.parent / "recipe.json").read_bytes())
        recipe["board"] = "EQUES_EQ5M"
        payload = assemble(recipe, plan.parent)
        (plan.parent / "recipe.json").write_text(json.dumps(recipe))
        (plan.parent / "test.zip").write_bytes(payload)
        data.update(
            sha256=usj.d.digest(payload),
            target=usj.d.inspect(payload).preview()["target"],
        )
        plan.write_text(json.dumps(data))
    job = usj.prepare(plan)
    written = []
    resets = []
    closed = []

    @contextmanager
    def fake(slot):
        issue = fault if slot == job.slots[0] else None
        api = Mock()
        esp = Mock()
        esp.get_chip_revision.return_value = 23 if issue == "revision" else 3
        esp.read_mac.return_value = (
            bytes.fromhex(slot.mac) if issue != "mac" else bytes(6)
        )
        esp.flash_md5sum.side_effect = lambda a, n: (
            ("d" if issue == "changed" and slot in written else "a") * 32
        )

        def read(device, address, size, no_progress):
            if issue == "table" or (issue == "readback" and slot in written):
                return b""
            return dict(job.images)[address]

        def write(device, parts, **opts):
            assert parts == list(job.images) and len(parts) == 3
            assert not opts["erase_all"] and not opts["force"]
            assert all(b"never written" not in b for _, b in parts)
            written.append(slot)
            if issue == "disconnect":
                raise OSError("unplugged")

        api.read_flash.side_effect = read
        api.write_flash.side_effect = write
        esp.hard_reset.side_effect = lambda: resets.append(slot)
        try:
            yield api, esp
        finally:
            closed.append(slot)

    assert usj.execute(job, plan.parent, fake) == (fault is None)
    assert set(closed) == set(job.slots)
    if fault in ("revision", "mac", "table"):
        assert not written
    if fault:
        assert not resets
    else:
        assert set(written) == set(resets) == set(job.slots)
