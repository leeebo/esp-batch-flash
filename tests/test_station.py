"""Synthetic identities only. No discovery or device modules."""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest

from esp_batch_flash.station import delivery
from esp_batch_flash.station.engine import Station


def mac(n):
    return f"02000000{n:04X}"


@pytest.fixture
def station(tmp_path):
    obj = Station(tmp_path, "test-only", delay=0.08)
    yield obj
    obj.close()


def admin(s):
    s.execute("login", key="test-only")


def arm(s, lot="DEMO"):
    s.execute("arm", lot=lot, operator="sim")


def insert(s, i, identity=None, **args):
    s.execute("insert", slot=f"S{i}", mac=mac(identity or i), board="DEMO", **args)


def settle(s):
    end = time.monotonic() + 6
    while time.monotonic() < end:
        state = s.execute("state")
        if not state["stats"]["active"]:
            return state
        time.sleep(0.01)
    pytest.fail("worker timeout")


def order(s, goal, cap):
    admin(s)
    s.execute(
        "create",
        lot="LOT",
        target=s.execute("state")["packages"][0]["target"],
        goal=goal,
        cap=cap,
    )
    arm(s, "LOT")


def many(s, same_sn=False):
    ready = Barrier(8)

    def one(i):
        ready.wait(4)
        insert(s, i, i + 100, sn="shared" if same_sn else "")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, range(1, 9)))


def test_eight_and_last_reservation(station, monkeypatch):
    from esp_batch_flash.station import engine

    original = engine.simulate
    started = Barrier(9, timeout=20)
    release = Event()

    def controlled(*args):
        if started:
            started.wait()
        if not release.wait(20):
            raise TimeoutError
        return original(*args)

    monkeypatch.setattr(engine, "simulate", controlled)
    s = station
    order(s, 10, 20)
    s.delay = 0
    for i in range(1, 9):
        insert(s, i)
    started.wait()
    started = None
    assert s.execute("state")["stats"]["active"] == 8
    release.set()
    assert settle(s)["stats"]["passed"] == 8
    for i in range(1, 9):
        s.execute("remove", slot=f"S{i}")
    insert(s, 1, 9)
    assert settle(s)["stats"]["passed"] == 9
    s.execute("remove", slot="S1")
    release.clear()
    many(s)
    state = s.execute("state")
    assert state["stats"]["active"] == 1
    assert sum(v["code"] == "QUEUED" for v in state["slots"].values()) == 7
    release.set()
    assert settle(s)["stats"]["attempts"] == 10


def test_race_sn(station):
    arm(station)
    many(station, True)
    state = settle(station)
    assert state["stats"]["passed"] == 1
    assert sum(v["code"] == "SN_CONFLICT" for v in state["slots"].values()) == 7


def test_replug_retry_archive_and_report(station):
    from openpyxl import load_workbook

    s = station
    arm(s)
    insert(s, 1, sn="unit")
    s.execute("remove", slot="S1")
    assert settle(s)["stats"]["unresolved"] == 1
    insert(s, 2, 1, sn="unit")
    assert s.execute("state")["slots"]["S2"]["code"] == "QUARANTINE"
    run = s.execute("history")["runs"][0]
    assert run["code"] == "DETACHED"
    retry = {"slot": "S2", "mac": mac(1), "run": run["id"]}
    with pytest.raises(ValueError, match="NOT_RELEASED"):
        s.execute("retry", **retry)
    s.execute("flag", run=run["id"], note="=1+1")
    admin(s)
    s.execute("resolve", run=run["id"], state="REWORK", note="fixture checked")
    s.execute("retry", **retry)
    stats = settle(s)["stats"]
    assert (stats["passed"], stats["devices"], stats["attempts"], stats["retries"]) == (
        1,
        1,
        2,
        1,
    )
    records = s.execute("history", query="UNIT")["runs"]
    assert records[0]["retry_of"] == records[1]["id"]
    book = load_workbook(s.execute("report", lot="DEMO"))
    assert book["生产流水"].max_row == 3 and book["异常"].max_row == 2
    assert any(c.value == "=1+1" and c.data_type == "s" for c in book["事件"]["J"])
    book.close()


def test_cap_and_queue_release(station):
    s = station
    order(s, 1, 2)
    insert(s, 1, fault="verify")
    insert(s, 2, fault="timeout")
    state = settle(s)
    assert state["stats"]["failed"] == 2
    s.execute("resolve", run=1, state="REWORK", note="retest")
    s.execute("retry", slot="S1", mac=mac(1), run=1)
    insert(s, 3)
    state = s.execute("state")
    assert state["stats"]["attempts"] == 2
    assert state["slots"]["S1"]["code"] == state["slots"]["S3"]["code"] == "HARD_LIMIT"


def test_identity_and_blocks(station):
    s = station
    arm(s)
    insert(s, 1, 1)
    for _ in range(3):
        insert(s, 2, 1)
    insert(s, 3, fault="identity")
    s.execute("insert", slot="S4", mac=mac(4), board="OTHER")
    s.execute("insert", slot="unknown", mac=mac(5), board="DEMO")
    state = settle(s)
    assert state["slots"]["S3"]["code"] == "IDENTITY_CHANGED"
    assert state["stats"]["attempts"] == 2
    events = [x["code"] for x in s.execute("history")["events"]]
    assert (
        events.count("DUPLICATE_MAC") == 1
        and "UNKNOWN_SLOT" in events
        and "WRONG_BOARD" in events
    )
    s.execute("remove", slot="S1")
    s.execute("remove", slot="S2")
    insert(s, 1)
    assert s.execute("state")["slots"]["S1"]["code"] == "ALREADY_PASSED"


def test_restart_and_scrap(tmp_path):
    s = Station(tmp_path, "test-only", delay=0)
    arm(s)
    insert(s, 1, fault="timeout", sn="serial")
    settle(s)
    with pytest.raises(ValueError, match="WORKSPACE_BUSY"):
        Station(tmp_path)
    s.close()
    s = Station(tmp_path, "test-only")
    try:
        assert not s.execute("state")["armed"]
        admin(s)
        s.execute("resolve", run=1, state="SCRAP", note="rejected")
        arm(s)
        insert(s, 1, sn="serial")
        insert(s, 2, sn="serial")
        state = s.execute("state")
        assert state["stats"]["scrap"] == 1 and state["stats"]["attempts"] == 1
        assert state["slots"]["S1"]["code"] == "QUARANTINE"
        assert state["slots"]["S2"]["code"] == "SN_CONFLICT"
    finally:
        s.close()


def test_disconnect_finishes_only_inflight(station):
    s = station
    order(s, 1, 5)
    insert(s, 1, fault="timeout")
    insert(s, 2)
    s.execute("disconnect")
    assert settle(s)["stats"]["attempts"] == 1
    assert not s.execute("state")["admin"]
    arm(s, "LOT")
    assert settle(s)["stats"]["passed"] == 1


@pytest.mark.parametrize(
    "operation",
    ["approve", "select", "import", "resolve", "create", "export_package", "close_lot"],
)
def test_backend_authority(station, operation):
    with pytest.raises(ValueError, match="FORBIDDEN"):
        station.execute(operation, admin=True)
    assert station.execute("history")["events"][0]["code"] == "FORBIDDEN"


def test_version_lock_and_rollback(station, tmp_path):
    s = station
    admin(s)
    arm(s)
    old = s.execute("state")["lot"]
    raw = delivery.example("2.0.0", delivery.example())
    path = tmp_path / "v2.zip"
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="PREVIEW_CHANGED"):
        s.execute("import", path=path, digest="bad")
    new = s.execute("import", path=path, digest=delivery.digest(raw))
    assert len(new["chain"]) == 2
    with pytest.raises(ValueError, match="NOT_APPROVED"):
        s.execute("select", target=new["target"])
    s.execute("approve", target=new["target"])
    s.execute("select", target=new["target"])
    s.execute("create", lot="V2", goal=2, cap=3, target=new["target"])
    assert s.execute("state")["lot"] == old
    s.execute("select", target=old["target"])
    s.execute("pause")
    arm(s, "V2")
    assert s.execute("state")["lot"]["version"] == "2.0.0"
    out = tmp_path / "copy.zip"
    s.execute("export_package", target=new["target"], path=out)
    assert out.read_bytes() == raw
    s.execute("pause")
    summary = s.execute("close_lot", lot="V2")
    assert summary["attempts"] == 0
    with pytest.raises(ValueError, match="UNKNOWN_LOT"):
        arm(s, "V2")


def test_snapshot_manual_hold_and_paging(station):
    import sqlite3
    from pathlib import Path

    s = station
    arm(s)
    insert(s, 1)
    assert settle(s)["stats"]["shippable"] == 1
    s.execute("hold", run=1, note="inspection")
    assert s.execute("state")["stats"]["shippable"] == 0
    admin(s)
    s.execute("resolve", run=1, state="RELEASED", note="=1+1")
    assert s.execute("state")["stats"]["shippable"] == 1
    assert s.execute("history", offset=1, limit=1)["runs"] == []
    assert "'=1+1" in Path(s.execute("csv", lot="DEMO")).read_text(encoding="utf-8-sig")
    path = s.execute("snapshot")
    db = sqlite3.connect(path)
    try:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
    finally:
        db.close()


def test_pilot_and_ces(station, tmp_path):
    s = station
    raw = delivery.example(ces=True)
    path = tmp_path / "candidate.zip"
    path.write_bytes(raw)
    admin(s)
    info = s.execute("import", path=path, digest=delivery.digest(raw))
    s.execute("pilot", lot="PILOT", target=info["target"], mac=mac(1))
    s.execute("logout")
    arm(s, "PILOT")
    for i in (2, 1):
        s.execute("insert", slot=f"S{i}", board="CAM-DEMO", mac=mac(i))
    state = settle(s)
    assert state["slots"]["S2"]["code"] == "NOT_PILOT" and state["stats"]["passed"] == 1
    assert state["packages"][0]["approved"] == 0
    assert "uvc" in s.execute("history")["events"][0]["detail"]


def test_locked_upgrade_identity(station, tmp_path):
    s = station
    arm(s)
    insert(s, 1)
    settle(s)
    s.execute("remove", slot="S1")
    s.execute("pause")
    admin(s)
    path = tmp_path / "upgrade.zip"
    raw = delivery.example("2.0.0", delivery.example())
    path.write_bytes(raw)
    target = s.execute("import", path=path, digest=delivery.digest(raw))["target"]
    s.execute("approve", target=target)
    s.execute("select", target=target)
    s.execute("create", lot="UP", target=target, goal=2, cap=3)
    arm(s, "UP")
    insert(s, 1)
    insert(s, 2)
    state = settle(s)
    assert (
        state["slots"]["S2"]["code"] == "BASE_MISMATCH"
        and state["stats"]["passed"] == 1
    )
