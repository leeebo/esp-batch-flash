"""Compare verified content. Legacy rehearsal has no access to the production store."""

import struct

from . import build, vision
from . import delivery as d


def summary(bundle):
    if not bundle:
        return {}
    info = bundle.preview()
    m = info["manifest"]
    return {
        "version": info["version"],
        "digest": info["digest"],
        "target": info["target"],
        "firmware": m["firmware"],
        "base": m["base"],
        "mode": m["mode"],
        "adapter": info["adapter"],
        "api": info["api"],
        "tests": {"plan": m["tests"], "checks": m.get("checks")},
        "ces": m.get("ces"),
    }


def compare(candidate, current=None):
    old = summary(current)
    new = summary(candidate)
    changes = {"current": old, "candidate": new}
    for category, key in [("images", "role"), ("resources", "path")]:

        def entries(bundle, key=key, category=category):
            if not bundle:
                return {}
            return {item[key]: item for item in bundle.chain[-1][1][category]}

        first, second = entries(current), entries(candidate)
        changes[category] = [
            {"name": name, "before": first.get(name), "after": second.get(name)}
            for name in sorted(set(first) | set(second))
            if first.get(name) != second.get(name)
        ]
    changes["tests_changed"] = old.get("tests") != new["tests"]
    return changes


def legacy_check(raw, digest, target, board):
    """Replay only verified bytes into a temporary address map. Never run scripts."""
    d.require(d.digest(raw) == digest, "SOURCE_DIGEST")
    bundle = d.inspect(raw)
    info = bundle.preview()
    d.require(
        info["target"] == target and info["manifest"]["board"] == board, "SOURCE_TARGET"
    )
    memory = {}
    previous = None
    steps = []
    for package, m in bundle.chain:
        d.require(m["format"] in vision.PACKAGES, "NOT_LEGACY")
        d.require(m["base"] == (steps[-1]["target"] if steps else None), "BROKEN_CHAIN")
        _, files = d.read_zip(package)
        images = {i["role"]: (i["offset"], files[i["path"]]) for i in m["images"]}
        app = images["app"][1]
        project = app[80:112].split(b"\0")[0].decode("utf-8")
        d.require(project and project == m.get("project", project), "APP_METADATA")
        revision = build.validate_layout(
            images, m["chip"], m["flashBytes"], project, m["firmware"]["version"]
        )
        d.require(m.get("revision") == revision, "REVISION")
        table = images["partition-table"][1]
        partitions = []
        for offset in range(0, len(table), 32):
            if table[offset : offset + 2] == b"\xeb\xeb":
                break
            start, size, name = struct.unpack_from("<II16s", table, offset + 4)
            partitions.append([name.split(b"\0")[0].decode(), start, size])
        d.require(m.get("partitions") == partitions, "PARTITION_MISMATCH")
        if previous:
            if m["mode"] == "app":
                d.require(m["resources"] == previous["resources"], "RESOURCE_LOCK")
            if m["mode"] == "resources":
                d.require(
                    m["firmware"] == previous["firmware"]
                    and m["images"] == previous["images"],
                    "FIRMWARE_LOCK",
                )
        for asset in m["resources"]:
            build.resource_path(asset["path"])
        for role, (address, data) in images.items():
            if not previous or (role == "app" and m["mode"] != "resources"):
                memory[address] = data
            d.require(memory.get(address) == data, "READBACK_MISMATCH")
        tests = m["tests"]
        if m["format"] == vision.PACKAGES[0]:
            d.require(
                m["ces"].get("firmware") == m["firmware"]["version"]
                and m["ces"].get("protocol") == "CES1"
                and m["ces"].get("evMuxVersion") == 4,
                "CES_METADATA",
            )
            build.settings({k: tests.get(k) for k in build.DEFAULT_TESTS})
        elif m["workflow"] == "idf":
            d.require(
                tests == {"readback": True} and not m["resources"], "INVALID_TESTS"
            )
        else:
            d.require(tests == {"evMuxVersion": 4, "psram": True}, "INVALID_TESTS")
        steps.append(
            {
                "target": d.digest(package),
                "base": m["base"],
                "format": m["format"],
                "mode": m["mode"],
                "source": m["firmware"]["sourceCommit"],
                "firmware": m["firmware"]["version"],
                "project": project,
                "verified_images": len(images),
                "verified_resources": len(m["resources"]),
                "test_digest": d.digest(d.encode(tests)),
            }
        )
        previous = m
    return {
        "archive_only": True,
        "approved": False,
        "action": "memory_readback",
        "board": board,
        "digest": digest,
        "target": target,
        "chain": steps,
    }
