"""Serialized admission and durable reservations, with independent simulation workers."""

import hmac
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import credentials, delivery, report, review
from .delivery import label, require
from .fixture import Fixture
from .live import Live
from .simulation import VISION_FAULTS, simulate
from .store import Store, now

LIVE = {"clear_preview", "usb_scan", "live_plan", "live_start", "camera"}
ADMIN = LIVE | {
    "import",
    "approve",
    "select",
    "create",
    "resolve",
    "close_lot",
    "export_package",
    "snapshot",
    "preview",
    "legacy_check",
    "pilot",
}
OPERATOR = {
    "state",
    "compare",
    "arm",
    "pause",
    "insert",
    "remove",
    "retry",
    "history",
    "report",
    "csv",
    "hold",
    "flag",
    "disconnect",
    "login",
    "logout",
}
FAULTS = (
    "none",
    "verify",
    "timeout",
    "identity",
    "protected",
    "occupied",
    "ambiguous",
    "moved",
) + VISION_FAULTS


class Station:
    def __init__(self, root, admin_key=None, parallel=8, delay=2.0, fixture=None):
        require(1 <= parallel <= 8)
        self.fixture = fixture or Fixture()
        self.store = Store(root)
        self.db = self.store.db
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=parallel)
        self.parallel = parallel
        self.delay = delay
        self.live = Live(self)
        self.key = admin_key
        self.admin = False
        self.operator = "operator"
        self.lot = None
        self.package = None
        self.armed = False
        self.slots = {f"S{i}": None for i in range(1, 9)}
        self.running = {}
        self.unknown = set()
        # A new workspace has exactly one authorized, synthetic demo order.
        if not self.store.one("SELECT lot FROM lots LIMIT 1"):
            with self.db:
                raw = delivery.example()
                info = self.store.register(raw, delivery.digest(raw))
                target = info["target"]
                self.approve(target)
                self.select(target)
                self.create("DEMO", target, 8, 16)

    def approve(self, target):
        _, bundle = self.store.load(target)
        require(bundle.preview()["supported"], "ADAPTER_UNAVAILABLE")
        self.db.execute("UPDATE packages SET approved=1 WHERE target=?", (target,))

    def select(self, target):
        row, _ = self.store.load(target)
        require(row["approved"], "NOT_APPROVED")
        self.db.execute(
            "INSERT OR REPLACE INTO selections VALUES(?,?,?)",
            (row["board"], row["project"], target),
        )

    def create(self, lot, target, goal, cap):
        label(lot)
        require(
            type(goal) is int and type(cap) is int and 1 <= goal <= cap <= 1000000,
            "BAD_LIMIT",
        )
        row, _ = self.store.load(target)
        require(
            row["approved"]
            and self.store.one("SELECT * FROM selections WHERE target=?", target),
            "NOT_SELECTED",
        )
        require(
            not self.store.one("SELECT lot FROM lots WHERE lot=?", lot), "LOT_EXISTS"
        )
        self.db.execute(
            "INSERT INTO lots VALUES(?,?,?,?,?,?,?,0)",
            (lot, target, row["digest"], row["version"], row["board"], goal, cap),
        )

    def pilot(self, lot, target, mac):
        label(lot)
        require(re.fullmatch("[0-9A-Fa-f]{12}", mac), "BAD_MAC")
        row, bundle = self.store.load(target)
        require(bundle.preview()["supported"], "ADAPTER_UNAVAILABLE")
        require(
            not self.store.one("SELECT lot FROM lots WHERE lot=?", lot), "LOT_EXISTS"
        )
        self.db.execute(
            "INSERT INTO lots VALUES(?,?,?,?,?,1,1,0)",
            (lot, target, row["digest"], row["version"], row["board"]),
        )
        self.db.execute("INSERT INTO pilots VALUES(?,?)", (lot, mac.upper()))

    def arm(self, lot, operator):
        label(operator)
        require(not self.live.busy and not self.running and not self.armed, "BUSY")
        require(
            not self.store.one("SELECT lot FROM hardware_lots WHERE lot=?", lot),
            "LIVE_ONLY",
        )
        order = self.store.one("SELECT * FROM lots WHERE lot=? AND closed=0", lot)
        require(order, "UNKNOWN_LOT")
        row, bundle = self.store.load(order["target"])
        pilot = self.store.one("SELECT mac FROM pilots WHERE lot=?", lot)
        order["pilot"] = pilot["mac"] if pilot else ""
        require(
            (row["approved"] or pilot)
            and row["digest"] == order["digest"]
            and bundle.preview()["supported"],
            "NOT_APPROVED",
        )
        if self.lot != order:
            require(not any(self.slots.values()), "CLEAR_SLOTS")
        self.lot = order
        self.package = bundle
        self.operator = operator
        self.armed = True

    def state(self):
        return {
            "admin": self.admin,
            "live": self.live.state(),
            "live_lots": self.store.rows(
                "SELECT * FROM lots JOIN hardware_lots USING(lot) WHERE closed=0"
            ),
            "armed": self.armed,
            "lot": self.lot,
            "operator": self.operator,
            "stats": self.store.stats(self.lot["lot"]) if self.lot else {},
            "slots": {
                k: ({a: b for a, b in v.items() if a != "stop"} if v else None)
                for k, v in self.slots.items()
            },
            "lots": self.store.rows(
                "SELECT * FROM lots WHERE lot NOT IN (SELECT lot FROM hardware_lots) ORDER BY rowid DESC"
            ),
            "packages": self.store.rows("""SELECT p.target,digest,p.board,p.project,version,approved,
              s.target IS NOT NULL AS current FROM packages p LEFT JOIN selections s ON p.target=s.target
              ORDER BY p.rowid DESC"""),
        }

    def execute(self, op, **args):
        with self.lock:
            try:
                with self.db:
                    require(op in ADMIN | OPERATOR, "UNKNOWN_COMMAND")
                    require(op not in ADMIN or self.admin, "FORBIDDEN")
                    result = self._command(op, args)
                    if (
                        op in ADMIN and op not in {"usb_scan", "clear_preview"}
                    ) or op in {
                        "arm",
                        "pause",
                        "login",
                        "logout",
                        "disconnect",
                    }:
                        detail = {
                            k: v
                            for k, v in args.items()
                            if k
                            in (
                                "target",
                                "goal",
                                "cap",
                                "run",
                                "state",
                                "note",
                                "digest",
                                "mac",
                            )
                        }
                        self.store.event(
                            op.upper(),
                            self.operator,
                            args.get("lot", self.current),
                            detail=json.dumps(detail),
                        )
                self.schedule()
                return result
            except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else "BAD_REQUEST"
                if not re.fullmatch("[A-Z_]+", reason):
                    reason = "BAD_REQUEST"
                with self.db:
                    self.store.event(
                        reason, self.operator, self.current, detail=str(op)[:48]
                    )
                raise ValueError(reason) from exc

    @property
    def current(self):
        return self.lot["lot"] if self.lot else ""

    def _command(self, op, args):
        if op in LIVE:
            return self.live.command(op, args)
        if op == "state":
            return self.state()
        if op in {"preview", "compare"}:
            if op == "preview":
                bundle = delivery.inspect(delivery.read(args["path"]))
            else:
                _, bundle = self.store.load(args["target"])
            info = bundle.preview()
            m = info["manifest"]
            selected = self.store.one(
                "SELECT target FROM selections WHERE board=? AND project=?",
                m["board"],
                m.get("project", "esp-vision"),
            )
            current = self.store.load(selected["target"])[1] if selected else None
            info["diff"] = review.compare(bundle, current)
            return info
        if op == "legacy_check":
            row, _ = self.store.load(args["target"])
            return review.legacy_check(
                row["raw"], args["digest"], args["target"], args["board"]
            )
        if op == "login":
            require(
                (
                    hmac.compare_digest(self.key.encode(), args["key"].encode())
                    if self.key
                    else credentials.valid(self.store.root, args["key"])
                ),
                "FORBIDDEN",
            )
            self.admin = True
        elif op in ("logout", "disconnect"):
            self.live.pending = None
            if not self.live.busy:
                self.live.status = {}
            self.admin = False
            self.armed = False
        elif op == "pause":
            self.armed = False
        elif op == "import":
            return self.store.register(delivery.read(args["path"]), args["digest"])
        elif op == "export_package":
            row, _ = self.store.load(args["target"])
            with Path(args["path"]).open("xb") as f:
                f.write(row["raw"])
            return row["digest"]
        elif op == "snapshot":
            return self.store.snapshot()
        elif op in ("report", "csv"):
            require(
                self.store.one("SELECT lot FROM lots WHERE lot=?", args["lot"]),
                "UNKNOWN_LOT",
            )
            if op == "csv":
                return report.csv_export(self.store, args["lot"], args.get("query", ""))
            return report.export(self.store, args["lot"])
        elif op == "history":
            return self.store.history(**args)
        elif op == "close_lot":
            lot = args["lot"]
            require(not self.live.busy, "BUSY")
            if self.store.one("SELECT lot FROM hardware_lots WHERE lot=?", lot):
                stats = self.store.stats(lot)
                require(
                    not stats["unresolved"] and not stats["rework"], "PENDING_ISSUES"
                )
            require(not (lot == self.current and (self.running or self.armed)), "BUSY")
            require(
                self.db.execute(
                    "UPDATE lots SET closed=1 WHERE lot=? AND closed=0", (lot,)
                ).rowcount,
                "UNKNOWN_LOT",
            )
            return self.store.stats(lot)
        elif op == "hold":
            self.hold(**args)
        elif op == "flag":
            self.flag(**args)
        elif op == "resolve":
            self.resolve(**args)
        elif op in {
            "approve",
            "select",
            "create",
            "pilot",
            "arm",
            "insert",
            "remove",
            "retry",
        }:
            getattr(self, op)(**args)
        else:
            raise ValueError("UNKNOWN_COMMAND")

    def flag(self, run, note):
        require(
            isinstance(note, str)
            and note.strip()
            and len(note) <= 500
            and note.isprintable(),
            "BAD_NOTE",
        )
        row = self.store.one("SELECT * FROM runs WHERE id=?", run)
        require(row, "UNKNOWN_RUN")
        self.store.event(
            "NOTE",
            self.operator,
            row["lot"],
            row["slot"],
            row["mac"],
            row["sn"],
            run,
            note,
        )

    def hold(self, run, note):
        row = self.store.one("SELECT * FROM runs WHERE id=? AND code='PASS'", run)
        require(
            row and not self.store.one("SELECT * FROM issues WHERE run=?", run),
            "INVALID_HOLD",
        )
        self.flag(run, note)
        self.db.execute(
            "INSERT INTO issues VALUES(?,?,'HOLD',?)", (run, row["mac"], note)
        )

    def resolve(self, run, state, note):
        row = self.store.one("SELECT * FROM runs WHERE id=?", run)
        require(
            row
            and state
            in (
                ("RELEASED", "SCRAP") if row["code"] == "PASS" else ("REWORK", "SCRAP")
            ),
            "BAD_STATE",
        )
        require(
            self.store.one("SELECT * FROM issues WHERE run=? AND state='HOLD'", run),
            "NOT_ON_HOLD",
        )
        self.flag(run, note)
        self.db.execute(
            "UPDATE issues SET state=?,note=? WHERE run=?", (state, note, run)
        )

    def insert(self, slot, mac, board, sn="", fault="none"):
        require(self.armed, "PAUSED")
        require(
            isinstance(mac, str)
            and re.fullmatch(
                r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}|[0-9A-Fa-f]{12}", mac
            ),
            "BAD_MAC",
        )
        mac = mac.replace(":", "").upper()
        label(board)
        if sn != "":
            sn = label(sn).upper()
        require(
            fault in FAULTS
            and (
                fault not in VISION_FAULTS
                or self.package.preview()["adapter"] == "vision-simulation"
            ),
            "BAD_FAULT",
        )
        label(slot)
        if slot not in self.slots:
            if slot in self.unknown:
                return
            self.unknown.add(slot)
            self.store.event(
                "UNKNOWN_SLOT", self.operator, self.current, str(slot)[:32], mac, sn
            )
            return
        old = self.slots[slot]
        if old:
            require(
                old["mac"] == mac and old["board"] == board and old["sn"] == sn,
                "SLOT_OCCUPIED",
            )
            return
        item = {
            "mac": mac,
            "sn": sn,
            "board": board,
            "fault": fault,
            "code": "QUEUED",
            "retry": None,
        }
        self.slots[slot] = item
        if self.lot["pilot"] and mac != self.lot["pilot"]:
            self.block(slot, "NOT_PILOT")
        elif board != self.lot["board"]:
            self.block(slot, "WRONG_BOARD")
        elif any(
            other != slot and v and v["mac"] == mac for other, v in self.slots.items()
        ) or any(r["mac"] == mac for r in self.running.values()):
            self.block(slot, "DUPLICATE_MAC")

    def block(self, slot, reason):
        item = self.slots[slot]
        item["code"] = reason
        self.store.event(
            reason, self.operator, self.current, slot, item["mac"], item["sn"]
        )

    def remove(self, slot):
        if slot in self.unknown:
            self.unknown.remove(slot)
            return
        require(slot in self.slots, "UNKNOWN_SLOT")
        item = self.slots[slot]
        if item:
            if item["code"] == "RUNNING":
                item["stop"].set()
            self.slots[slot] = None

    def retry(self, slot, mac, run):
        item = self.slots[slot]
        require(
            self.armed
            and item
            and item["mac"] == mac
            and item["code"] not in ("PASS", "RUNNING"),
            "INVALID_RETRY",
        )
        last = self.store.one(
            "SELECT * FROM runs WHERE mac=? AND lot NOT IN (SELECT lot FROM hardware_lots) ORDER BY id DESC LIMIT 1",
            mac,
        )
        require(
            last
            and last["id"] == run
            and last["lot"] == self.current
            and last["sn"] == item["sn"],
            "INVALID_RETRY",
        )
        require(
            self.store.one(
                "SELECT run FROM issues WHERE run=? AND state='REWORK'", run
            ),
            "NOT_RELEASED",
        )
        require(
            item["board"] == self.lot["board"]
            and not any(
                k != slot and v and v["mac"] == mac for k, v in self.slots.items()
            ),
            "AMBIGUOUS",
        )
        item.update(code="QUEUED", fault="none", retry=run)

    def gate(self, item):
        mac, sn = item["mac"], item["sn"]
        if self.lot["pilot"] and mac != self.lot["pilot"]:
            return "NOT_PILOT"
        if self.store.one(
            "SELECT i.* FROM issues i JOIN runs r ON r.id=i.run WHERE r.mac=? AND i.state IN ('HOLD','SCRAP') AND r.lot NOT IN (SELECT lot FROM hardware_lots)",
            mac,
        ):
            return "QUARANTINE"
        bound = self.store.one("SELECT sn FROM units WHERE mac=?", mac)
        if (bound and (bound["sn"] or "") != sn) or (
            sn and self.store.one("SELECT * FROM units WHERE sn=? AND mac!=?", sn, mac)
        ):
            return "SN_CONFLICT"
        if self.store.one(
            "SELECT id FROM runs WHERE mac=? AND code='PASS' AND lot=?",
            mac,
            self.current,
        ):
            return "ALREADY_PASSED"
        prior = self.store.one(
            "SELECT id,lot,code FROM runs WHERE mac=? AND lot NOT IN (SELECT lot FROM hardware_lots) ORDER BY id DESC LIMIT 1",
            mac,
        )
        if prior and prior["code"] != "PASS" and prior["id"] != item["retry"]:
            return "RETRY_REQUIRED"
        installed = self.store.one(
            """SELECT target FROM runs JOIN lots USING(lot)
            WHERE mac=? AND code='PASS' AND lot NOT IN (SELECT lot FROM hardware_lots) ORDER BY id DESC LIMIT 1""",
            mac,
        )
        if installed and installed["target"] == self.lot["target"]:
            return "ALREADY_PASSED"
        expected = self.package.chain[-1][1]["base"]
        if expected != (installed and installed["target"]):
            return "BASE_MISMATCH"

    def schedule(self):
        # Called only under lock. Committed RUNNING rows reserve both quotas.
        if not self.armed:
            return
        for slot, item in self.slots.items():
            if not item or item["code"] != "QUEUED" or slot in self.running:
                continue
            with self.db:
                reason = self.gate(item)
                stats = self.store.stats(self.current)
                if (
                    reason
                    or stats["attempts"] >= self.lot["cap"]
                    or stats["passed"] >= self.lot["goal"]
                ):
                    self.block(
                        slot,
                        reason
                        or (
                            "HARD_LIMIT"
                            if stats["attempts"] >= self.lot["cap"]
                            else "GOAL_REACHED"
                        ),
                    )
                    continue
                if (
                    len(self.running) >= self.parallel
                    or stats["passed"] + stats["active"] >= self.lot["goal"]
                ):
                    continue
                mac, sn = item["mac"], item["sn"]
                try:
                    binding = self.fixture.bind(
                        slot, mac, self.package.chain[-1][1], item["fault"]
                    )
                except ValueError as exc:
                    self.block(slot, str(exc))
                    continue
                self.db.execute(
                    "INSERT OR IGNORE INTO units VALUES(?,?)", (mac, sn or None)
                )
                run = self.db.execute(
                    "INSERT INTO runs VALUES(NULL,?,?,?,?,?,?,NULL,'RUNNING',?)",
                    (self.current, slot, mac, sn, self.operator, now(), item["retry"]),
                ).lastrowid
                self.store.event(
                    "RUNNING", self.operator, self.current, slot, mac, sn, run
                )
                self.store.reserve_trace(run, binding.topology, self.package)
                row = self.store.one("SELECT * FROM runs WHERE id=?", run)
            self.running[slot] = row
            item.update(
                code="RUNNING",
                run=run,
                stop=threading.Event(),
                stage="reserved",
                percent=0,
                preview=None,
            )
            self.pool.submit(self.worker, slot, item, self.package, binding)

    def worker(self, slot, item, package, binding):
        trace = {}
        steps = []

        def progress(stage, percent, preview=None, **observation):
            with self.lock:
                require(not item["stop"].is_set(), "DETACHED")
                trace.update(observation)
                if not steps or steps[-1] != stage:
                    steps.append(stage)
                item.update(stage=stage, percent=percent)
                if preview is not None:
                    item["preview"] = preview

        try:
            code, metrics = simulate(
                package,
                item["mac"],
                item["fault"],
                item["stop"],
                self.delay,
                progress,
                binding,
            )
        except ValueError as exc:
            code, metrics = str(exc), {}
        except Exception:  # noqa: BLE001 - unexpected worker failures must close the reservation
            code, metrics = "ERROR", {}
        with self.lock:
            if item["stop"].is_set():
                code = "DETACHED"
            with self.db:
                trace["stages"] = " > ".join(steps + [code])
                self.store.record_trace(item["run"], trace)
                self.store.finish(self.running[slot], code, json.dumps(metrics))
            if code == "PASS":
                item.update(percent=100, stage="done")
            item["code"] = code
            del self.running[slot]
            self.schedule()

    def close(self):
        with self.lock:
            self.armed = False
        self.pool.shutdown(wait=True)
        self.store.close()
