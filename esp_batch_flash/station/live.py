"""Administrator-confirmed sessions for explicitly provisioned local pilot packages."""

import copy
import json
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from . import delivery as d
from . import hardware as hw
from . import usj
from .delivery import require
from .store import now


def reason(exc):
    return (
        str(exc)
        if isinstance(exc, ValueError) and re.fullmatch("[A-Z_]+", str(exc))
        else "HARDWARE_ERROR"
    )


class Live:
    def __init__(self, station):
        self.s = station
        self.busy = False
        self.pending = None
        self.status = {}
        self.cfg = {"profiles": {}}
        path = station.store.root / "hardware.json"
        if path.is_file():
            self.cfg = json.loads(path.read_bytes(), object_pairs_hook=d.unique)

    def clear(self):
        for status in self.status.values():
            status.pop("preview", None)

    def state(self):
        return {
            "busy": self.busy,
            "rows": copy.deepcopy(self.status) if self.s.admin else {},
            "profiles": list(self.cfg["profiles"]),
        }

    def selected(self, rows):
        require(1 <= len(rows) <= self.s.parallel, "SLOT_COUNT")
        found = hw.devices(hw.inventory())
        for row in rows:
            require(row in found and not row["issue"], "DEVICE_CHANGED")
        for name in ("mac", "topology", "link", "video"):
            require(len({x[name] for x in rows}) == len(rows), "AMBIGUOUS")

    def command(self, op, args):
        s = self.s
        require(not self.busy and not s.armed and not s.running, "BUSY")
        require(self.cfg["profiles"], "NOT_CONFIGURED")
        if op == "clear_preview":
            self.clear()
            return
        if op == "usb_scan":
            rows = hw.devices(hw.inventory())
            for mac, status in self.status.items():
                if not any(r["mac"] == mac and not r["issue"] for r in rows):
                    status.pop("preview", None)
            return rows
        if op == "camera":
            rows = args["rows"]
            require(len(rows) == 1, "ONE_CAMERA")
            self.selected(rows)
            self.pending = None
            self.status = {}
            self.busy = True
            s.pool.submit(self.camera, rows[0])
            return
        if op == "live_plan":
            self.pending = None
            rows = args["rows"]
            self.selected(rows)
            target = args["target"]
            pin = self.cfg["profiles"].get(target)
            require(pin, "UNTRUSTED_PACKAGE")
            require(all(x["board"] == pin["board"] for x in rows), "WRONG_BOARD")
            require(
                all(x["link"] != x["port"] or x["board"] == hw.EQ for x in rows),
                "NEED_USJ",
            )
            hw.requirements(self.cfg)
            _, bundle = s.store.load(target)
            hw.images(bundle, pin)
            lot = d.label(args["lot"])
            operator = d.label(args["operator"])
            require(lot.startswith("HW-") and len(lot) > 3, "LOT_PREFIX")
            goal, cap = args["goal"], args["cap"]
            require(
                type(goal) is int
                and type(cap) is int
                and len(rows) <= goal <= cap <= 1000000,
                "BAD_LIMIT",
            )
            plan = {
                "target": target,
                "digest": pin["digest"],
                "board": pin["board"],
                "firmware": pin["firmware"],
                "rows": rows,
                "lot": lot,
                "operator": operator,
                "goal": goal,
                "cap": cap,
            }
            self.validate(plan)
            token = secrets.token_hex(24)
            self.pending = (token, time.monotonic() + 120, plan)
            return dict(copy.deepcopy(plan), token=token)
        if op == "live_start":
            pending = self.pending
            self.pending = None
            require(
                pending
                and pending[0] == args["token"]
                and time.monotonic() < pending[1],
                "PLAN_EXPIRED",
            )
            plan = pending[2]
            self.selected(plan["rows"])
            self.reserve(plan)
            return
        raise ValueError("UNKNOWN_COMMAND")

    def validate(self, plan):
        store = self.s.store
        lot = plan["lot"]
        old = store.one("SELECT * FROM lots WHERE lot=?", lot)
        if old:
            require(
                store.one("SELECT lot FROM hardware_lots WHERE lot=?", lot)
                and not old["closed"]
                and all(
                    old[k] == plan[k]
                    for k in ("target", "digest", "goal", "cap", "board")
                ),
                "LOT_LOCKED",
            )
            stats = store.stats(lot)
            require(stats["attempts"] + len(plan["rows"]) <= old["cap"], "HARD_LIMIT")
            require(stats["passed"] + len(plan["rows"]) <= old["goal"], "GOAL_REACHED")
        retries = []
        for device in plan["rows"]:
            mac = device["mac"].upper()
            require(
                not store.one(
                    "SELECT i.run FROM issues i JOIN runs r ON i.run=r.id JOIN hardware_lots USING(lot) WHERE r.mac=? AND i.state IN ('HOLD','SCRAP')",
                    mac,
                ),
                "QUARANTINE",
            )
            require(
                not store.one(
                    "SELECT id FROM runs WHERE lot=? AND mac=? AND code='PASS'",
                    lot,
                    mac,
                ),
                "ALREADY_PASSED",
            )
            pending = store.one(
                "SELECT r.id,r.lot FROM runs r JOIN issues i ON i.run=r.id JOIN hardware_lots USING(lot) WHERE r.mac=? AND i.state='REWORK'",
                mac,
            )
            require(not pending or pending["lot"] == lot, "RETRY_REQUIRED")
            retries.append(pending["id"] if pending else None)
        return retries

    def reserve(self, plan):
        s = self.s
        retries = self.validate(plan)
        pin = self.cfg["profiles"][plan["target"]]
        entry, bundle = s.store.load(plan["target"])
        images, protected = hw.images(bundle, pin)
        lot = plan["lot"]
        if not s.store.one("SELECT lot FROM lots WHERE lot=?", lot):
            s.db.execute(
                "INSERT INTO lots VALUES(?,?,?,?,?,?,?,0)",
                (
                    lot,
                    entry["target"],
                    entry["digest"],
                    entry["version"],
                    entry["board"],
                    plan["goal"],
                    plan["cap"],
                ),
            )
            s.db.execute("INSERT INTO hardware_lots VALUES(?)", (lot,))
        jobs = []
        for i, row in enumerate(plan["rows"]):
            slot = "USB" + str(i + 1)
            mac = row["mac"].upper()
            run = s.db.execute(
                "INSERT INTO runs VALUES(NULL,?,?,?,?,?,?,NULL,'RUNNING',?)",
                (lot, slot, mac, "", plan["operator"], now(), retries[i]),
            ).lastrowid
            s.db.execute(
                "INSERT INTO observations(run,topology,app_port,firmware_target,tests) VALUES(?,?,?,?,?)",
                (
                    run,
                    row["topology"],
                    row["port"],
                    pin["firmware"],
                    "USB / MAC / resources / flash / readback / EV-MUX / UVC",
                ),
            )
            s.store.event(
                "LIVE_RESERVED",
                plan["operator"],
                lot,
                slot,
                mac,
                run=run,
                detail=plan["digest"],
            )
            jobs.append(s.store.one("SELECT * FROM runs WHERE id=?", run))
        path = s.store.root / "hardware-runs" / uuid4().hex
        path.mkdir(parents=True, mode=0o700)
        (path / "plan.json").write_bytes(d.encode(plan))
        # No worker may touch the ports until all slots have durable reservations.
        s.db.commit()
        self.status = {}
        self.busy = True
        s.pool.submit(self.worker, plan, jobs, path, bundle, pin, images, protected)

    def progress(self, row, stage, percent, **values):
        with self.s.lock:
            item = self.status.setdefault(
                row["mac"], {"port": row["port"], "steps": []}
            )
            if not item["steps"] or item["steps"][-1] != stage:
                item["steps"].append(stage)
            item.update(stage=stage, percent=percent, **values)

    def camera(self, row):
        try:
            self.progress(row, "UVC", 10)
            result = hw.capture(
                row, lambda frame: self.progress(row, "UVC", 70, preview=frame)
            )
            self.progress(row, "CAMERA_OK", 100, metrics=result)
        except Exception as exc:  # noqa: BLE001 - contain optional device backend failures
            self.progress(row, reason(exc), 0, failed=True)
        finally:
            with self.s.lock:
                self.busy = False

    def worker(self, plan, jobs, path, bundle, pin, images, protected):
        rows = plan["rows"]
        manifest = bundle.chain[-1][1]
        trace = [{"app_port": r["port"]} for r in rows]
        results = ["GROUP_STOPPED"] * len(rows)

        def changed(index, event, values):
            i = index - 1
            if event == "ready":
                trace[i].update(
                    revision=values["revision"],
                    chip="esp32p4",
                    flash_bytes=usj.CAPACITY,
                )
            if event == "failed":
                error = values["detail"]
                results[i] = error if re.fullmatch("[A-Z_]+", error) else "FLASH_FAILED"
            phase = {
                "start": ("ROM", 22),
                "ready": ("PREFLIGHT", 28),
                "begin": ("WRITE", 35),
                "matched": ("READBACK", 70 if values.get("offset") == 65536 else 55),
                "protected_unchanged": ("PROTECTED_OK", 78),
                "verified": ("RESET", 82),
            }
            if event in phase:
                self.progress(rows[i], *phase[event])

        def verify(i):
            try:
                self.progress(rows[i], "APP", 85)
                app = hw.wait_for(rows[i])
                trace[i]["app_port"] = app["port"]
                self.progress(rows[i], "UVC", 90)
                metrics = hw.capture(
                    app, lambda frame: self.progress(rows[i], "UVC", 93, preview=frame)
                )
                self.progress(rows[i], "EV_MUX", 96, metrics=metrics)
                trace[i]["firmware_after"] = hw.inspect(self.cfg, app)
                require(trace[i]["firmware_after"] == pin["firmware"], "WRONG_FIRMWARE")
                results[i] = "PASS"
            except Exception as exc:  # noqa: BLE001
                results[i] = reason(exc)

        current = 0
        try:
            mounts = []
            for current, row in enumerate(rows):
                self.progress(row, "IDENTITY", 5)
                hw.check(row)
                trace[current]["firmware_before"] = hw.inspect(self.cfg, row)
                self.progress(row, "RESOURCES", 10)
                mounts.append(hw.resources(row, manifest["resources"], pin["standard"]))
            for current, row in enumerate(rows):
                self.progress(row, "UNMOUNT", 15)
                hw.unmount(row, mounts[current])
            slots = []
            for current, row in enumerate(rows):
                self.progress(row, "DOWNLOAD", 20)
                slot = hw.prepare_slot(self.cfg, row)
                usj.check_usb(slot)
                slots.append(slot)
                trace[current]["rom_port"] = slot.port
            job = usj.Job(
                d.digest(d.encode(plan)),
                tuple(slots),
                images,
                protected,
                tuple(manifest["revision"]),
                plan["target"],
                True,
            )
            if usj.execute(job, path, notify=changed):
                with ThreadPoolExecutor(max_workers=len(rows)) as pool:
                    list(pool.map(verify, range(len(rows))))
        except Exception as exc:  # noqa: BLE001 - always terminalize reservations
            results[current] = reason(exc)
        finally:
            s = self.s
            with s.lock, s.db:
                for i, row in enumerate(rows):
                    code = results[i]
                    self.progress(
                        row, code, 100 if code == "PASS" else 0, failed=code != "PASS"
                    )
                    state = self.status[row["mac"]]
                    trace[i]["stages"] = " > ".join(state["steps"])
                    s.db.execute(
                        "UPDATE observations SET firmware_before=? WHERE run=?",
                        (trace[i].get("firmware_before"), jobs[i]["id"]),
                    )
                    s.store.record_trace(jobs[i]["id"], trace[i])
                    s.store.finish(
                        jobs[i],
                        code,
                        json.dumps({"log": path.name, "uvc": state.get("metrics")}),
                    )
                self.busy = False
