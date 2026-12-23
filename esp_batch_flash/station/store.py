"""One local coordinator owns the archive. State changes commit before dispatch."""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .delivery import digest, inspect, require

SCHEMA = """
CREATE TABLE IF NOT EXISTS packages(
 target TEXT PRIMARY KEY, digest TEXT UNIQUE, board TEXT, project TEXT,
 version TEXT, approved INTEGER DEFAULT 0, raw BLOB, UNIQUE(board,project,version));
CREATE TABLE IF NOT EXISTS selections(
 board TEXT, project TEXT, target TEXT, PRIMARY KEY(board,project));
CREATE TABLE IF NOT EXISTS lots(
 lot TEXT PRIMARY KEY, target TEXT, digest TEXT, version TEXT, board TEXT,
 goal INTEGER, cap INTEGER, closed INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS hardware_lots(lot TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS pilots(lot TEXT PRIMARY KEY,mac TEXT);
CREATE TABLE IF NOT EXISTS units(mac TEXT PRIMARY KEY, sn TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS runs(
 id INTEGER PRIMARY KEY, lot TEXT, slot TEXT, mac TEXT, sn TEXT, operator TEXT,
 start TEXT, end TEXT, code TEXT, retry_of INTEGER);
CREATE INDEX IF NOT EXISTS by_unit ON runs(mac,id);
CREATE INDEX IF NOT EXISTS by_lot ON runs(lot,code);
CREATE UNIQUE INDEX IF NOT EXISTS passed ON runs(lot,mac) WHERE code='PASS';
CREATE TABLE IF NOT EXISTS observations(
 run INTEGER PRIMARY KEY,topology TEXT,rom_port TEXT,app_port TEXT,firmware_before TEXT,
 firmware_target TEXT,firmware_after TEXT,chip TEXT,revision INTEGER,flash_bytes INTEGER,
 psram_bytes INTEGER,tests TEXT,stages TEXT);
CREATE TABLE IF NOT EXISTS issues(
 run INTEGER PRIMARY KEY, mac TEXT, state TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY, time TEXT, lot TEXT, slot TEXT, mac TEXT, sn TEXT,
 operator TEXT, code TEXT, run INTEGER, detail TEXT);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.guard = sqlite3.connect(str(self.root / "owner.db"), timeout=0)
        try:
            self.guard.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            self.guard.close()
            raise ValueError("WORKSPACE_BUSY") from exc
        self.db = sqlite3.connect(
            str(self.root / "archive.db"), check_same_thread=False
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")
        with self.db:
            for row in self.rows("SELECT * FROM runs WHERE code='RUNNING'"):
                self.finish(row, "INTERRUPTED")

    def rows(self, sql, args=()):
        return [dict(row) for row in self.db.execute(sql, args)]

    def one(self, sql, *args):
        return next(iter(self.rows(sql, args)), None)

    def event(
        self, code, operator, lot="", slot="", mac="", sn="", run=None, detail=""
    ):
        self.db.execute(
            "INSERT INTO events VALUES(NULL,?,?,?,?,?,?,?,?,?)",
            (now(), lot, slot, mac, sn, operator, code, run, detail),
        )

    def reserve_trace(self, run, topology, bundle):
        _, manifest = bundle.chain[-1]
        previous = (
            bundle.chain[-2][1]["firmware"]["version"]
            if len(bundle.chain) > 1
            else "blank"
        )
        tests = ["identity", "readback", "enumeration"]
        if manifest["resources"]:
            tests.append("resources")
        if manifest["adapter"] == "vision-simulation":
            tests.extend(["PSRAM", "sensor", "EV-MUX", "Mikan", "MJPEG"])
        self.db.execute(
            """INSERT INTO observations(run,topology,firmware_before,firmware_target,tests)
                         VALUES(?,?,?,?,?)""",
            (
                run,
                topology,
                previous,
                manifest["firmware"]["version"],
                ", ".join(tests),
            ),
        )

    def record_trace(self, run, trace):
        # Explicit columns keep preview pixels out of storage and exports.
        fields = (
            "rom_port",
            "app_port",
            "firmware_after",
            "chip",
            "revision",
            "flash_bytes",
            "psram_bytes",
            "stages",
        )
        self.db.execute(
            """UPDATE observations SET rom_port=?,app_port=?,firmware_after=?,chip=?,
                        revision=?,flash_bytes=?,psram_bytes=?,stages=? WHERE run=?""",
            [trace.get(k) for k in fields] + [run],
        )

    def finish(self, row, code, detail=""):
        self.db.execute(
            "UPDATE runs SET code=?,end=? WHERE id=?", (code, now(), row["id"])
        )
        if row["retry_of"]:
            self.db.execute(
                "UPDATE issues SET state=? WHERE run=?",
                ("RESOLVED" if code == "PASS" else "RETRIED", row["retry_of"]),
            )
        if code != "PASS":
            self.db.execute(
                "INSERT INTO issues VALUES(?,?,'HOLD','')", (row["id"], row["mac"])
            )
        self.event(
            code,
            row["operator"],
            row["lot"],
            row["slot"],
            row["mac"],
            row["sn"],
            row["id"],
            detail,
        )

    def register(self, raw, expected):
        require(digest(raw) == expected, "PREVIEW_CHANGED")
        info = inspect(raw).preview()
        m = info["manifest"]
        existing = self.one(
            "SELECT digest FROM packages WHERE target=?", info["target"]
        )
        if existing:
            require(existing["digest"] == expected, "TARGET_CONFLICT")
        else:
            try:
                self.db.execute(
                    "INSERT INTO packages(target,digest,board,project,version,raw) VALUES(?,?,?,?,?,?)",
                    (
                        info["target"],
                        expected,
                        m["board"],
                        m.get("project", "esp-vision"),
                        info["version"],
                        raw,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("VERSION_CONFLICT") from exc
        return info

    def load(self, target):
        row = self.one("SELECT * FROM packages WHERE target=?", target)
        require(row, "UNKNOWN_PACKAGE")
        delivery = inspect(row["raw"])
        info = delivery.preview()
        require(
            info["target"] == target and info["digest"] == row["digest"],
            "STORAGE_MISMATCH",
        )
        return row, delivery

    def stats(self, lot):
        counts = self.one(
            """SELECT count(*) attempts, count(distinct mac) devices,
          count(case when code='RUNNING' then 1 end) active,
          count(case when code='PASS' then 1 end) passed,
          count(case when code not in ('RUNNING','PASS') then 1 end) failed,
          count(case when retry_of is not null then 1 end) retries
          FROM runs WHERE lot=?""",
            lot,
        )
        counts.update(
            self.one(
                """SELECT count(case when state='HOLD' then 1 end) unresolved,
          count(case when state='REWORK' then 1 end) rework,
          count(case when state='SCRAP' then 1 end) scrap
          FROM issues JOIN runs ON runs.id=issues.run WHERE lot=?""",
                lot,
            )
        )
        counts["shippable"] = self.one(
            """SELECT count(*) AS n FROM runs r
          WHERE lot=? AND code='PASS' AND NOT EXISTS
          (SELECT 1 FROM issues i JOIN runs q ON q.id=i.run WHERE i.mac=r.mac AND i.state IN ('HOLD','SCRAP','REWORK') AND (q.lot IN (SELECT lot FROM hardware_lots))=(r.lot IN (SELECT lot FROM hardware_lots)))""",
            lot,
        )["n"]
        return counts

    def snapshot(self):
        from uuid import uuid4

        path = self.root / f"snapshot-{uuid4().hex}.db"
        backup = sqlite3.connect(str(path))
        try:
            self.db.backup(backup)
        finally:
            backup.close()
        return str(path)

    def history(self, lot="", query="", offset=0, limit=None):
        runs = self.rows(
            """SELECT r.*,CASE WHEN l.lot IN (SELECT lot FROM hardware_lots) THEN 'USB' ELSE 'SIM' END AS mode,l.version,l.target,l.digest,i.state,i.note,l.board,
          o.topology,o.rom_port,o.app_port,o.firmware_before,o.firmware_target,o.firmware_after,
          o.chip,o.revision,o.flash_bytes,o.psram_bytes,o.tests,o.stages
          FROM runs r JOIN lots l ON r.lot=l.lot LEFT JOIN issues i ON i.run=r.id LEFT JOIN observations o ON o.run=r.id
          WHERE (?='' OR r.lot=?) ORDER BY r.id DESC""",
            (lot, lot),
        )
        events = self.rows(
            "SELECT * FROM events WHERE ?='' OR lot=? ORDER BY id DESC", (lot, lot)
        )

        def matches(row):
            return any(query.lower() in str(v).lower() for v in row.values())

        def page(items):
            filtered = list(filter(matches, items))
            return filtered[offset : None if limit is None else offset + limit]

        return {"runs": page(runs), "events": page(events)}

    def close(self):
        self.db.close()
        self.guard.close()
