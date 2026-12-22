"""A synthetic device. No discovery, serial or camera imports."""

from . import delivery, vision
from .adapter import Synthetic, program
from .fixture import Fixture

VISION_FAULTS = ("sensor", "mux", "mikan", "restart", "jpeg", "resource", "static")


def simulate(bundle, mac, fault, detached, delay, progress=None, binding=None):
    package, manifest = bundle.chain[-1]
    previous = bundle.chain[-2][0] if len(bundle.chain) > 1 else None
    if not binding:
        binding = Fixture().bind("S1", mac, manifest, fault)

    def step(name, percent, **observations):
        if progress:
            progress(name, percent, **observations)
        if detached.wait(delay / 6):
            raise ValueError("DETACHED")

    step("rom", 8, topology=binding.topology)
    rom = binding.match("rom")
    if fault == "timeout":
        return "TIMEOUT", {}
    device = Synthetic(manifest, mac, fault, previous)
    step(
        "preflight",
        20,
        rom_port=rom.port,
        chip=device.identity["chip"],
        revision=device.identity["revision"],
        flash_bytes=device.identity["capacity"],
    )
    program(device, package, mac, previous, step)
    metrics = {"verified": len(manifest["images"])}
    step("enumerate", 65)
    app = binding.match("app")
    step("resources", 76, app_port=app.port, firmware_after=app.firmware)
    if manifest["resources"]:

        def assets(raw):
            if not raw:
                return {}
            m, f = delivery.read_zip(raw)
            return {r["path"]: f[r["path"][1:]] for r in m["resources"]}

        existing = assets(previous)
        target = assets(package)
        plan = vision.deploy(existing, target, existing, manifest["flashBytes"])
        for path, body, checksum in plan:
            existing[path] = b"" if fault == "resource" else body
            delivery.require(
                delivery.digest(existing[path]) == checksum, "RESOURCE_VERIFY"
            )
        delivery.require(existing == target, "RESOURCE_VERIFY")
        metrics["resources"] = len(plan)
    if manifest["adapter"] == "vision-simulation":
        step("runtime", 84, psram_bytes=device.identity["psram"])

        def preview(png, index):
            if progress:
                progress("uvc", 88 + index * 2, preview=png)
            if detached.wait(delay / 24):
                raise ValueError("DETACHED")

        metrics["uvc"] = vision.exercise(fault, manifest["checks"], preview)
    return "PASS", metrics
