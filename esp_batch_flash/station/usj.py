"""Explicit Linux USJ or USB-OTG ROM pilot. Default: validate files only."""

import argparse
import json
import os
import re
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Barrier

from . import delivery as d
from .build import assemble
from .delivery import require

OFFSETS = {"bootloader": 0x2000, "partition-table": 0x8000, "app": 0x10000}
CAPACITY = 16 << 20


@dataclass(frozen=True)
class Slot:
    port: str
    topology: str
    mac: str
    otg: bool = False


@dataclass(frozen=True)
class Job:
    digest: str
    slots: tuple
    images: tuple
    protected: tuple
    revision: tuple
    target: str
    reset: bool


def identity(value):
    require(re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", value), "BAD_MAC")
    return value.replace(":", "").lower()


def protected_ranges(images):
    # validate_layout already checked the table checksum, flags, bounds and overlaps.
    protected = []
    factory = None
    for row in struct.iter_unpack("<HBBII16sI", images["partition-table"]):
        magic, kind, subtype, start, size, _, _ = row
        if magic == 0xEBEB:
            break
        if kind == 0:
            require(subtype == 0 and factory is None, "FACTORY_ONLY")
            factory = size
        else:
            require(kind == 1 and subtype != 0, "UNSUPPORTED_PARTITION")
            protected.append((start, size))
    require(protected and factory, "MISSING_PARTITIONS")
    for role, limit in zip(OFFSETS, (0x6000, 0x1000, factory)):
        require(0 < (len(images[role]) + 4095) // 4096 * 4096 <= limit, "ERASE_RANGE")
    return tuple(protected)


def prepare(path):
    raw = d.read(path)
    plan = json.loads(raw, object_pairs_hook=d.unique)
    otg = plan.get("profile") == "eq5m-otg-rom"
    require(
        set(plan) - ({"profile"} if otg else set())
        == {"slots", "delivery", "recipe", "sha256", "target", "reset"},
        "PLAN_FIELDS",
    )
    require(
        type(plan["reset"]) is bool and len(plan["slots"]) == (1 if otg else 2),
        "SLOT_COUNT",
    )
    slots = []
    for item in plan["slots"]:
        require(set(item) == {"port", "mac", "topology"}, "SLOT_FIELDS")
        require(re.fullmatch(r"/dev/ttyACM(?:0|[1-9][0-9]*)", item["port"]), "BAD_PORT")
        require(
            re.fullmatch(r"[0-9]+-[0-9]+(?:\.[0-9]+)*", item["topology"]),
            "BAD_TOPOLOGY",
        )
        slots.append(Slot(item["port"], item["topology"], identity(item["mac"]), otg))
    for field in ("port", "topology", "mac"):
        require(
            len({getattr(slot, field) for slot in slots}) == len(slots),
            "DUPLICATE_BINDING",
        )
    recipe = Path(plan["recipe"])
    require(
        recipe.is_absolute() and Path(plan["delivery"]).is_absolute(), "ABSOLUTE_PATHS"
    )
    payload = d.read(plan["delivery"])
    require(d.digest(payload) == plan["sha256"], "DELIVERY_PIN")
    bundle = d.inspect(payload)
    info = bundle.preview()
    require(info["target"] == plan["target"], "TARGET_PIN")
    target, m = bundle.chain[-1]
    require(
        len(bundle.chain) == 1
        and info["supported"]
        and m["mode"] == "new"
        and m["chip"] == "esp32p4"
        and m["board"] == ("EQUES_EQ5M" if otg else "ESP32_P4X_EYE")
        and m["flashBytes"] == CAPACITY,
        "PILOT_BOARD",
    )
    require({i["role"]: i["offset"] for i in m["images"]} == OFFSETS, "THREE_IMAGES")
    cfg = json.loads(d.read(recipe), object_pairs_hook=d.unique)
    require("images" in cfg and "build" not in cfg, "RAW_IMAGES_REQUIRED")
    require(assemble(cfg, recipe.parent) == payload, "SOURCE_MISMATCH")
    _, files = d.read_zip(target)
    images = {i["role"]: files[i["path"]] for i in m["images"]}
    return Job(
        d.digest(raw),
        tuple(slots),
        tuple((pos, images[k]) for k, pos in OFFSETS.items()),
        protected_ranges(images),
        tuple(m["revision"]),
        info["target"],
        plan["reset"],
    )


def check_usb(slot):
    # No scan or port fallback. Check the exact Linux USB parent before any reset.
    port = Path(slot.port)
    require(port.is_char_device() and not port.is_symlink(), "PORT_NODE")
    usb = (Path("/sys/class/tty") / port.name / "device").resolve(strict=True).parent
    require(usb.name == slot.topology, "USB_TOPOLOGY")
    require(
        (usb / "idVendor").read_text().strip() == "303a"
        and (usb / "idProduct").read_text().strip() == ("0012" if slot.otg else "1001"),
        "WRONG_USB_MODE",
    )
    require(identity((usb / "serial").read_text().strip()) == slot.mac, "USB_SERIAL")


@contextmanager
def connect(slot):
    import esptool
    from esptool.targets.esp32p4 import ESP32P4ROM

    require(esptool.__version__ == "5.7.0", "ESPTOOL_VERSION")
    check_usb(slot)
    with ESP32P4ROM(slot.port, baud=115200) as rom:
        check_usb(slot)
        # Use the IDs read from the bound sysfs node, avoiding global enumeration.
        rom.cache.update(usb_vid=0x303A, usb_pid=0x12 if slot.otg else 0x1001)
        rom.connect(mode="no-reset" if slot.otg else "usb-reset", attempts=1)
        require(
            rom.get_chip_id() == 18
            and (rom.uses_usb_otg() if slot.otg else rom.uses_usb_jtag_serial()),
            "CHIP",
        )
        require(
            not rom.secure_download_mode
            and not rom.get_secure_boot_enabled()
            and not rom.get_flash_encryption_enabled(),
            "PROTECTED_CHIP",
        )
        require(bytes(rom.read_mac()).hex() == slot.mac, "ROM_MAC")
        stub = esptool.run_stub(rom)
        require(stub.IS_STUB and stub.serial_port == slot.port, "STUB")
        stub.WRITE_FLASH_ATTEMPTS = 1  # no automatic reopen on port reuse
        esptool.attach_flash(stub)
        require(esptool.detect_flash_size(stub) == "16MB", "FLASH_SIZE")
        yield esptool, stub


def execute(job, path, adapter=connect, notify=None):
    require(1 <= len(job.slots) <= 8, "SLOT_COUNT")
    gate = Barrier(len(job.slots), timeout=180)

    def worker(index, slot):
        stage = "open"

        def log(event, **values):
            with (path / f"{index}.jsonl").open("a", encoding="utf8") as stream:
                print(
                    json.dumps(
                        dict(time=time.time(), stage=stage, event=event, **values)
                    ),
                    file=stream,
                )
                stream.flush()
                os.fsync(stream.fileno())
            if notify:
                notify(index, event, values)

        try:
            log(
                "start",
                plan=job.digest,
                target=job.target,
                port=slot.port,
                topology=slot.topology,
            )
            with adapter(slot) as (api, esp):
                stage = "preflight"
                rev = esp.get_chip_revision()
                require(job.revision[0] <= rev <= job.revision[1], "CHIP_REVISION")

                def read(address, data):
                    return api.read_flash(esp, address, len(data), no_progress=True)

                def fingerprints():
                    result = tuple(
                        esp.flash_md5sum(addr, size) for addr, size in job.protected
                    )
                    require(
                        all(
                            isinstance(x, str) and re.fullmatch("[0-9a-fA-F]{32}", x)
                            for x in result
                        ),
                        "DATA_CHECKSUM",
                    )
                    return result

                table = job.images[1]
                require(read(*table) == table[1], "CURRENT_TABLE")
                before = fingerprints()
                require(bytes(esp.read_mac()).hex() == slot.mac, "STUB_MAC")
                log("ready", revision=rev, protected=job.protected)
                gate.wait()
                stage = "write"
                log("begin")
                api.write_flash(
                    esp,
                    list(job.images),
                    flash_freq="keep",
                    flash_mode="keep",
                    flash_size="keep",
                    erase_all=False,
                    force=False,
                    no_progress=True,
                )
                stage = "verify"
                for address, data in job.images:
                    require(read(address, data) == data, "READBACK")
                    log(
                        "matched",
                        offset=address,
                        bytes=len(data),
                        sha256=d.digest(data),
                    )
                require(fingerprints() == before, "DATA_CHANGED")
                log("protected_unchanged")
                gate.wait()
                if job.reset:
                    stage = "reset"
                    esp.hard_reset()
            stage = "closed"
            log("verified", reset=job.reset)
            return True
        except Exception as exc:  # noqa: BLE001 - any driver failure must break both gates
            gate.abort()
            log("failed", error=type(exc).__name__, detail=str(exc)[:500])
            return False

    with ThreadPoolExecutor(max_workers=len(job.slots)) as pool:
        results = list(pool.map(worker, range(1, len(job.slots) + 1), job.slots))
    return all(results)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--execute", metavar="PLAN_SHA256")
    parser.add_argument("--logs", type=Path)
    args = parser.parse_args(argv)
    job = prepare(args.plan)
    print(
        json.dumps(
            {
                "plan": job.digest,
                "target": job.target,
                "revision": job.revision,
                "protected": job.protected,
                "reset": job.reset,
                "images": [[a, len(b), d.digest(b)] for a, b in job.images],
            }
        ),
        flush=True,
    )
    if args.execute is None:
        print("OFFLINE_VALIDATED")
        return 0
    require(
        args.execute == job.digest and args.logs and args.logs.is_absolute(),
        "PLAN_PIN_OR_LOGS",
    )
    os.umask(0o077)
    run = args.logs / job.digest
    run.mkdir(mode=0o700)
    print(run, flush=True)
    for slot in job.slots:
        check_usb(slot)
    success = execute(job, run)
    print(
        ("VERIFIED" if len(job.slots) == 1 else "BOTH_VERIFIED")
        if success
        else "FAILED_CHECK_LOGS"
    )
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
