"""Strict offline ESP-IDF build inputs and incremental package assembly."""

import hashlib
import json
import re
import struct
from pathlib import Path

from . import delivery as d

CHIPS = {
    "esp32": 0,
    "esp32s2": 2,
    "esp32c3": 5,
    "esp32s3": 9,
    "esp32c2": 12,
    "esp32c6": 13,
    "esp32h2": 16,
    "esp32p4": 18,
}
DEFAULT_TESTS = {"frames": 4, "changes": 2, "maxBytes": 49152}


def settings(values):
    d.require(
        isinstance(values, dict)
        and set(values) == set(DEFAULT_TESTS)
        and all(type(n) is int for n in values.values())
        and 4 <= values["frames"] <= 60
        and 1 <= values["changes"] < values["frames"]
        and 1024 <= values["maxBytes"] <= 49152,
        "INVALID_TESTS",
    )
    return values


def image(raw, chip, firmware=None):
    d.require(
        len(raw) >= 80
        and raw[0] == 233
        and raw[23] == 1
        and chip in CHIPS
        and int.from_bytes(raw[12:14], "little") == CHIPS[chip],
        "IMAGE_CHIP",
    )
    d.require(hashlib.sha256(raw[:-32]).digest() == raw[-32:], "IMAGE_DIGEST")
    d.require(1 <= raw[1] <= 16, "IMAGE_SEGMENT")
    cursor = 24
    checksum = 239
    for _ in range(raw[1]):
        d.require(cursor + 8 < len(raw) - 32, "IMAGE_SEGMENT")
        size = int.from_bytes(raw[cursor + 4 : cursor + 8], "little")
        cursor += 8
        d.require(0 < size < len(raw) - 32 - cursor, "IMAGE_SEGMENT")
        for b in raw[cursor : cursor + size]:
            checksum ^= b
        cursor += size
    d.require(
        (cursor // 16 + 1) * 16 == len(raw) - 32 and raw[-33] == checksum,
        "IMAGE_CHECKSUM",
    )
    if firmware:
        d.require(
            raw[32:36] == bytes.fromhex("3254cdab")
            and raw[48:80].split(b"\0")[0] == firmware["version"].encode()
            and raw[80:112].split(b"\0")[0] == firmware["project"].encode(),
            "APP_METADATA",
        )
    return struct.unpack_from("<HH", raw, 15)


def validate_layout(images, chip, capacity, project, version):
    start, boot = images["bootloader"]
    d.require(
        start == ({"esp32": 4096, "esp32s2": 4096, "esp32p4": 8192}.get(chip, 0)),
        "BOOT_OFFSET",
    )
    _, table = images["partition-table"]
    app_offset, app = images["app"]
    d.require(len(table) <= 4096 and len(table) % 32 == 0, "PARTITION_SIZE")
    ranges = []
    factory = []
    for pos in range(0, len(table), 32):
        row = table[pos : pos + 32]
        if row[:2] == b"\xeb\xeb":
            # IDF uses MD5 here as a file-format checksum.
            checksum = hashlib.md5(table[:pos]).digest()
            d.require(
                row[2:16] == b"\xff" * 14
                and row[16:] == checksum
                and all(b == 255 for b in table[pos + 32 :]),
                "PARTITION_CHECKSUM",
            )
            break
        magic, kind, subtype, address, size, _, flags = struct.unpack("<HBBII16sI", row)
        d.require(
            magic == 0x50AA
            and address >= 0x9000
            and address % 4096 == 0
            and size > 0
            and address + size <= capacity
            and flags == 0,
            "PARTITION_BOUNDS",
        )
        ranges.append((address, address + size))
        if kind == 0 and subtype == 0:
            factory.append((address, size))
    else:
        raise ValueError("PARTITION_CHECKSUM")
    ranges.sort()
    d.require(
        all(x[1] <= y[0] for x, y in zip(ranges, ranges[1:])), "PARTITION_OVERLAP"
    )
    d.require(
        len(factory) == 1 and factory[0][0] == app_offset and len(app) <= factory[0][1],
        "APP_PARTITION",
    )
    revisions = [
        image(boot, chip),
        image(app, chip, {"project": project, "version": version}),
    ]
    lo, hi = max(x[0] for x in revisions), min(x[1] for x in revisions)
    d.require(lo <= hi, "CHIP_REVISION")
    return [lo, hi]


def local(root, path):
    d.require(
        isinstance(path, str) and path and not Path(path).is_absolute(), "INVALID_PATH"
    )
    base = Path(root).resolve()
    file = (base / path).resolve()
    d.require(base in file.parents and file.is_file(), "INVALID_PATH")
    return d.read(file)


def resource_path(path):
    d.require(
        re.fullmatch(
            r"/flash/(?:[a-zA-Z0-9_-]+/){0,4}[a-zA-Z0-9_-]+\.(?:py|json|espdl|dat|pack|tflite)",
            path,
        ),
        "RESOURCE_PATH",
    )


def idf_files(root, cfg):
    args = json.loads(local(root, "flasher_args.json"), object_pairs_hook=d.unique)
    d.require(args["extra_esptool_args"]["chip"] == cfg["chip"], "BUILD_CHIP")
    size = args["flash_settings"]["flash_size"]
    d.require(
        re.fullmatch("[1-9][0-9]*MB", size)
        and int(size[:-2]) * 1048576 == cfg["capacity"],
        "BUILD_CAPACITY",
    )
    assigned = {int(k, 0): v for k, v in args["flash_files"].items()}
    d.require(len(assigned) == len(args["flash_files"]) == 3, "FLASH_MAP")
    images = {}
    for role in ("bootloader", "partition-table", "app"):
        spec = args[role]
        offset = int(spec["offset"], 0)
        d.require(assigned.pop(offset, None) == spec["file"], "FLASH_MAP")
        images[role] = (offset, local(root, spec["file"]))
    return images


def assemble(recipe, root, previous=None, selected_files=None):
    root = Path(root)
    cfg = recipe.copy()

    # File picker paths are explicit. Recipe paths stay within the recipe directory.
    def load(path):
        return d.read(path) if selected_files is not None else local(root, path)

    mode = cfg.pop("mode", "new")
    d.require(
        mode in ("new", "app", "resources", "repair")
        and (mode == "new") == (previous is None),
        "BASE_REQUIRED",
    )
    assets = {}
    images = {}
    checks = DEFAULT_TESTS
    if previous is not None:
        bundle = d.inspect(previous)
        info = bundle.preview()
        d.require(
            info["target"] == cfg.pop("baseTarget", None)
            and info["manifest"]["format"] == d.PACKAGE,
            "BASE_MISMATCH",
        )
        prior, files = d.read_zip(bundle.chain[-1][0])
        d.require(
            [cfg[k] for k in ("board", "chip", "project", "capacity")]
            == [prior[k] for k in ("board", "chip", "project", "flashBytes")],
            "WRONG_BOARD",
        )
        cfg.setdefault("ces", prior["adapter"] == "vision-simulation")
        images = {i["role"]: (i["offset"], files[i["path"]]) for i in prior["images"]}
        assets = {i["path"]: files[i["path"][1:]] for i in prior["resources"]}
        checks = prior["checks"]
        if mode == "resources":
            d.require(
                cfg.get("firmware", prior["firmware"]["version"])
                == prior["firmware"]["version"]
                and cfg.get("source", prior["firmware"]["sourceCommit"])
                == prior["firmware"]["sourceCommit"],
                "FIRMWARE_LOCK",
            )
            cfg.update(
                firmware=prior["firmware"]["version"],
                source=prior["firmware"]["sourceCommit"],
            )
    if "build" in cfg:
        d.require(mode in ("new", "repair"), "INVALID_MODE")
        images = idf_files(root / cfg.pop("build"), cfg)
    elif "images" in cfg:
        d.require(mode in ("new", "repair"), "INVALID_MODE")
        images = {
            role: (offset, load(path))
            for role, (offset, path) in cfg.pop("images").items()
        }
    elif "app" in cfg:
        d.require(mode == "app" and "app" in images, "APP_BASE")
        images["app"] = (images["app"][0], load(cfg.pop("app")))
    else:
        d.require(mode == "resources", "MISSING_IMAGES")
    updates = cfg.pop("resources", {}) if selected_files is None else selected_files
    d.require(not updates or mode != "app", "RESOURCE_LOCK")
    for path, file in updates.items():
        resource_path(path)
        assets[path] = load(file)
    if "checks" in cfg:
        checks = settings(
            json.loads(load(cfg.pop("checks")), object_pairs_hook=d.unique)
        )
    return d.pack(
        images=images,
        previous=previous,
        mode=mode,
        resources=assets,
        checks=checks,
        **cfg,
    )
