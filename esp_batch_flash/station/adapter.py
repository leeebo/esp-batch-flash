"""Adapter boundary. Only a synthetic transport is instantiated by the station."""

from .delivery import PACKAGE, digest, inspect_package, read_zip, require


def program(transport, package, identity, previous=None, step=None):
    """Operate on a caller-provided fixture, never discover a device.

    The fixture owns topology, chip detection and storage. No reset, erase-all,
    MAC write or eFuse API is part of this contract.
    """
    manifest, files = read_zip(package)
    require(inspect_package(package)["format"] == PACKAGE, "UNSUPPORTED_PACKAGE")
    observed = transport.identify()
    require(
        observed["mac"] == identity
        and observed["board"] == manifest["board"]
        and observed["chip"] == manifest["chip"]
        and observed["capacity"] == manifest["flashBytes"],
        "ROM_IDENTITY",
    )
    require(observed["unprotected"] is True, "PROTECTED")
    low, high = manifest.get("revision", [0, 65535])
    require(low <= observed["revision"] <= high, "CHIP_REVISION")
    if previous:
        require(digest(previous) == manifest["base"], "BASE_MISMATCH")
        base = inspect_package(previous)
        require(
            all(
                base[k] == manifest[k]
                for k in ("board", "project", "chip", "flashBytes", "adapter")
            ),
            "BASE_MISMATCH",
        )
        for image in base["images"]:
            require(
                digest(transport.read(image["offset"], image["bytes"]))
                == image["sha256"],
                "BASE_MISMATCH",
            )
    else:
        require(manifest["base"] is None and transport.blank(), "NOT_BLANK")
    if step:
        step("check_resources" if manifest.get("mode") == "resources" else "write", 35)
    for item in manifest["images"]:
        if previous and item["role"] not in ("merged", "app"):
            continue
        if manifest.get("mode") != "resources":
            transport.write(item["offset"], files[item["path"]])
    if step:
        step("readback", 50)
    for item in manifest["images"]:
        require(
            digest(transport.read(item["offset"], item["bytes"])) == item["sha256"],
            "VERIFY_FAILED",
        )
    require(transport.identify()["mac"] == identity, "IDENTITY_CHANGED")


class Synthetic:
    def __init__(self, manifest, mac, fault, previous):
        self.identity = {
            "board": manifest["board"],
            "mac": mac,
            "chip": manifest["chip"],
            "capacity": manifest["flashBytes"],
            "psram": 8 * 1024**2
            if manifest["adapter"] == "vision-simulation"
            else None,
            "unprotected": fault != "protected",
            "revision": manifest["revision"][0],
        }
        self.memory = {}
        self.fault = fault
        self.probes = 0
        if previous:
            base, files = read_zip(previous)
            self.memory = {i["offset"]: files[i["path"]] for i in base["images"]}

    def identify(self):
        self.probes += 1
        if self.probes > 1 and self.fault == "identity":
            return dict(self.identity, mac="changed")
        return self.identity

    def blank(self):
        return not self.memory and self.fault != "occupied"

    def read(self, offset, size):
        return self.memory.get(offset, b"")[:size]

    def write(self, offset, data):
        self.memory[offset] = b"" if self.fault == "verify" else data
