"""Station commands and single-controller JSON Lines service."""

import argparse
import json
import os
import sys
from pathlib import Path

from . import delivery, review
from .engine import Station


def session(station, reader, writer):
    while True:
        line = reader.readline(65537)
        if not line:
            return
        if len(line) > 65536 or not line.endswith(b"\n"):
            writer.write(delivery.encode({"ok": False, "error": "BAD_FRAME"}))
            writer.flush()
            return
        try:
            request = json.loads(line, object_pairs_hook=delivery.unique)
            delivery.require(
                isinstance(request, dict) and request.pop("v", None) == 1,
                "BAD_PROTOCOL",
            )
            result = station.execute(**request)
            response = {"ok": True, "data": result}
        except (ValueError, TypeError, RecursionError) as exc:
            response = {
                "ok": False,
                "error": str(exc) if isinstance(exc, ValueError) else "BAD_REQUEST",
            }
        writer.write(delivery.encode(response))
        writer.flush()


def listen(station):
    import socket

    root = station.store.root
    delivery.require(
        os.name == "posix"
        and root.stat().st_uid == os.getuid()
        and not root.stat().st_mode & 0o077,
        "PRIVATE_DIRECTORY_REQUIRED",
    )
    path = root / "control.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        try:
            path.chmod(0o600)
            server.listen(1)
            while True:
                client, _ = server.accept()
                with client, client.makefile("rwb") as stream:
                    try:
                        session(station, stream, stream)
                    except ConnectionError:
                        pass
                    finally:
                        station.execute("disconnect")
        finally:
            path.unlink(missing_ok=True)


def serve(root, parallel, persistent=False):
    station = Station(root, os.environ.get("ESP_BATCH_ADMIN_KEY"), parallel)
    try:
        if persistent:
            listen(station)
        else:
            # Device libraries print progress to stdout. Reserve the original
            # stream exclusively for the desktop JSON protocol.
            from contextlib import redirect_stdout

            writer = sys.stdout.buffer
            with redirect_stdout(sys.stderr):
                session(station, sys.stdin.buffer, writer)
    except KeyboardInterrupt:
        pass
    finally:
        station.close()


def main():
    parser = argparse.ArgumentParser(
        description="ESP Batch Flash · simulation and configured Linux USB stations"
    )
    parser.add_argument(
        "--root", type=Path, default=Path.home() / ".esp-batch-flash" / "simulation"
    )
    parser.add_argument("--parallel", type=int, choices=range(1, 9), default=8)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve").add_argument("--socket", action="store_true")
    sub.add_parser("ui").add_argument("--connect", action="store_true")
    preview = sub.add_parser("preview")
    preview.add_argument("path", type=Path)
    preview.add_argument("--against", type=Path)
    legacy = sub.add_parser("legacy-check")
    legacy.add_argument("path", type=Path)
    for key in ("digest", "target", "board"):
        legacy.add_argument("--" + key, required=True)
    example = sub.add_parser("example")
    example.add_argument("output", type=Path)
    example.add_argument("--ces", action="store_true")
    example.add_argument("--version", default="1.0.0")
    build = sub.add_parser("pack")
    build.add_argument("recipe", type=Path)
    build.add_argument("output", type=Path)
    build.add_argument("--base", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "serve":
            return serve(args.root, args.parallel, args.socket)
        if args.command == "ui":
            from .ui import launch

            return launch(args.root, args.parallel, args.connect)
        if args.command == "legacy-check":
            print(
                json.dumps(
                    review.legacy_check(
                        delivery.read(args.path), args.digest, args.target, args.board
                    ),
                    indent=2,
                )
            )
            return
        if args.command == "preview":
            raw = delivery.read(args.path)
            if args.against:
                print(
                    json.dumps(
                        review.compare(
                            delivery.inspect(raw),
                            delivery.inspect(delivery.read(args.against)),
                        ),
                        indent=2,
                    )
                )
                return
        else:
            if args.command == "example":
                raw = delivery.example(args.version, ces=args.ces)
            else:
                config = json.loads(
                    args.recipe.read_text(encoding="utf8"),
                    object_pairs_hook=delivery.unique,
                )
                from .build import assemble

                raw = assemble(
                    config,
                    args.recipe.parent,
                    delivery.read(args.base) if args.base else None,
                )
            with args.output.open("xb") as stream:
                stream.write(raw)
        print(json.dumps(delivery.inspect(raw).preview(), indent=2))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
