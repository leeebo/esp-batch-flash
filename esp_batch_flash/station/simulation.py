"""A synthetic device. No discovery, serial or camera imports."""

from . import delivery, vision
from .adapter import Synthetic, program

VISION_FAULTS = ("sensor", "mux", "mikan", "restart", "jpeg", "resource", "static")


def simulate(bundle, mac, fault, detached, delay):
    package, manifest = bundle.chain[-1]
    previous = bundle.chain[-2][0] if len(bundle.chain) > 1 else None
    if detached.wait(delay):
        return "DETACHED", {}
    if fault == "timeout":
        return "TIMEOUT", {}
    device = Synthetic(manifest, mac, fault, previous)
    program(device, package, mac, previous)
    metrics = {"verified": len(manifest["images"])}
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
        metrics["uvc"] = vision.exercise(fault, manifest["checks"])
    return "PASS", metrics
