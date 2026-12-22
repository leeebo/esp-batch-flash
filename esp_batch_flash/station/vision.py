"""Optional product compatibility: legacy metadata and synthetic acceptance, no device dependencies."""

PACKAGES = ("esp-vision.factory/1", "esp-vision.factory/2")
DELIVERY = "esp-vision.delivery/1"


def validate(m):
    if m["format"] not in PACKAGES or m["mode"] not in {
        "app",
        "new",
        "resources",
        "repair",
    }:
        raise ValueError("UNKNOWN_FORMAT")
    if (m["mode"] == "new") != (m["base"] is None):
        raise ValueError("INVALID_BASE")
    if m["format"] == PACKAGES[0]:
        if not m["ces"]["edition"] or not m["ces"]["version"]:
            raise ValueError("INVALID_CES")
    elif m["workflow"] not in ("idf", "firmware", "vision"):
        raise ValueError("INVALID_WORKFLOW")
    if not isinstance(m["tests"], dict) or not isinstance(m["resources"], list):
        raise TypeError("INVALID_METADATA")


def index(m, checksum):
    metadata = {
        "base": m["base"],
        "format": m["format"],
        "mode": m["mode"],
        "workflow": m.get("workflow", "ces"),
        "firmware": m["firmware"]["version"],
        "sourceCommit": m["firmware"]["sourceCommit"],
        "resourceSha256": checksum(m["resources"]),
        "testSha256": checksum(m["tests"]),
    }
    if "ces" in m:
        metadata.update(cesEdition=m["ces"]["edition"], cesVersion=m["ces"]["version"])
    return metadata


def available():
    from importlib.util import find_spec

    return find_spec("PIL") is not None


def assess_mjpeg(raw, size, count, changes, limit, decoded=None):
    """Decode concatenated JPEGs. Compare decoded pixels, not container metadata."""
    from io import BytesIO

    from PIL import Image

    previous = None
    different = 0
    offset = 0
    largest = 0
    for _ in range(count):
        if not raw.startswith(b"\xff\xd8", offset):
            raise ValueError("FRAME_MISSING")
        end = raw.find(b"\xff\xd9", offset + 2)
        if end < 0:
            raise ValueError("FRAME_TRUNCATED")
        jpeg = raw[offset : end + 2]
        if len(jpeg) > limit:
            raise ValueError("FRAME_SIZE")
        largest = max(largest, len(jpeg))
        with Image.open(BytesIO(jpeg), formats=("JPEG",)) as frame:
            if frame.size != size:
                raise ValueError("FRAME_GEOMETRY")
            image = frame.convert("RGB")
            pixels = image.tobytes()
            if decoded:
                decoded(image)
        if previous is not None and previous != pixels:
            different += 1
        previous = pixels
        offset = end + 2
    if different < changes:
        raise ValueError("STATIC_VIDEO")
    return {"frames": count, "changes": different, "largest": largest}


def frames(size, count, static=False):
    from io import BytesIO

    from PIL import Image, ImageDraw

    stream = BytesIO()
    for i in range(count):
        frame = Image.new("RGB", size, (15, 115, 10 if static else (10 + 47 * i) % 256))
        draw = ImageDraw.Draw(frame)
        width, height = size
        for idx, color in enumerate(
            (
                "#e6e9ec",
                "#f8c555",
                "#4cbec7",
                "#0b7866",
                "#d66ba0",
                "#e66442",
                "#253f78",
            )
        ):
            draw.rectangle(
                (idx * width // 7, 0, (idx + 1) * width // 7, height // 2), fill=color
            )
        x = width // 5 if static else width * (1 + (i % 4)) // 5
        draw.ellipse(
            (x - height // 8, height * 5 // 8, x + height // 8, height * 7 // 8),
            fill="white",
        )
        frame.save(stream, "JPEG")
    return stream.getvalue()


def runtime_tests(observed, expected):
    if (
        observed["protocol"] != expected["evMuxVersion"]
        or not observed["owner"]
        or not observed["psram"]
    ):
        raise ValueError("EV_MUX")
    if observed["sensor"] != expected.get("sensor"):
        raise ValueError("SENSOR")
    if (
        not observed["ready"]
        or observed["errors"]
        or observed["start"] != observed["end"]
    ):
        raise ValueError("MIKAN")
    if observed["hardware"] <= 0 or observed["fallback"]:
        raise ValueError("JPEG_FALLBACK")


def deploy(before, target, existing, free, writable=True):
    """Plan changes against a read-only snapshot, publishing startup code last."""
    from .delivery import digest

    if not writable or set(existing) - set(before) - set(target):
        raise ValueError("STORAGE_OWNERSHIP")
    pending = {}
    for name, body in target.items():
        if existing.get(name) == body:
            continue
        if existing.get(name) != before.get(name):
            raise ValueError("RESOURCE_CONFLICT")
        pending[name] = body
    if sum(((len(b) + 4095) // 4096) * 4096 for b in pending.values()) > free:
        raise ValueError("STORAGE_FULL")
    return [
        (name, pending[name], digest(pending[name]))
        for name in sorted(
            pending, key=lambda key: (key.endswith("/main.py"), "caps" in key, key)
        )
    ]


def exercise(fault, checks=None, preview=None):
    """Synthetic CES acceptance profile, isolated from any host camera or serial stack."""
    from .delivery import digest

    target = {
        "/flash/app.dat": b"synthetic data",
        "/flash/main.py": b"offline placeholder",
    }
    for name, content, expected in deploy({}, target, {}, 8192):
        if digest(content if fault != "resource" else b"") != expected:
            raise ValueError("RESOURCE_VERIFY")
    runtime_tests(
        {
            "protocol": 0 if fault == "mux" else 4,
            "owner": True,
            "psram": True,
            "sensor": "other" if fault == "sensor" else "virtual",
            "ready": True,
            "errors": fault == "mikan",
            "start": 1,
            "end": 2 if fault == "restart" else 1,
            "hardware": 4,
            "fallback": fault == "jpeg",
        },
        {"evMuxVersion": 4, "sensor": "virtual"},
    )
    checks = checks or {"frames": 4, "changes": 2, "maxBytes": 49152}

    def thumbnail(image):
        from base64 import b64encode
        from io import BytesIO

        image.thumbnail((96, 72))
        stream = BytesIO()
        image.save(stream, "PNG")
        # Only a decoded still from the current configuration is handed to the UI.
        preview(b64encode(stream.getvalue()).decode("ascii"), len(results))

    results = []
    for size in ((320, 240), (640, 480)):
        for rate in (10, 20, 30):
            raw = frames(size, checks["frames"], static=fault == "static")
            metrics = assess_mjpeg(
                raw,
                size,
                checks["frames"],
                checks["changes"],
                checks["maxBytes"],
                decoded=thumbnail if preview else None,
            )
            results.append(dict(size=size, fps=rate, **metrics))
    return results
