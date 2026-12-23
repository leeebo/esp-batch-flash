"""Linux pilot. Inventory reads sysfs, active I/O requires an explicit selection."""

import base64
import io
import json
import os
import re
import selectors
import shutil
import subprocess
import time
from pathlib import Path

from . import delivery as d
from . import usj, vision
from .delivery import require

EYE = "ESP32_P4X_EYE"
EQ = "EQUES_EQ5M"
PRODUCTS = {"ESP-VISION ESP32-P4X-EYE": EYE, "ESP-VISION EQUES-EQ5M": EQ}


def read(node, name):
    return (node / name).read_text().strip()


def inventory(sys=Path("/sys/class")):
    rows = []
    for node in sorted((sys / "tty").glob("ttyACM*")):
        try:
            usb = (node / "device").resolve(strict=True).parent
            if read(usb, "idVendor") != "303a":
                continue
            pid = read(usb, "idProduct")
            if pid not in {"4023", "1001", "0012"}:
                continue
            mac = read(usb, "serial").replace(":", "").lower()
            if not re.fullmatch("[a-f0-9]{12}", mac):
                continue
            row = {
                "mac": mac,
                "port": "/dev/" + node.name,
                "topology": usb.name,
                "pid": pid,
                "board": "",
                "video": "",
            }
            if pid == "4023":
                row["board"] = PRODUCTS.get(read(usb, "product"), "")
                videos = [
                    v
                    for v in (sys / "video4linux").glob("video*")
                    if usb in v.resolve().parents and read(v, "index") == "0"
                ]
                if len(videos) == 1:
                    row["video"] = "/dev/" + videos[0].name
            rows.append(row)
        except OSError:
            continue
    return rows


def devices(rows):
    found = []
    for app in rows:
        if app["pid"] != "4023" or not app["board"]:
            continue
        same = [x for x in rows if x["mac"] == app["mac"]]
        usjs = [x for x in same if x["pid"] == "1001"]
        issue = ""
        if (
            sum(x["pid"] == "4023" for x in same) != 1
            or len(usjs) > 1
            or any(x["pid"] == "0012" for x in same)
        ):
            issue = "AMBIGUOUS"
        elif not app["video"]:
            issue = "NO_VIDEO"
        link = usjs[0] if app["board"] == EYE and usjs else app
        found.append(dict(app, link=link["port"], path=link["topology"], issue=issue))
    return found


def check(row, flash=True):
    require(row in devices(inventory()) and not row["issue"], "DEVICE_CHANGED")
    if flash and row["board"] == EYE:
        require(row["link"] != row["port"], "NEED_USJ")
    for path in {row["port"], row["video"], row["link"]}:
        require(
            Path(path).is_char_device() and not Path(path).is_symlink(), "PORT_NODE"
        )
        proc = subprocess.run(
            ["fuser", "-s", path], check=False, capture_output=True, timeout=4
        )
        require(proc.returncode == 1 and not proc.stderr, "PORT_BUSY")


def wait_for(row, rom=False):
    for _ in range(100):
        rows = inventory()
        found = [
            x
            for x in (rows if rom else devices(rows))
            if x["mac"] == row["mac"] and x["pid"] == ("0012" if rom else "4023")
        ]
        require(len(found) <= 1, "AMBIGUOUS")
        if found:
            other = found[0]
            require(other["topology"] == row["topology"], "TOPOLOGY_CHANGED")
            if rom or (not other["issue"] and other["board"] == row["board"]):
                return other
        time.sleep(0.25)
    raise ValueError("ROM_TIMEOUT" if rom else "APP_TIMEOUT")


def command(cfg, row, *args):
    check(row, False)
    env = os.environ.copy()
    env.pop("ESP_BATCH_ADMIN_KEY", None)
    return subprocess.run(
        [cfg["node"], cfg["cli"], *args, "--port", row["port"], "--json"],
        env=env,
        check=False,
        capture_output=True,
        timeout=20,
    )


def inspect(cfg, row):
    proc = command(cfg, row, "inspect", "--fields", "identity,capabilities")
    require(proc.returncode == 0, "INSPECT_FAILED")
    data = json.loads(proc.stdout)
    require(data["ok"], "INSPECT_FAILED")
    hello = data["result"]["identity"]
    require(
        hello["deviceId"].replace(":", "").lower() == row["mac"]
        and hello["board"] == row["board"],
        "IDENTITY_CHANGED",
    )
    require(data["result"]["capabilities"]["protocol"]["evMuxVersion"] == 4, "EV_MUX")
    return hello["firmwareVersion"]


def volumes(row):
    usb = (
        (Path("/sys/class/tty") / Path(row["port"]).name / "device")
        .resolve(strict=True)
        .parent
    )
    require(
        usb.name == row["topology"]
        and read(usb, "serial").lower().replace(":", "") == row["mac"],
        "DEVICE_CHANGED",
    )
    mounts = []
    for block in Path("/sys/class/block").iterdir():
        if usb not in block.resolve().parents:
            continue
        dev = "/dev/" + block.name
        result = subprocess.run(
            ["findmnt", "-rn", "-S", dev, "-o", "TARGET"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        require(result.returncode in (0, 1), "MOUNT_ERROR")
        for path in result.stdout.splitlines():
            mounts.append((dev, Path(path)))
    return mounts


def resources(row, base, standard):
    mounted = volumes(row)
    require(len(mounted) == 1, "MOUNT_FLASH_ONLY")
    dev, root = mounted[0]
    require(
        (root / ".esp_vision_disk").is_file() and (root / "ces/caps.json").is_file(),
        "NOT_FLASH",
    )
    caps = d.digest((root / "ces/caps.json").read_bytes())
    for entries in (base, standard):
        if not any(
            i["path"] == "/flash/ces/caps.json" and i["sha256"] == caps for i in entries
        ):
            continue
        for item in entries:
            path = (root / Path(item["path"]).relative_to("/flash")).resolve(
                strict=True
            )
            require(
                root in path.parents
                and path.is_file()
                and path.stat().st_size == item["bytes"]
                and d.digest(d.read(path)) == item["sha256"],
                "RESOURCE_MISMATCH",
            )
        return dev
    raise ValueError("RESOURCE_MISMATCH")


def unmount(row, dev):
    check(row)
    mounts = volumes(row)
    require(
        len(mounts) == 1
        and mounts[0][0] == dev
        and (mounts[0][1] / ".esp_vision_disk").is_file(),
        "MOUNT_CHANGED",
    )
    proc = subprocess.run(
        ["udisksctl", "unmount", "-b", dev, "--no-user-interaction"],
        check=False,
        capture_output=True,
        timeout=20,
    )
    require(proc.returncode == 0 and not volumes(row), "UNMOUNT_FAILED")


def prepare_slot(cfg, row):
    check(row)
    require(not volumes(row), "STILL_MOUNTED")
    if row["board"] == EQ:
        command(cfg, row, "control", "--action", "bootloader")
        link = wait_for(row, True)
        return usj.Slot(link["port"], link["topology"], row["mac"], True)
    return usj.Slot(row["link"], row["path"], row["mac"])


def stream(row, count):
    check(row, False)
    args = [
        "stdbuf",
        "-o0",
        "v4l2-ctl",
        "-d",
        row["video"],
        "--silent",
        "--set-fmt-video=width=640,height=480,pixelformat=MJPG",
        "--set-parm=20",
        "--stream-mmap=4",
        "--stream-to=-",
    ]
    start = time.monotonic()
    frames = []
    buf = b""
    with subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                while len(frames) < count:
                    require(
                        time.monotonic() - start < 25 and sel.select(8), "VIDEO_TIMEOUT"
                    )
                    raw = os.read(proc.stdout.fileno(), 65536)
                    require(raw, "NO_FRAMES")
                    buf += raw
                    while b"\xff\xd9" in buf and len(frames) < count:
                        end = buf.index(b"\xff\xd9") + 2
                        frames.append(buf[:end])
                        buf = buf[end:]
                    require(len(buf) < 65536, "FRAME_SIZE")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
    require(row in devices(inventory()), "DEVICE_CHANGED")
    return b"".join(frames[8:])


def capture(row, preview):
    def show(image):
        out = io.BytesIO()
        image.thumbnail((320, 240))
        image.save(out, "PNG")
        preview(base64.b64encode(out.getvalue()).decode())

    data = stream(row, 40)
    return vision.assess_mjpeg(data, (640, 480), 32, 3, 49152, show)


def requirements(cfg):
    from importlib.metadata import version

    require(
        all(
            shutil.which(tool)
            for tool in ("fuser", "findmnt", "udisksctl", "v4l2-ctl", "stdbuf")
        )
        and Path(cfg["node"]).is_file()
        and Path(cfg["cli"]).is_file()
        and version("esptool") == "5.7.0"
        and vision.available(),
        "MISSING_TOOLS",
    )


def images(bundle, pin):
    info = bundle.preview()
    target, m = bundle.chain[-1]
    require(
        info["digest"] == pin["digest"]
        and info["supported"]
        and not info["legacy"]
        and m["board"] == pin["board"]
        and m["board"] in (EYE, EQ)
        and m["chip"] == "esp32p4"
        and m["flashBytes"] == usj.CAPACITY
        and m["mode"] == "new"
        and len(bundle.chain) == 1
        and m["firmware"]["version"] == pin["firmware"]
        and m["resources"],
        "UNTRUSTED_PACKAGE",
    )
    require(
        {i["role"]: i["offset"] for i in m["images"]} == usj.OFFSETS, "THREE_IMAGES"
    )
    _, contents = d.read_zip(target)
    parts = {i["role"]: contents[i["path"]] for i in m["images"]}
    return tuple(
        (offset, parts[role]) for role, offset in usj.OFFSETS.items()
    ), usj.protected_ranges(parts)
