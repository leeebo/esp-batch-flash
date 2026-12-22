"""Data-only delivery reader. Never extract a member or import code from a ZIP."""

import hashlib
import io
import json
import re
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

from . import vision

PACKAGE = "esp-batch-flash.package/1"
DELIVERY = "esp-batch-flash.delivery/1"
LIMIT = 128 * 1024 * 1024
SIZES = {
    "bootloader": (0, 0x1000, 0x2000),
    "partition-table": (0x8000,),
    "app": (0x10000,),
    "merged": (0,),
}


def require(ok, message="INVALID_PACKAGE"):
    if not ok:
        raise ValueError(message)


def label(value):
    require(
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,95}", value),
        "INVALID_NAME",
    )
    return value


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(data):
    return (
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "DUPLICATE_FIELD")
    return dict(pairs)


def archive(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        for name, data in sorted(files.items()):
            z.writestr(zipfile.ZipInfo(name), data)
    return stream.getvalue()


def read_zip(raw):
    require(0 < len(raw) <= LIMIT)
    files = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(1 <= len(z.filelist) <= 80)
        for item in z.filelist:
            name = item.filename
            require(
                name == item.orig_filename
                and name not in files
                and re.fullmatch(r"[A-Za-z0-9_./-]{1,160}", name)
                and not set(name.split("/")) & {"", ".", ".."},
                "UNSAFE_MEMBER",
            )
            require(
                item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and not item.flag_bits & 1
                and (item.external_attr >> 28) in (0, 8)
            )
            total += item.file_size
            require(
                total <= LIMIT
                and 0
                < item.file_size
                <= (65536 if name == "manifest.json" else 32 * 1024**2)
            )
            files[name] = z.read(item)
    manifest = json.loads(files.pop("manifest.json").decode(), object_pairs_hook=unique)
    require(isinstance(manifest, dict))
    return manifest, files


def payload(item, files, name):
    require(item["path"] == name and type(item["bytes"]) is int and name in files)
    data = files.pop(name)
    require(
        len(data) == item["bytes"] and digest(data) == item["sha256"], "HASH_MISMATCH"
    )
    return data


def inspect_package(raw):
    m, files = read_zip(raw)
    native = m["format"] == PACKAGE
    if native:
        require(
            set(m)
            == {
                "mode",
                "checks",
                "resources",
                "revision",
                "format",
                "project",
                "board",
                "chip",
                "flashBytes",
                "firmware",
                "images",
                "adapter",
                "api",
                "tests",
                "base",
            }
        )
        require(type(m["api"]) is int and isinstance(m["tests"], list) and m["tests"])
        for test in m["tests"]:
            label(test)
        label(m["adapter"])
    else:
        vision.validate(m)
    for key in ("board", "chip"):
        label(m[key])
    label(m.get("project", "esp-vision"))
    label(m["firmware"]["version"])
    require(re.fullmatch("[0-9a-f]{40}", m["firmware"]["sourceCommit"]))
    require(type(m["flashBytes"]) is int and 0 < m["flashBytes"] <= 2**32)
    contents = files.copy()
    roles, spans = set(), []
    for item in m["images"]:
        role = item["role"]
        start = item["offset"]
        require(
            role in SIZES
            and role not in roles
            and type(start) is int
            and start in SIZES[role],
            "BAD_LAYOUT",
        )
        roles.add(role)
        data = payload(item, files, f"images/{role}.bin")
        spans.append((start, start + len(data)))
    require(
        roles == {"bootloader", "partition-table", "app"}
        or (native and roles == {"merged"}),
        "MISSING_ROLE",
    )
    spans.sort()
    require(
        spans[-1][1] <= m["flashBytes"]
        and all(x[1] <= y[0] for x, y in zip(spans, spans[1:])),
        "BAD_LAYOUT",
    )
    if native:
        from .build import resource_path, settings, validate_layout

        settings(m["checks"])
        require(
            m["mode"] in ("new", "app", "resources", "repair")
            and (m["mode"] == "new") == (m["base"] is None),
            "INVALID_MODE",
        )
        require(len(m["resources"]) <= 60, "TOO_MANY_RESOURCES")
        for item in m["resources"]:
            resource_path(item["path"])
        if "merged" not in roles:
            # Layout was checked at build time. Repeat on every import.
            parts = {i["role"]: (i["offset"], contents[i["path"]]) for i in m["images"]}
            require(
                m["revision"]
                == validate_layout(
                    parts,
                    m["chip"],
                    m["flashBytes"],
                    m["project"],
                    m["firmware"]["version"],
                ),
                "REVISION",
            )
        else:
            require(m["revision"] == [0, 65535] and m["mode"] != "app", "APP_BASE")
    for item in m.get("resources", []):
        require(item["path"].startswith("/flash/"))
        payload(dict(item, path=item["path"][1:]), files, item["path"][1:])
    require(not files, "EXTRA_MEMBER")
    return m


@dataclass
class Delivery:
    raw: bytes
    release: dict
    chain: list

    def preview(self):
        target, m = self.chain[-1]
        return {
            "digest": digest(self.raw),
            "target": digest(target),
            "version": self.release.get("version"),
            "notes": self.release.get("notes", ""),
            "manifest": m,
            "chain": [digest(p) for p, _ in self.chain],
            "legacy": m["format"] in vision.PACKAGES,
            "adapter": m.get("adapter", "esp-vision"),
            "api": m.get("api"),
            "tests": m["tests"],
            "supported": m["format"] == PACKAGE
            and m["api"] == 1
            and (
                (m["adapter"] == "simulation" and m["tests"] == ["readback"])
                or (
                    m["adapter"] == "vision-simulation"
                    and m["tests"] == ["readback", "ces"]
                    and vision.available()
                )
            ),
        }


def record(name, data):
    return {"path": name, "bytes": len(data), "sha256": digest(data)}


def inspect(raw):
    try:
        outer, files = read_zip(raw)
        if outer["format"] in vision.PACKAGES:
            return Delivery(raw, {}, [(raw, inspect_package(raw))])
        legacy = outer["format"] == vision.DELIVERY
        require(legacy or outer["format"] == DELIVERY)
        require(
            set(outer)
            == {"format", "board", "project", "version", "notes", "target", "packages"}
        )
        require(
            re.fullmatch(
                r"(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}(?:-(?:alpha|beta|rc)\.[1-9]\d*)?",
                outer["version"],
            )
        )
        require(
            isinstance(outer["notes"], str)
            and outer["notes"].strip()
            and len(outer["notes"]) <= 1000
        )
        require(1 <= len(outer["packages"]) <= 8)
        chain = []
        base = None
        for spec in outer["packages"]:
            name = f"packages/{spec['sha256']}.zip"
            data = payload(spec, files, name)
            m = inspect_package(data)
            require((m["format"] in vision.PACKAGES) == legacy)
            expected = record(name, data)
            if legacy:
                expected.update(vision.index(m, lambda obj: digest(encode(obj))))
            require(spec == expected and m["base"] == base, "BROKEN_CHAIN")
            require(
                m["board"] == outer["board"]
                and m.get("project", "esp-vision") == outer["project"]
            )
            if chain:
                prior = chain[-1][1]
                if not legacy:

                    def fixed_images(manifest):
                        return {
                            i["role"]: i
                            for i in manifest["images"]
                            if i["role"] not in ("merged", "app")
                        }

                    require(fixed_images(prior) == fixed_images(m), "LAYOUT_CHANGE")
                    if m["mode"] == "app":
                        require(prior["resources"] == m["resources"], "RESOURCE_LOCK")
                    if m["mode"] == "resources":
                        require(
                            prior["images"] == m["images"]
                            and prior["firmware"] == m["firmware"],
                            "FIRMWARE_LOCK",
                        )
                    require(
                        {r["path"] for r in prior["resources"]}
                        <= {r["path"] for r in m["resources"]},
                        "RESOURCE_REMOVAL",
                    )
                require(
                    all(
                        m.get(k) == prior.get(k)
                        for k in (
                            "chip",
                            "flashBytes",
                            "adapter",
                            "workflow",
                            "partitions",
                        )
                    )
                )
            chain.append((data, m))
            base = digest(data)
        require(base == outer["target"] and not files, "TARGET_MISMATCH")
        return Delivery(raw, outer, chain)
    except (
        KeyError,
        TypeError,
        AttributeError,
        zipfile.BadZipFile,
        zlib.error,
        RecursionError,
        RuntimeError,
        OverflowError,
    ) as exc:
        raise ValueError("INVALID_PACKAGE") from exc


def pack(
    board,
    project,
    chip,
    capacity,
    firmware,
    source,
    images,
    version,
    notes,
    previous=None,
    ces=False,
    mode=None,
    resources=None,
    checks=None,
):
    """Build an immutable, linear delivery. images maps role to (address, bytes)."""
    chain = [] if previous is None else inspect(previous).chain
    from .build import DEFAULT_TESTS, validate_layout

    require(
        set(images) in ({"merged"}, {"bootloader", "partition-table", "app"}),
        "MISSING_ROLE",
    )
    rev = (
        [0, 65535]
        if "merged" in images
        else validate_layout(images, chip, capacity, project, firmware)
    )
    files, images_meta = {}, []
    resources = resources or {}
    for path, data in resources.items():
        files[path[1:]] = data
    for role, (offset, data) in sorted(images.items()):
        path = f"images/{role}.bin"
        images_meta.append(dict(record(path, data), role=role, offset=offset))
        files[path] = data
    manifest = {
        "mode": mode or ("repair" if chain else "new"),
        "resources": [record(k, v) for k, v in sorted(resources.items())],
        "checks": DEFAULT_TESTS if checks is None else checks,
        "revision": rev,
        "format": PACKAGE,
        "board": board,
        "project": project,
        "chip": chip,
        "flashBytes": capacity,
        "firmware": {"version": firmware, "sourceCommit": source},
        "adapter": "vision-simulation" if ces else "simulation",
        "api": 1,
        "tests": ["readback", "ces"] if ces else ["readback"],
        "images": images_meta,
        "base": digest(chain[-1][0]) if chain else None,
    }
    files["manifest.json"] = encode(manifest)
    target = archive(files)
    chain.append((target, manifest))
    contents, packages = {}, []
    for data, _ in chain:
        name = f"packages/{digest(data)}.zip"
        contents[name] = data
        packages.append(record(name, data))
    contents["manifest.json"] = encode(
        {
            "format": DELIVERY,
            "board": board,
            "project": project,
            "version": version,
            "notes": notes,
            "target": digest(target),
            "packages": packages,
        }
    )
    return inspect(archive(contents)).raw


def example(version="1.0.0", previous=None, ces=False):
    return pack(
        "CAM-DEMO" if ces else "DEMO",
        "offline",
        "esp32c3",
        4194304,
        version,
        "0" * 40,
        {"merged": (0, b"synthetic sample " + version.encode())},
        version,
        "Offline fixture",
        previous,
        ces,
    )


def read(path):
    with Path(path).open("rb") as stream:
        data = stream.read(LIMIT + 1)
    require(len(data) <= LIMIT, "TOO_LARGE")
    return data
