import pytest

from esp_batch_flash.station import delivery as d
from esp_batch_flash.station import vision
from esp_batch_flash.station.simulation import simulate


@pytest.mark.parametrize(
    "fault,code",
    [
        ("sensor", "SENSOR"),
        ("mux", "EV_MUX"),
        ("mikan", "MIKAN"),
        ("restart", "MIKAN"),
        ("static", "STATIC_VIDEO"),
        ("jpeg", "JPEG_FALLBACK"),
        ("resource", "RESOURCE_VERIFY"),
    ],
)
def test_camera_gates(fault, code):
    with pytest.raises(ValueError, match=code):
        vision.exercise(fault)


def test_jpeg():
    raw = vision.frames((320, 240), 4)
    assert vision.assess_mjpeg(raw, (320, 240), 4, 3, 49152)["changes"] == 3
    for payload, size, limit in [
        (raw[:-10], (320, 240), 49152),
        (raw, (640, 480), 49152),
        (raw, (320, 240), 10),
    ]:
        with pytest.raises(ValueError):
            vision.assess_mjpeg(payload, size, 4, 3, limit)
    results = vision.exercise("none")
    assert len(results) == 6 and all(r["changes"] == 3 for r in results)


def test_resource_guards():
    files = {
        "/flash/main.py": b"launch",
        "/flash/caps.json": b"caps",
        "/flash/data": b"content",
    }
    pending = vision.deploy({}, files, {}, 12288)
    assert [x[0] for x in pending] == [
        "/flash/data",
        "/flash/caps.json",
        "/flash/main.py",
    ]
    assert vision.deploy(files, files, files, 0) == []
    for snapshot, free, allowed in [
        ({}, 0, True),
        ({"boot": b"?"}, 99999, True),
        ({}, 99999, False),
        ({"/flash/main.py": b"?"}, 99999, True),
    ]:
        with pytest.raises(ValueError):
            vision.deploy({}, files, snapshot, free, allowed)


@pytest.mark.parametrize(
    "fault,code",
    [
        ("occupied", "NOT_BLANK"),
        ("identity", "IDENTITY_CHANGED"),
        ("protected", "PROTECTED"),
        ("verify", "VERIFY_FAILED"),
    ],
)
def test_fixture(fault, code):
    from threading import Event

    with pytest.raises(ValueError, match=code):
        simulate(d.inspect(d.example()), "fixture", fault, Event(), 0)


def test_upgrade():
    from threading import Event

    bundle = d.inspect(d.example("2.0.0", d.example()))
    assert simulate(bundle, "fixture", "none", Event(), 0)[0] == "PASS"
